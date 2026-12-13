import json
import re
from datetime import datetime
import sqlite3
from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import generate_password_hash, check_password_hash
from database import get_db
from email_service import BrevoEmailError
from otp_service import (
    OTPCooldownError,
    get_otp_record,
    get_resend_cooldown_remaining,
    issue_otp,
    verify_otp,
)
from routes import get_current_user, is_admin_user, login_required

auth_bp = Blueprint("auth", __name__)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MOBILE_CLEAN_REGEX = re.compile(r"[\s\-().]+")


def normalize_mobile(raw_mobile):
    """Normalize a mobile number to optional '+' plus 10-15 ASCII digits, or None if invalid."""
    cleaned = MOBILE_CLEAN_REGEX.sub("", (raw_mobile or "").strip())
    if not cleaned or not cleaned.isascii():
        return None
    if cleaned.startswith("+"):
        digits = cleaned[1:]
        return ("+" + digits) if digits.isdigit() and 10 <= len(digits) <= 15 else None
    return cleaned if cleaned.isdigit() and 10 <= len(cleaned) <= 15 else None


def _mask_email(email):
    """Return a partially masked email address for recovery feedback."""
    local, _, domain = (email or "").partition("@")
    if not local or not domain:
        return email
    if len(local) <= 2:
        return f"{local[0]}**@{domain}"
    return f"{local[0]}{'*' * min(len(local) - 2, 5)}{local[-1]}@{domain}"


def _find_duplicate_contact(db, username, email, mobile_number, exclude_user_id=None):
    """Check whether username, email, or mobile number is already used by another user."""
    clauses = ["lower(Email) = ?"]
    params = [email]
    if username is not None:
        clauses.append("lower(Username) = ?")
        params.append(username)
    if mobile_number:
        clauses.append("Mobile_Number = ?")
        params.append(mobile_number)

    sql = f"SELECT User_ID, Username, Email, Mobile_Number FROM users WHERE ({' OR '.join(clauses)})"
    if exclude_user_id is not None:
        sql += " AND User_ID != ?"
        params.append(exclude_user_id)
    row = db.execute(sql, params).fetchone()
    if row is None:
        return None
    if mobile_number and row["Mobile_Number"] == mobile_number:
        return "That mobile number is already registered to another account."
    if username is not None:
        return "Username or email is already registered."
    return "That email address is already used by another account."


