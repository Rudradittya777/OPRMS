import re
from datetime import datetime
import sqlite3
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash, check_password_hash
from database import get_db
from routes import get_current_user, login_required

auth_bp = Blueprint("auth", __name__)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """Register a new user account (SRS 3.2.1.1)."""
    if get_current_user() is not None:
        return redirect(url_for("products.index"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not name or not username or not email or not password:
            flash("All registration fields are required.", "danger")
            return render_template("register.html", form=request.form)

        if not EMAIL_REGEX.match(email):
            flash("Please enter a valid email address.", "danger")
            return render_template("register.html", form=request.form)

        if len(password) < 6:
            flash("Password must be at least 6 characters long.", "danger")
            return render_template("register.html", form=request.form)

        if password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("register.html", form=request.form)

        db = get_db()
        existing = db.execute(
            "SELECT User_ID FROM users WHERE lower(Username) = ? OR lower(Email) = ?",
            (username, email),
        ).fetchone()
        if existing:
            flash("Username or email is already registered.", "danger")
            return render_template("register.html", form=request.form)

        try:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            db.execute(
                """
                INSERT INTO users (Name, Username, Email, Password, Account_Status, Role, Created_At)
                VALUES (?, ?, ?, ?, 'Active', 'user', ?)
                """,
                (name, username, email, generate_password_hash(password), now),
            )
            db.commit()
            flash("Registration successful! You can now log in.", "success")
            return redirect(url_for("auth.login"))
        except sqlite3.Error:
            db.rollback()
            flash("Unable to complete registration right now. Please try again.", "danger")

    return render_template("register.html", form={})


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate user or admin by username or email (SRS 3.2.1.2, 3.2.9.1)."""
    if get_current_user() is not None:
        return redirect(url_for("products.index"))

    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip().lower()
        password = request.form.get("password", "")

        if not identifier or not password:
            flash("Please enter both username/email and password.", "danger")
            return render_template("login.html")

        db = get_db()
        user = db.execute(
            "SELECT * FROM users WHERE lower(Username) = ? OR lower(Email) = ?",
            (identifier, identifier),
        ).fetchone()

        if user is None or not check_password_hash(user["Password"], password):
            flash("Invalid username/email or password.", "danger")
            return render_template("login.html")

        if user["Account_Status"] != "Active":
            flash("Your account has been deactivated. Contact an administrator.", "danger")
            return render_template("login.html")

        session.clear()
        session["user_id"] = user["User_ID"]
        session["role"] = user["Role"]
        flash(f"Welcome back, {user['Name']}!", "success")

        next_url = request.args.get("next") or request.form.get("next")
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        if user["Role"] == "admin":
            return redirect(url_for("admin.dashboard"))
        return redirect(url_for("products.index"))

    return render_template("login.html")


@auth_bp.route("/logout")
def logout():
    """Terminate the active session (SRS 3.2.1.4)."""
    session.clear()
    flash("You have been logged out securely.", "info")
    return redirect(url_for("products.index"))


@auth_bp.route("/recover-password", methods=["GET", "POST"])
def recover_password():
    """Allow password recovery by verifying registered email + username (SRS 3.2.1.3)."""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip().lower()
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not email or not username or not new_password:
            flash("All fields are required for password recovery.", "danger")
            return render_template("recover_password.html")

        if len(new_password) < 6:
            flash("New password must be at least 6 characters long.", "danger")
            return render_template("recover_password.html")

        if new_password != confirm_password:
            flash("Passwords do not match.", "danger")
            return render_template("recover_password.html")

        db = get_db()
        user = db.execute(
            "SELECT * FROM users WHERE lower(Email) = ? AND lower(Username) = ?",
            (email, username),
        ).fetchone()
        if user is None:
            flash("No account matched that email and username combination.", "danger")
            return render_template("recover_password.html")

        try:
            db.execute(
                "UPDATE users SET Password = ? WHERE User_ID = ?",
                (generate_password_hash(new_password), user["User_ID"]),
            )
            db.commit()
            flash("Password reset successfully! Please log in with your new password.", "success")
            return redirect(url_for("auth.login"))
        except sqlite3.Error:
            db.rollback()
            flash("Could not reset password due to a system error.", "danger")

    return render_template("recover_password.html")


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
            if not name or not email or not EMAIL_REGEX.match(email):
                flash("Please provide a valid name and email address.", "danger")
            else:
                duplicate = db.execute(
                    "SELECT User_ID FROM users WHERE lower(Email) = ? AND User_ID != ?",
                    (email, user["User_ID"]),
                ).fetchone()
                if duplicate:
                    flash("That email address is already used by another account.", "danger")
                else:
                    try:
                        db.execute(
                            "UPDATE users SET Name = ?, Email = ? WHERE User_ID = ?",
                            (name, email, user["User_ID"]),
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
