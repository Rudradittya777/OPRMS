import html
import json
import urllib.error
import urllib.request
from flask import current_app


class BrevoEmailError(Exception):
    """Raised when Brevo transactional email configuration or delivery fails."""


_OTP_TEMPLATE_COPY = {
    "register": {
        "subject": "Verify Your OPRMS Email Address",
        "heading": "Verify Your Email Address",
        "intro": (
            "Thank you for registering with the Online Product Rating Management System "
            "(OPRMS). Enter the verification code below to activate your account:"
        ),
        "footer": "If you did not request an OPRMS account, you can safely ignore this email.",
    },
    "recover_password": {
        "subject": "OPRMS Password Reset Verification Code",
        "heading": "Reset Your Password",
        "intro": (
            "We received a request to reset the password for your Online Product Rating "
            "Management System (OPRMS) account. Enter the verification code below to proceed:"
        ),
        "footer": (
            "If you did not request a password reset, please ignore this email; your "
            "password will remain unchanged."
        ),
    },
}


def send_brevo_email(to_email, to_name, subject, html_content, text_content=None):
    """Send a transactional email via Brevo's HTTP v3 SMTP Email API."""
    api_key = (current_app.config.get("BREVO_API_KEY") or "").strip()
    sender_email = (current_app.config.get("BREVO_SENDER_EMAIL") or "").strip()
    sender_name = (current_app.config.get("BREVO_SENDER_NAME") or "OPRMS").strip() or "OPRMS"
    api_url = (
        current_app.config.get("BREVO_API_URL") or "https://api.brevo.com/v3/smtp/email"
    ).strip()

    if (
        not api_key
        or not sender_email
        or api_key == "your-brevo-api-key-here"
        or sender_email == "your-verified-sender@example.com"
    ):
        raise BrevoEmailError(
            "Brevo email service is not configured. Please set BREVO_API_KEY and "
            "BREVO_SENDER_EMAIL in your .env file or environment variables."
        )

    recipient = {"email": (to_email or "").strip()}
    clean_name = (to_name or "").strip()
    if clean_name:
        recipient["name"] = clean_name

    payload = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [recipient],
        "subject": subject,
        "htmlContent": html_content,
    }
    if text_content:
        payload["textContent"] = text_content

    request_body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=request_body,
        method="POST",
        headers={
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": api_key,
            "User-Agent": "OPRMS-Flask/1.0",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            status_code = (
                response.status if hasattr(response, "status") else response.getcode()
            )
            if status_code < 200 or status_code >= 300:
                raise BrevoEmailError(
                    f"Brevo email API returned unexpected status {status_code}."
                )
            raw_body = response.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw_body) if raw_body else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        current_app.logger.error(
            "Brevo API HTTP error (%s): %s", exc.code, err_body
        )
        raise BrevoEmailError(
            "Failed to send verification email via Brevo. Please verify your Brevo API "
            "key and verified sender email configuration."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        current_app.logger.error("Brevo API network error: %s", exc)
        raise BrevoEmailError(
            "Unable to connect to Brevo email service. Please check your internet "
            "connection and try again."
        ) from exc


def send_otp_email(to_email, to_name, otp_code, purpose, expiry_minutes):
    """Build and send a formatted 6-digit OTP email for registration or recovery."""
    copy = _OTP_TEMPLATE_COPY.get(purpose)
    if copy is None:
        raise ValueError(f"Unsupported OTP email purpose: {purpose}")

    safe_name = html.escape((to_name or "User").strip() or "User")
    safe_heading = html.escape(copy["heading"])
    safe_intro = html.escape(copy["intro"])
    safe_footer = html.escape(copy["footer"])
    safe_code = html.escape(str(otp_code))

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:24px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <div style="max-width:520px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">
    <div style="background:#0f172a;color:#ffffff;padding:18px 24px;font-size:18px;font-weight:700;">
      <span style="color:#fbbf24;">&#9733;</span> OPRMS
    </div>
    <div style="padding:24px;">
      <h2 style="margin:0 0 12px;font-size:20px;color:#0f172a;">{safe_heading}</h2>
      <p style="margin:0 0 14px;font-size:14px;line-height:1.6;">Hello {safe_name},</p>
      <p style="margin:0 0 20px;font-size:14px;line-height:1.6;color:#334155;">{safe_intro}</p>
      <div style="text-align:center;margin:24px 0;">
        <span style="display:inline-block;padding:12px 28px;font-size:28px;font-weight:700;letter-spacing:8px;color:#1d4ed8;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;">
          {safe_code}
        </span>
      </div>
      <p style="margin:0 0 10px;font-size:13px;color:#475569;">
        This code will expire in <strong>{int(expiry_minutes)} minutes</strong>. Do not share this code with anyone.
      </p>
      <p style="margin:0;font-size:12px;color:#64748b;">{safe_footer}</p>
    </div>
  </div>
</body>
</html>"""

    text_content = (
        f"Hello {(to_name or 'User').strip() or 'User'},\n\n"
        f"{copy['intro']}\n\n"
        f"Your OPRMS verification code is: {otp_code}\n\n"
        f"This code expires in {int(expiry_minutes)} minutes.\n"
        f"{copy['footer']}\n"
    )

    return send_brevo_email(
        to_email=to_email,
        to_name=to_name,
        subject=copy["subject"],
        html_content=html_content,
        text_content=text_content,
    )