def _otp_ui_context(db, email, purpose):
    """Build common template context for OTP verification pages."""
    cooldown_seconds = max(
        0, int(current_app.config.get("OTP_RESEND_COOLDOWN_SECONDS", 60))
    )
    expiry_minutes = max(1, int(current_app.config.get("OTP_EXPIRY_MINUTES", 10)))
    return {
        "email": email,
        "purpose": purpose,
        "expiry_minutes": expiry_minutes,
        "cooldown_remaining": get_resend_cooldown_remaining(
            db, email, purpose, cooldown_seconds
        ),
    }


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Register a new user account with email OTP verification (SRS 3.2.1.1)."""
    if get_current_user() is not None:
        return redirect(url_for("products.index"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        raw_mobile = request.form.get("mobile_number", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not name or not username or not email or not password:
            flash("Name, username, email, and password are required.", "danger")
            return render_template("register.html", form=request.form)

        if not EMAIL_REGEX.match(email):
            flash("Please enter a valid email address.", "danger")
            return render_template("register.html", form=request.form)

        mobile_number = None
        if raw_mobile:
            mobile_number = normalize_mobile(raw_mobile)
            if mobile_number is None:
                flash(
                    "Please enter a valid mobile number (10 to 15 digits, optional + country code).",
                    "danger",
                )
                return render_template("register.html", form=request.form)

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "danger")
            return render_template("register.html", form=request.form)

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html", form=request.form)

        db = get_db()
        conflict_msg = _find_duplicate_contact(db, username, email, mobile_number)
        if conflict_msg:
            flash(conflict_msg, "danger")
            return render_template("register.html", form=request.form)

        payload = {
            "name": name,
            "username": username,
            "email": email,
            "mobile_number": mobile_number,
            "password_hash": generate_password_hash(password),
        }

        try:
            otp_id = issue_otp(
                db,
                email=email,
                to_name=name,
                purpose="register",
                payload=payload,
                enforce_cooldown=False,
            )
            session["pending_register_otp"] = {
                "otp_id": otp_id,
                "email": email,
                "name": name,
            }
            flash(
                f"A 6-digit verification OTP has been sent to {email}. Enter it below to complete registration.",
                "info",
            )
            return redirect(url_for("auth.verify_register_otp"))
        except BrevoEmailError as exc:
            flash(str(exc), "danger")
            return render_template("register.html", form=request.form)
        except sqlite3.Error:
            db.rollback()
            flash("Unable to start registration right now. Please try again.", "danger")

    return render_template("register.html", form={})


@auth_bp.route("/register/verify-otp", methods=["GET", "POST"])
def verify_register_otp():
    """Verify email OTP and finalize new user account creation."""
    if get_current_user() is not None:
        return redirect(url_for("products.index"))

    pending = session.get("pending_register_otp")
    if not pending or not pending.get("otp_id") or not pending.get("email"):
        flash("No pending registration found. Please fill out the registration form.", "warning")
        return redirect(url_for("auth.register"))

    db = get_db()
    record = get_otp_record(db, pending["otp_id"], pending["email"], "register")
    if record is None:
        session.pop("pending_register_otp", None)
        flash("Your registration session expired. Please register again.", "warning")
        return redirect(url_for("auth.register"))

    if request.method == "POST":
        otp_code = request.form.get("otp_code", "").strip()
        ok, err_msg, payload = verify_otp(
            db, pending["otp_id"], pending["email"], "register", otp_code
        )
        if not ok:
            flash(err_msg, "danger")
        else:
            conflict_msg = _find_duplicate_contact(
                db, payload["username"], payload["email"], payload.get("mobile_number")
            )
            if conflict_msg:
                db.commit()
                session.pop("pending_register_otp", None)
                flash(conflict_msg, "danger")
                return redirect(url_for("auth.register"))

            try:
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                only_admin_email = (
                    current_app.config.get("ONLY_ADMIN_EMAIL") or ""
                ).strip().lower()
                assigned_role = (
                    "admin"
                    if only_admin_email and payload["email"] == only_admin_email
                    else "user"
                )
                if assigned_role == "admin":
                    db.execute(
                        "UPDATE users SET Role = 'user' WHERE lower(Email) != ? AND Role = 'admin'",
                        (only_admin_email,),
                    )
                db.execute(
                    """
                    INSERT INTO users (Name, Username, Email, Mobile_Number, Password, Account_Status, Role, Created_At)
                    VALUES (?, ?, ?, ?, ?, 'Active', ?, ?)
                    """,
                    (
                        payload["name"],
                        payload["username"],
                        payload["email"],
                        payload.get("mobile_number"),
                        payload["password_hash"],
                        assigned_role,
                        now,
                    ),
                )
                db.commit()
                session.pop("pending_register_otp", None)
                flash(
                    "Registration successful! Your email is verified and you can now log in.",
                    "success",
                )
                return redirect(url_for("auth.login"))
            except sqlite3.Error:
                db.rollback()
                flash("Unable to complete registration right now. Please try again.", "danger")

    ctx = _otp_ui_context(db, pending["email"], "register")
    return render_template(
        "verify_otp.html",
        page_title="Verify Email - OPRMS",
        heading="Verify Your Email",
        subtitle=f"Enter the 6-digit verification code sent to {pending['email']}.",
        submit_label="Verify & Complete Registration",
        resend_url=url_for("auth.resend_register_otp"),
        cancel_url=url_for("auth.cancel_register_otp"),
        cancel_label="Use a different email / Back to Register",
        **ctx,
    )


@auth_bp.route("/register/resend-otp", methods=["POST"])
def resend_register_otp():
    """Resend email verification OTP for a pending registration."""
    pending = session.get("pending_register_otp")
    if not pending or not pending.get("otp_id") or not pending.get("email"):
        flash("No pending registration found. Please register first.", "warning")
        return redirect(url_for("auth.register"))

    db = get_db()
    record = get_otp_record(db, pending["otp_id"], pending["email"], "register")
    if record is None or not record["Payload_JSON"]:
        session.pop("pending_register_otp", None)
        flash("Your registration session expired. Please register again.", "warning")
        return redirect(url_for("auth.register"))

    payload = json.loads(record["Payload_JSON"])
    conflict_msg = _find_duplicate_contact(
        db, payload["username"], payload["email"], payload.get("mobile_number")
    )
    if conflict_msg:
        session.pop("pending_register_otp", None)
        flash(conflict_msg, "danger")
        return redirect(url_for("auth.register"))

    try:
        new_otp_id = issue_otp(
            db,
            email=pending["email"],
            to_name=payload.get("name", ""),
            purpose="register",
            payload=payload,
            enforce_cooldown=True,
        )
        session["pending_register_otp"] = {
            "otp_id": new_otp_id,
            "email": pending["email"],
            "name": payload.get("name", ""),
        }
        flash(f"A new verification OTP has been sent to {pending['email']}.", "info")
    except OTPCooldownError as exc:
        flash(str(exc), "warning")
    except BrevoEmailError as exc:
        flash(str(exc), "danger")
    except sqlite3.Error:
        db.rollback()
        flash("Unable to resend verification OTP right now.", "danger")

    return redirect(url_for("auth.verify_register_otp"))


@auth_bp.route("/register/cancel")
def cancel_register_otp():
    """Clear pending registration OTP state and return to registration."""
    session.pop("pending_register_otp", None)
    return redirect(url_for("auth.register"))


def _handle_login(admin_portal=False):
    """Shared authentication handler enforcing separate user and admin login panels."""
    template = "admin_login.html" if admin_portal else "login.html"
    current = get_current_user()
    if current is not None:
        if admin_portal:
            if is_admin_user(current):
                return redirect(url_for("admin.dashboard"))
            flash(
                "Please log out of your user account before signing into the Admin Login panel.",
                "warning",
            )
            return redirect(url_for("products.index"))
        if is_admin_user(current):
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("products.index"))

    if request.method == "POST":
        raw_identifier = request.form.get("identifier", "").strip()
        identifier = raw_identifier.lower()
        password = request.form.get("password", "")

        if not identifier or not password:
            flash("Please enter both your login ID and password.", "danger")
            return render_template(template)

        db = get_db()
        if admin_portal:
            user = db.execute(
                "SELECT * FROM users WHERE lower(Username) = ? OR lower(Email) = ?",
                (identifier, identifier),
            ).fetchone()
        else:
            mobile_lookup = normalize_mobile(raw_identifier)
            if mobile_lookup:
                user = db.execute(
                    "SELECT * FROM users WHERE lower(Username) = ? OR lower(Email) = ? OR Mobile_Number = ?",
                    (identifier, identifier, mobile_lookup),
                ).fetchone()
            else:
                user = db.execute(
                    "SELECT * FROM users WHERE lower(Username) = ? OR lower(Email) = ?",
                    (identifier, identifier),
                ).fetchone()

        if user is None or not check_password_hash(user["Password"], password):
            flash("Invalid username/email or password.", "danger")
            return render_template(template)

        if user["Account_Status"] != "Active":
            flash("Your account has been deactivated. Contact an administrator.", "danger")
            return render_template(template)

        user_is_admin = is_admin_user(user)
        if admin_portal and not user_is_admin:
            flash(
                "Access denied: Only the authorized administrator can sign in here.",
                "danger",
            )
            return render_template(template)

        if not admin_portal and user_is_admin:
            flash(
                "Administrator accounts must sign in through the Admin Login panel.",
                "warning",
            )
            return redirect(url_for("auth.admin_login"))

        session.clear()
        session["user_id"] = user["User_ID"]
        session["role"] = "admin" if user_is_admin else "user"
        flash(f"Welcome back, {user['Name']}!", "success")

        next_url = request.args.get("next") or request.form.get("next")
        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        if admin_portal:
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("products.index"))

    return render_template(template)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate standard users by username or email (SRS 3.2.1.2)."""
    return _handle_login(admin_portal=False)


