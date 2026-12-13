import json
import math
import secrets
from datetime import datetime, timedelta
from flask import current_app
from werkzeug.security import generate_password_hash, check_password_hash
from email_service import BrevoEmailError, send_otp_email

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


class OTPCooldownError(Exception):
    """Raised when an OTP resend is requested before the cooldown period elapses."""

    def __init__(self, remaining_seconds):
        self.remaining_seconds = remaining_seconds
        super().__init__(
            f"Please wait {remaining_seconds} second(s) before requesting a new OTP."
        )


def generate_otp_code(length=6):
    """Generate a cryptographically random numeric OTP string."""
    return f"{secrets.randbelow(10 ** length):0{length}d}"


def get_resend_cooldown_remaining(db, email, purpose, cooldown_seconds):
    """Return remaining cooldown seconds for the latest OTP, or 0 if allowed."""
    if cooldown_seconds <= 0:
        return 0

    latest = db.execute(
        """
        SELECT Created_At
        FROM email_otps
        WHERE lower(Email) = ? AND Purpose = ?
        ORDER BY OTP_ID DESC
        LIMIT 1
        """,
        (email.strip().lower(), purpose),
    ).fetchone()

    if latest is None:
        return 0

    created_at = datetime.strptime(latest["Created_At"], TIMESTAMP_FORMAT)
    elapsed = (datetime.now() - created_at).total_seconds()
    if 0 <= elapsed < cooldown_seconds:
        return max(1, math.ceil(cooldown_seconds - elapsed))
    return 0


def issue_otp(db, email, to_name, purpose, payload=None, enforce_cooldown=False):
    """
    Create, store (hashed), and send a 6-digit email OTP via Brevo.
    Rolls back database writes if Brevo delivery fails.
    """
    normalized_email = email.strip().lower()
    expiry_minutes = max(1, int(current_app.config.get("OTP_EXPIRY_MINUTES", 10)))
    cooldown_seconds = max(0, int(current_app.config.get("OTP_RESEND_COOLDOWN_SECONDS", 60)))

    if enforce_cooldown:
        remaining = get_resend_cooldown_remaining(
            db, normalized_email, purpose, cooldown_seconds
        )
        if remaining > 0:
            raise OTPCooldownError(remaining)

    otp_code = generate_otp_code(6)
    otp_hash = generate_password_hash(otp_code)
    now = datetime.now()
    created_at = now.strftime(TIMESTAMP_FORMAT)
    expires_at = (now + timedelta(minutes=expiry_minutes)).strftime(TIMESTAMP_FORMAT)
    payload_json = json.dumps(payload) if payload is not None else None

    try:
        db.execute(
            """
            UPDATE email_otps
            SET Is_Used = 1
            WHERE lower(Email) = ? AND Purpose = ? AND Is_Used = 0
            """,
            (normalized_email, purpose),
        )
        cur = db.execute(
            """
            INSERT INTO email_otps (
                Email, Purpose, OTP_Hash, Payload_JSON, Attempts, Is_Used, Created_At, Expires_At
            )
            VALUES (?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                normalized_email,
                purpose,
                otp_hash,
                payload_json,
                created_at,
                expires_at,
            ),
        )
        otp_id = cur.lastrowid
        send_otp_email(
            to_email=normalized_email,
            to_name=to_name,
            otp_code=otp_code,
            purpose=purpose,
            expiry_minutes=expiry_minutes,
        )
        db.commit()
        return otp_id
    except BrevoEmailError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


def get_otp_record(db, otp_id, email, purpose):
    """Fetch an OTP record matching ID, email, and purpose."""
    if not otp_id or not email:
        return None
    return db.execute(
        """
        SELECT * FROM email_otps
        WHERE OTP_ID = ? AND lower(Email) = ? AND Purpose = ?
        """,
        (otp_id, email.strip().lower(), purpose),
    ).fetchone()


def verify_otp(db, otp_id, email, purpose, submitted_otp):
    """
    Validate a submitted 6-digit OTP against the stored hash, expiry, and attempt limit.
    Returns (ok, error_message, payload_dict).
    On success, marks the OTP as used in the current transaction (caller commits).
    """
    code = (submitted_otp or "").strip()
    if not code:
        return False, "Please enter the 6-digit verification code.", None

    row = get_otp_record(db, otp_id, email, purpose)
    if row is None or row["Is_Used"] != 0:
        return (
            False,
            "No active verification code found. Please request a new OTP.",
            None,
        )

    expires_at = datetime.strptime(row["Expires_At"], TIMESTAMP_FORMAT)
    if datetime.now() > expires_at:
        db.execute("UPDATE email_otps SET Is_Used = 1 WHERE OTP_ID = ?", (otp_id,))
        db.commit()
        return (
            False,
            "Your verification code has expired. Please request a new OTP.",
            None,
        )

    max_attempts = max(1, int(current_app.config.get("OTP_MAX_ATTEMPTS", 5)))
    if row["Attempts"] >= max_attempts:
        db.execute("UPDATE email_otps SET Is_Used = 1 WHERE OTP_ID = ?", (otp_id,))
        db.commit()
        return (
            False,
            "Too many incorrect attempts. Please request a new OTP.",
            None,
        )

    if not (code.isdigit() and len(code) == 6) or not check_password_hash(
        row["OTP_Hash"], code
    ):
        new_attempts = row["Attempts"] + 1
        if new_attempts >= max_attempts:
            db.execute(
                "UPDATE email_otps SET Attempts = ?, Is_Used = 1 WHERE OTP_ID = ?",
                (new_attempts, otp_id),
            )
            db.commit()
            return (
                False,
                "Invalid OTP code. Maximum attempts reached; please request a new OTP.",
                None,
            )

        db.execute(
            "UPDATE email_otps SET Attempts = ? WHERE OTP_ID = ?",
            (new_attempts, otp_id),
        )
        db.commit()
        remaining = max_attempts - new_attempts
        return (
            False,
            f"Invalid OTP code. {remaining} attempt(s) remaining.",
            None,
        )

    db.execute("UPDATE email_otps SET Is_Used = 1 WHERE OTP_ID = ?", (otp_id,))
    payload = json.loads(row["Payload_JSON"]) if row["Payload_JSON"] else {}
    return True, None, payload
