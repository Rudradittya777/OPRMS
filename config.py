import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Config:
    SECRET_KEY = os.environ.get("OPRMS_SECRET_KEY", "oprms-dev-secret-key-2026")
    DATABASE_PATH = os.environ.get(
        "OPRMS_DB_PATH", os.path.join(BASE_DIR, "oprms.db")
    )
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