@auth_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    """Dedicated login panel for the authorized administrator (SRS 3.2.9.1)."""
    return _handle_login(admin_portal=True)


@auth_bp.route("/logout")
def logout():
    """Terminate the active session (SRS 3.2.1.4)."""
    was_admin = is_admin_user(get_current_user())
    session.clear()
    flash("You have been logged out securely.", "info")
    if was_admin:
        return redirect(url_for("auth.admin_login"))
    return redirect(url_for("products.index"))


@auth_bp.route("/recover-password", methods=["GET", "POST"])
def recover_password():
    """Initiate password recovery via email/mobile + username and send email OTP (SRS 3.2.1.3)."""
    if request.method == "POST":
        raw_contact = (
            request.form.get("identifier") or request.form.get("email") or ""
        ).strip()
        contact_lower = raw_contact.lower()
        username = request.form.get("username", "").strip().lower()

        if not raw_contact or not username:
            flash(
                "Registered email/mobile number and username are required for password recovery.",
                "danger",
            )
            return render_template("recover_password.html", form=request.form)

        db = get_db()
        used_mobile = False
        if EMAIL_REGEX.match(contact_lower):
            user = db.execute(
                "SELECT * FROM users WHERE lower(Email) = ? AND lower(Username) = ?",
                (contact_lower, username),
            ).fetchone()
        else:
            mobile_lookup = normalize_mobile(raw_contact)
            if mobile_lookup is None:
                flash(
                    "Please enter a valid registered email address or mobile number.",
                    "danger",
                )
                return render_template("recover_password.html", form=request.form)
            used_mobile = True
            user = db.execute(
                "SELECT * FROM users WHERE Mobile_Number = ? AND lower(Username) = ?",
                (mobile_lookup, username),
            ).fetchone()

        if user is None:
            flash(
                "No account matched that email/mobile number and username combination.",
                "danger",
            )
            return render_template("recover_password.html", form=request.form)

        if user["Account_Status"] != "Active":
            flash("Your account has been deactivated. Contact an administrator.", "danger")
            return render_template("recover_password.html", form=request.form)

        user_email = user["Email"].strip().lower()
        payload = {"user_id": user["User_ID"], "username": user["Username"].lower()}
        try:
            otp_id = issue_otp(
                db,
                email=user_email,
                to_name=user["Name"],
                purpose="recover_password",
                payload=payload,
                enforce_cooldown=True,
            )
            session["pending_recovery_otp"] = {
                "otp_id": otp_id,
                "email": user_email,
                "username": username,
            }
            target_label = _mask_email(user_email) if used_mobile else user_email
            flash(
                f"A 6-digit password reset OTP has been sent to {target_label}.",
                "info",
            )
            return redirect(url_for("auth.recover_password_verify"))
        except OTPCooldownError as exc:
            flash(str(exc), "warning")
            pending = session.get("pending_recovery_otp")
            if pending and pending.get("email") == user_email:
                return redirect(url_for("auth.recover_password_verify"))
            return render_template("recover_password.html", form=request.form)
        except BrevoEmailError as exc:
            flash(str(exc), "danger")
            return render_template("recover_password.html", form=request.form)
        except sqlite3.Error:
            db.rollback()
            flash("Could not initiate password reset due to a system error.", "danger")

    return render_template("recover_password.html", form={})


