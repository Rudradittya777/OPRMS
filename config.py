import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(dotenv_path):
    """Load key=value pairs from a .env file if present without overriding env vars."""
    if not os.path.isfile(dotenv_path):
        return
    with open(dotenv_path, "r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            if key:
                os.environ.setdefault(key, value)


def _int_env(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _normalize_database_url(url):
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://"):]
    return raw


_load_dotenv(os.path.join(BASE_DIR, ".env"))


class Config:
    SECRET_KEY = os.environ.get("OPRMS_SECRET_KEY", "oprms-dev-secret-key-2026")
    DATABASE_PATH = os.environ.get(
        "OPRMS_DB_PATH", os.path.join(BASE_DIR, "oprms.db")
    )
    DATABASE_URL = _normalize_database_url(os.environ.get("DATABASE_URL", ""))
    # Brevo Transactional Email API v3 configuration
    BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
    BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
    BREVO_SENDER_NAME = os.environ.get("BREVO_SENDER_NAME", "OPRMS").strip() or "OPRMS"
    BREVO_API_URL = os.environ.get(
        "BREVO_API_URL", "https://api.brevo.com/v3/smtp/email"
    ).strip()

    # Email OTP security policy
    OTP_EXPIRY_MINUTES = _int_env("OTP_EXPIRY_MINUTES", 10)
    OTP_RESEND_COOLDOWN_SECONDS = _int_env("OTP_RESEND_COOLDOWN_SECONDS", 60)
    OTP_MAX_ATTEMPTS = _int_env("OTP_MAX_ATTEMPTS", 5)

    # Only this email address is permitted to hold administrator privileges
    ONLY_ADMIN_EMAIL = (
        os.environ.get("ONLY_ADMIN_EMAIL", "rudradittyabhattacharjee777@gmail.com")
        .strip()
        .lower()
    )
    # Optional startup bootstrap for the sole admin (recommended on Render)
    ONLY_ADMIN_NAME = (
        os.environ.get("ONLY_ADMIN_NAME", "Rudradittya Bhattacharjee").strip()
        or "Administrator"
    )
    ONLY_ADMIN_USERNAME = (
        os.environ.get("ONLY_ADMIN_USERNAME", "rudradittya").strip().lower()
        or "rudradittya"
    )
    ONLY_ADMIN_MOBILE = os.environ.get("ONLY_ADMIN_MOBILE", "").strip()
    ONLY_ADMIN_PASSWORD = os.environ.get("ONLY_ADMIN_PASSWORD", "")

    # Prohibited words used by automated inappropriate-review flagging (SRS 3.2.6.1)
    PROHIBITED_WORDS = (
        "spam",
        "scam",
        "fraud",
        "fake",
        "idiot",
        "stupid",
        "garbage",
        "trash",
        "abuse",
        "hate",
    )