@auth_bp.route("/recover-password/verify", methods=["GET", "POST"])
def recover_password_verify():
    """Verify password recovery OTP and update user password."""
    pending = session.get("pending_recovery_otp")
    if not pending or not pending.get("otp_id") or not pending.get("email"):
        flash("Please verify your email and username to request a password reset OTP.", "warning")
        return redirect(url_for("auth.recover_password"))

    db = get_db()
    record = get_otp_record(db, pending["otp_id"], pending["email"], "recover_password")
    if record is None:
        session.pop("pending_recovery_otp", None)
        flash("Your password recovery session expired. Please request a new OTP.", "warning")
        return redirect(url_for("auth.recover_password"))

    if request.method == "POST":
        otp_code = request.form.get("otp_code", "").strip()
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not otp_code or not new_password:
            flash("All fields are required to reset your password.", "danger")
        elif len(new_password) < 6:
            flash("New password must be at least 6 characters long.", "danger")
        elif new_password != confirm_password:
            flash("Passwords do not match.", "danger")
        else:
            ok, err_msg, payload = verify_otp(
                db, pending["otp_id"], pending["email"], "recover_password", otp_code
            )
            if not ok:
                flash(err_msg, "danger")
            else:
                user = db.execute(
                    "SELECT User_ID, Account_Status FROM users WHERE User_ID = ? AND lower(Email) = ?",
                    (payload.get("user_id"), pending["email"]),
                ).fetchone()
                if user is None or user["Account_Status"] != "Active":
                    db.commit()
                    session.pop("pending_recovery_otp", None)
                    flash("This account is not eligible for password reset.", "danger")
                    return redirect(url_for("auth.login"))

                try:
                    db.execute(
                        "UPDATE users SET Password = ? WHERE User_ID = ?",
                        (generate_password_hash(new_password), user["User_ID"]),
                    )
                    db.commit()
                    session.pop("pending_recovery_otp", None)
                    flash(
                        "Password reset successfully! Please log in with your new password.",
                        "success",
                    )
                    return redirect(url_for("auth.login"))
                except sqlite3.Error:
                    db.rollback()
                    flash("Could not reset password due to a system error.", "danger")

    ctx = _otp_ui_context(db, pending["email"], "recover_password")
    return render_template(
        "verify_otp.html",
        page_title="Verify Password Reset OTP - OPRMS",
        heading="Verify OTP & Reset Password",
        subtitle=f"Enter the 6-digit verification code sent to {pending['email']} and choose a new password.",
        submit_label="Verify OTP & Reset Password",
        resend_url=url_for("auth.resend_recovery_otp"),
        cancel_url=url_for("auth.cancel_recovery_otp"),
        cancel_label="Start over / Back to Password Recovery",
        **ctx,
    )


@auth_bp.route("/recover-password/resend-otp", methods=["POST"])
def resend_recovery_otp():
    """Resend password recovery OTP with cooldown enforcement."""
    pending = session.get("pending_recovery_otp")
    if not pending or not pending.get("otp_id") or not pending.get("email"):
        flash("Please request a password reset OTP first.", "warning")
        return redirect(url_for("auth.recover_password"))

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE lower(Email) = ? AND lower(Username) = ? AND Account_Status = 'Active'",
        (pending["email"], pending.get("username", "")),
    ).fetchone()
    if user is None:
        session.pop("pending_recovery_otp", None)
        flash("No active account matched for password recovery.", "danger")
        return redirect(url_for("auth.recover_password"))

    try:
        new_otp_id = issue_otp(
            db,
            email=pending["email"],
            to_name=user["Name"],
            purpose="recover_password",
            payload={"user_id": user["User_ID"], "username": user["Username"].lower()},
            enforce_cooldown=True,
        )
        session["pending_recovery_otp"] = {
            "otp_id": new_otp_id,
            "email": pending["email"],
            "username": pending.get("username", ""),
        }
        flash(f"A new password reset OTP has been sent to {pending['email']}.", "info")
    except OTPCooldownError as exc:
        flash(str(exc), "warning")
    except BrevoEmailError as exc:
        flash(str(exc), "danger")
    except sqlite3.Error:
        db.rollback()
        flash("Unable to resend password reset OTP right now.", "danger")

    return redirect(url_for("auth.recover_password_verify"))


@auth_bp.route("/recover-password/cancel")
def cancel_recovery_otp():
    """Clear pending password recovery OTP state."""
    session.pop("pending_recovery_otp", None)
    return redirect(url_for("auth.recover_password"))


@auth_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    """View and update user profile or change password (SRS 3.2.2)."""
    db = get_db()
    user = get_current_user()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "update_profile":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            raw_mobile = request.form.get("mobile_number", "").strip()
            mobile_number = None
            mobile_valid = True
            if raw_mobile:
                mobile_number = normalize_mobile(raw_mobile)
                mobile_valid = mobile_number is not None

            if not name or not email or not EMAIL_REGEX.match(email):
                flash("Please provide a valid name and email address.", "danger")
            elif not mobile_valid:
                flash(
                    "Please enter a valid mobile number (10 to 15 digits, optional + country code).",
                    "danger",
                )
            elif is_admin_user(user) and email != (user["Email"] or "").strip().lower():
                flash("The designated administrator email cannot be changed here.", "warning")
            else:
                conflict_msg = _find_duplicate_contact(
                    db, None, email, mobile_number, exclude_user_id=user["User_ID"]
                )
                if conflict_msg:
                    flash(conflict_msg, "danger")
                else:
                    try:
                        db.execute(
                            "UPDATE users SET Name = ?, Email = ?, Mobile_Number = ? WHERE User_ID = ?",
                            (name, email, mobile_number, user["User_ID"]),
                        )
                        db.commit()
                        flash("Profile updated successfully.", "success")
                        return redirect(url_for("auth.profile"))
                    except sqlite3.Error:
                        db.rollback()
                        flash("Unable to update profile right now.", "danger")

        elif action == "change_password":
            current_pw = request.form.get("current_password", "")
            new_pw = request.form.get("new_password", "")
            confirm_pw = request.form.get("confirm_password", "")
            if not check_password_hash(user["Password"], current_pw):
                flash("Current password is incorrect.", "danger")
            elif len(new_pw) < 6:
                flash("New password must be at least 6 characters long.", "danger")
            elif new_pw != confirm_pw:
                flash("New passwords do not match.", "danger")
            else:
                try:
                    db.execute(
                        "UPDATE users SET Password = ? WHERE User_ID = ?",
                        (generate_password_hash(new_pw), user["User_ID"]),
                    )
                    db.commit()
                    flash("Password changed successfully.", "success")
                    return redirect(url_for("auth.profile"))
                except sqlite3.Error:
                    db.rollback()
                    flash("Unable to change password right now.", "danger")

        elif action == "mark_notifications_read":
            db.execute(
                "UPDATE notifications SET Is_Read = 1 WHERE User_ID = ?",
                (user["User_ID"],),
            )
            db.commit()
            flash("Notifications marked as read.", "info")
            return redirect(url_for("auth.profile"))

    user = get_current_user()
    notifications = db.execute(
        """
        SELECT * FROM notifications
        WHERE User_ID = ?
        ORDER BY Notification_ID DESC
        LIMIT 20
        """,
        (user["User_ID"],),
    ).fetchall()
    return render_template("profile.html", profile_user=user, notifications=notifications)
