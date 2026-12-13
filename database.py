import os
import re
import sqlite3
from datetime import datetime, timedelta
from flask import g, current_app
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import psycopg2

    DB_ERRORS = (sqlite3.Error, psycopg2.Error)
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg2.IntegrityError)
except ImportError:
    psycopg2 = None
    DB_ERRORS = (sqlite3.Error,)
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,)

MOBILE_CLEAN_REGEX = re.compile(r"[\s\-().]+")

_CANONICAL_COLUMNS = {
    "user_id": "User_ID",
    "name": "Name",
    "username": "Username",
    "email": "Email",
    "mobile_number": "Mobile_Number",
    "password": "Password",
    "account_status": "Account_Status",
    "role": "Role",
    "created_at": "Created_At",
    "category_id": "Category_ID",
    "category_name": "Category_Name",
    "product_id": "Product_ID",
    "product_name": "Product_Name",
    "description": "Description",
    "price": "Price",
    "product_status": "Product_Status",
    "rating_id": "Rating_ID",
    "rating_value": "Rating_Value",
    "rating_date": "Rating_Date",
    "review_id": "Review_ID",
    "rating_id": "Rating_ID",
    "review_text": "Review_Text",
    "review_date": "Review_Date",
    "review_status": "Review_Status",
    "report_id": "Report_ID",
    "reason": "Reason",
    "report_date": "Report_Date",
    "report_status": "Report_Status",
    "notification_id": "Notification_ID",
    "message": "Message",
    "is_read": "Is_Read",
    "otp_id": "OTP_ID",
    "purpose": "Purpose",
    "otp_hash": "OTP_Hash",
    "payload_json": "Payload_JSON",
    "attempts": "Attempts",
    "is_used": "Is_Used",
    "expires_at": "Expires_At",
    "cnt": "cnt",
    "author_name": "Author_Name",
    "author_username": "Author_Username",
    "reporter_username": "Reporter_Username",
}


def normalize_mobile(raw_mobile):
    """Normalize a mobile number to optional '+' plus 10-15 ASCII digits, or None if invalid."""
    cleaned = MOBILE_CLEAN_REGEX.sub("", (raw_mobile or "").strip())
    if not cleaned or not cleaned.isascii():
        return None
    if cleaned.startswith("+"):
        digits = cleaned[1:]
        return ("+" + digits) if digits.isdigit() and 10 <= len(digits) <= 15 else None
    return cleaned if cleaned.isdigit() and 10 <= len(cleaned) <= 15 else None


def _translate_qmarks_to_pg(sql):
    """Convert SQLite '?' placeholders outside string literals to PostgreSQL '%s'."""
    out = []
    in_quote = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == "%" and not in_quote:
            out.append("%%")
        elif ch == "%" and in_quote:
            out.append("%%")
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _CompatRow(dict):
    """Dictionary-and-index row compatible with SQLite Row access across PostgreSQL queries."""

    def __init__(self, columns, values):
        canonical_cols = [
            _CANONICAL_COLUMNS.get(str(col).lower(), str(col)) for col in columns
        ]
        super().__init__(zip(canonical_cols, values))
        self._values = tuple(values)
        self._lower_map = {
            str(col).lower(): val for col, val in zip(columns, values)
        }

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        if super().__contains__(key):
            return super().__getitem__(key)
        if isinstance(key, str) and key.lower() in self._lower_map:
            return self._lower_map[key.lower()]
        raise KeyError(key)

    def get(self, key, default=None):
        if isinstance(key, str) and key.lower() in self._lower_map:
            return self._lower_map[key.lower()]
        return default

    def __contains__(self, key):
        return isinstance(key, str) and key.lower() in self._lower_map


class _PostgresCursor:
    """Cursor wrapper returning _CompatRow instances."""

    def __init__(self, raw_cursor):
        self._cur = raw_cursor
        self.lastrowid = None

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        cols = [desc[0] for desc in (self._cur.description or [])]
        return _CompatRow(cols, row)

    def fetchall(self):
        rows = self._cur.fetchall()
        cols = [desc[0] for desc in (self._cur.description or [])]
        return [_CompatRow(cols, row) for row in rows]


class _PostgresConnection:
    """Minimal sqlite3-like connection wrapper over a psycopg2-compatible connection."""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql, params=()):
        stripped = sql.strip().rstrip(";")
        is_insert = stripped.lstrip().upper().startswith("INSERT INTO ")
        has_returning = "RETURNING " in stripped.upper()
        exec_sql = f"{stripped} RETURNING *" if (is_insert and not has_returning) else stripped
        pg_sql = _translate_qmarks_to_pg(exec_sql)
        raw_cur = self._conn.cursor()
        raw_cur.execute(pg_sql, tuple(params))
        wrapped = _PostgresCursor(raw_cur)
        if is_insert and not has_returning:
            row = raw_cur.fetchone()
            wrapped.lastrowid = row[0] if row else None
        return wrapped

    def executemany(self, sql, seq_of_params):
        pg_sql = _translate_qmarks_to_pg(sql.strip().rstrip(";"))
        raw_cur = self._conn.cursor()
        raw_cur.executemany(pg_sql, list(seq_of_params))
        return _PostgresCursor(raw_cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def _open_postgres_connection(database_url):
    if psycopg2 is None:
        raise RuntimeError(
            "DATABASE_URL is configured, but psycopg2-binary is not installed. "
            "Install dependencies from requirements.txt."
        )
    return _PostgresConnection(psycopg2.connect(database_url))


def _open_connection(db_path=None, database_url=None):
    url = (database_url if database_url is not None else current_app.config.get("DATABASE_URL")) or ""
    url = url.strip()
    if url:
        return _open_postgres_connection(url), True
    path = db_path or current_app.config["DATABASE_PATH"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn, False


def get_db():
    """Return a per-request database connection (PostgreSQL if DATABASE_URL is set, else SQLite)."""
    if "db" not in g:
        conn, _ = _open_connection()
        g.db = conn
    return g.db


def close_db(e=None):
    """Close the per-request database connection at the end of a request."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def sync_single_admin(conn, only_admin_email):
    """Ensure only the configured admin email holds the 'admin' role."""
    target_email = (only_admin_email or "").strip().lower()
    if not target_email:
        return
    conn.execute(
        "UPDATE users SET Role = 'user' WHERE lower(Email) != ? AND Role = 'admin'",
        (target_email,),
    )
    if target_email != "admin@oprms.local":
        conn.execute(
            """
            UPDATE users
            SET Role = 'user', Account_Status = 'Inactive'
            WHERE lower(Email) = 'admin@oprms.local'
            """
        )
    conn.execute(
        "UPDATE users SET Role = 'admin' WHERE lower(Email) = ?",
        (target_email,),
    )


def bootstrap_only_admin(conn, admin_bootstrap):
    """
    Create or synchronize the designated sole administrator account on startup
    when ONLY_ADMIN_PASSWORD is configured (prevents Render restarts from losing admin access).
    """
    if not admin_bootstrap:
        return
    email = (admin_bootstrap.get("email") or "").strip().lower()
    password = admin_bootstrap.get("password") or ""
    if not email or not password:
        return

    name = (admin_bootstrap.get("name") or "Administrator").strip() or "Administrator"
    desired_username = (admin_bootstrap.get("username") or "rudradittya").strip().lower() or "rudradittya"
    raw_mobile = (admin_bootstrap.get("mobile_number") or "").strip()
    mobile_number = normalize_mobile(raw_mobile) if raw_mobile else None

    existing = conn.execute(
        "SELECT User_ID, Password, Mobile_Number FROM users WHERE lower(Email) = ?",
        (email,),
    ).fetchone()
    if existing is not None:
        updates = ["Account_Status = 'Active'", "Role = 'admin'"]
        params = []
        if not check_password_hash(existing["Password"], password):
            updates.append("Password = ?")
            params.append(generate_password_hash(password))
        if mobile_number and not existing["Mobile_Number"]:
            mob_taken = conn.execute(
                "SELECT User_ID FROM users WHERE Mobile_Number = ? AND User_ID != ?",
                (mobile_number, existing["User_ID"]),
            ).fetchone()
            if not mob_taken:
                updates.append("Mobile_Number = ?")
                params.append(mobile_number)
        params.append(existing["User_ID"])
        conn.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE User_ID = ?",
            tuple(params),
        )
        return

    username = desired_username
    clash = conn.execute(
        "SELECT User_ID FROM users WHERE lower(Username) = ?",
        (username,),
    ).fetchone()
    if clash is not None:
        username = email

    if mobile_number:
        mob_clash = conn.execute(
            "SELECT User_ID FROM users WHERE Mobile_Number = ?",
            (mobile_number,),
        ).fetchone()
        if mob_clash is not None:
            mobile_number = None

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT INTO users (Name, Username, Email, Mobile_Number, Password, Account_Status, Role, Created_At)
        VALUES (?, ?, ?, ?, ?, 'Active', 'admin', ?)
        """,
        (name, username, email, mobile_number, generate_password_hash(password), now),
    )


def _schema_statements(is_postgres):
    pk_def = "SERIAL PRIMARY KEY" if is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
    price_type = "DOUBLE PRECISION" if is_postgres else "REAL"
    return [
        f"""
        CREATE TABLE IF NOT EXISTS users (
            User_ID {pk_def},
            Name TEXT NOT NULL,
            Username TEXT NOT NULL UNIQUE,
            Email TEXT NOT NULL UNIQUE,
            Mobile_Number TEXT,
            Password TEXT NOT NULL,
            Account_Status TEXT NOT NULL DEFAULT 'Active' CHECK (Account_Status IN ('Active', 'Inactive')),
            Role TEXT NOT NULL DEFAULT 'user' CHECK (Role IN ('user', 'admin')),
            Created_At TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS categories (
            Category_ID {pk_def},
            Category_Name TEXT NOT NULL UNIQUE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS products (
            Product_ID {pk_def},
            Product_Name TEXT NOT NULL,
            Category_ID INTEGER NOT NULL,
            Description TEXT NOT NULL,
            Price {price_type} NOT NULL CHECK (Price >= 0),
            Product_Status TEXT NOT NULL DEFAULT 'Active' CHECK (Product_Status IN ('Active', 'Removed')),
            FOREIGN KEY (Category_ID) REFERENCES categories(Category_ID)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS ratings (
            Rating_ID {pk_def},
            User_ID INTEGER NOT NULL,
            Product_ID INTEGER NOT NULL,
            Rating_Value INTEGER NOT NULL CHECK (Rating_Value BETWEEN 1 AND 5),
            Rating_Date TEXT NOT NULL,
            UNIQUE (User_ID, Product_ID),
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE,
            FOREIGN KEY (Product_ID) REFERENCES products(Product_ID) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS reviews (
            Review_ID {pk_def},
            User_ID INTEGER NOT NULL,
            Product_ID INTEGER NOT NULL,
            Rating_ID INTEGER,
            Review_Text TEXT NOT NULL,
            Review_Date TEXT NOT NULL,
            Review_Status TEXT NOT NULL DEFAULT 'Active' CHECK (Review_Status IN ('Active', 'Flagged', 'Removed')),
            UNIQUE (User_ID, Product_ID),
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE,
            FOREIGN KEY (Product_ID) REFERENCES products(Product_ID) ON DELETE CASCADE,
            FOREIGN KEY (Rating_ID) REFERENCES ratings(Rating_ID) ON DELETE SET NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS reports (
            Report_ID {pk_def},
            Review_ID INTEGER NOT NULL,
            User_ID INTEGER NOT NULL,
            Reason TEXT NOT NULL,
            Report_Date TEXT NOT NULL,
            Report_Status TEXT NOT NULL DEFAULT 'Pending' CHECK (Report_Status IN ('Pending', 'Removed', 'Dismissed')),
            FOREIGN KEY (Review_ID) REFERENCES reviews(Review_ID) ON DELETE CASCADE,
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS notifications (
            Notification_ID {pk_def},
            User_ID INTEGER NOT NULL,
            Message TEXT NOT NULL,
            Is_Read INTEGER NOT NULL DEFAULT 0,
            Created_At TEXT NOT NULL,
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS email_otps (
            OTP_ID {pk_def},
            Email TEXT NOT NULL,
            Purpose TEXT NOT NULL CHECK (Purpose IN ('register', 'recover_password')),
            OTP_Hash TEXT NOT NULL,
            Payload_JSON TEXT,
            Attempts INTEGER NOT NULL DEFAULT 0,
            Is_Used INTEGER NOT NULL DEFAULT 0,
            Created_At TEXT NOT NULL,
            Expires_At TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_email_otps_lookup
            ON email_otps (Email, Purpose, Is_Used)
        """,
    ]


def init_db(db_path=None, only_admin_email=None, database_url=None, admin_bootstrap=None):
    """Create tables per SRS 3.2.11, migrate schema, seed demo data if empty, and sync sole admin."""
    conn, is_postgres = _open_connection(db_path=db_path, database_url=database_url)
    try:
        for stmt in _schema_statements(is_postgres):
            conn.execute(stmt)

        if is_postgres:
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS Mobile_Number TEXT")
        else:
            user_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "Mobile_Number" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN Mobile_Number TEXT;")

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_mobile_unique
                ON users (Mobile_Number)
                WHERE Mobile_Number IS NOT NULL AND Mobile_Number != ''
            """
        )

        existing_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if existing_users == 0:
            _seed_demo_data(conn)

        bootstrap_only_admin(conn, admin_bootstrap)

        if only_admin_email:
            sync_single_admin(conn, only_admin_email)

        conn.commit()
    finally:
        conn.close()


def _seed_demo_data(conn):
    now = datetime.now()
    ts = lambda days_ago: (now - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")

    users = [
        ("Admin User", "admin", "admin@oprms.local", generate_password_hash("Admin@123"), "Active", "admin", ts(20)),
        ("Rudradittya Bhattacharjee", "rudra", "rudra@oprms.local", generate_password_hash("User@123"), "Active", "user", ts(18)),
        ("Priyanka Dinda", "priyanka", "priyanka@oprms.local", generate_password_hash("User@123"), "Active", "user", ts(15)),
        ("Nilay Halder", "nilay", "nilay@oprms.local", generate_password_hash("User@123"), "Active", "user", ts(12)),
        ("Adrita Sarkar", "adrita", "adrita@oprms.local", generate_password_hash("User@123"), "Active", "user", ts(10)),
    ]
    conn.executemany(
        """
        INSERT INTO users (Name, Username, Email, Password, Account_Status, Role, Created_At)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        users,
    )

    categories = [
        ("Electronics",),
        ("Books",),
        ("Home & Kitchen",),
        ("Fashion",),
        ("Accessories",),
    ]
    conn.executemany("INSERT INTO categories (Category_Name) VALUES (?)", categories)

    products = [
        ("Sony WH-1000XM5 Wireless Headphones", 1, "Industry-leading noise cancelling wireless over-ear headphones with 30-hour battery life.", 29990.00, "Active"),
        ("Logitech MX Master 3S Mouse", 1, "Ergonomic wireless performance mouse with ultra-fast MagSpeed scrolling and quiet clicks.", 9495.00, "Active"),
        ("Clean Code by Robert C. Martin", 2, "A handbook of agile software craftsmanship with practical guidelines for writing clean code.", 599.00, "Active"),
        ("Software Engineering by Ian Sommerville", 2, "Comprehensive textbook covering requirements, architecture, V-model, and testing.", 749.00, "Active"),
        ("Philips Digital Air Fryer HD9252", 3, "Rapid Air technology air fryer with 7 presets and digital touch screen for low-oil cooking.", 8499.00, "Active"),
        ("Generic Budget USB Hub", 5, "Basic 4-port USB 2.0 hub for connecting keyboards, mice, and flash drives.", 349.00, "Active"),
        ("Minimalist Canvas Backpack", 4, "Water-resistant 15.6-inch laptop backpack suitable for college and daily commute.", 1499.00, "Active"),
    ]
    conn.executemany(
        """
        INSERT INTO products (Product_Name, Category_ID, Description, Price, Product_Status)
        VALUES (?, ?, ?, ?, ?)
        """,
        products,
    )

    # Seed ratings & paired reviews (one-user-one-rating policy respected)
    feedback_seed = [
        # (user_id, product_id, rating_value, review_text, days_ago, review_status)
        (2, 1, 5, "Outstanding noise cancellation and crystal clear call quality for daily study and travel.", 7, "Active"),
        (3, 1, 5, "Very comfortable ear cushions even after 4 hours of lectures.", 5, "Active"),
        (4, 1, 4, "Sound quality is top notch, though the carrying case is slightly bulky.", 3, "Active"),
        (2, 2, 5, "Best productivity mouse I have used. Multi-device switching works seamlessly.", 6, "Active"),
        (5, 2, 4, "Great ergonomics and battery backup lasts weeks.", 4, "Active"),
        (3, 3, 5, "Every CS student should read this before building production software.", 8, "Active"),
        (4, 3, 5, "Clear examples on refactoring and keeping functions small.", 2, "Active"),
        (2, 4, 4, "Very helpful reference for SRS, SPMP, and software testing models.", 9, "Active"),
        (3, 5, 4, "Heats quickly and is easy to clean after cooking.", 4, "Active"),
        (5, 5, 3, "Good performance, a bit noisy at maximum fan speed.", 2, "Active"),
        (4, 6, 2, "Transfer speeds are slow and cable feels fragile.", 5, "Active"),
        (5, 6, 1, "Stopped working within two weeks. Looks like total garbage quality.", 1, "Flagged"),
        (2, 7, 4, "Spacious compartments and sturdy zippers for carrying a laptop.", 3, "Active"),
    ]

    for uid, pid, rval, rtext, d_ago, rstatus in feedback_seed:
        dt = ts(d_ago)
        cur = conn.execute(
            """
            INSERT INTO ratings (User_ID, Product_ID, Rating_Value, Rating_Date)
            VALUES (?, ?, ?, ?)
            """,
            (uid, pid, rval, dt),
        )
        rating_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO reviews (User_ID, Product_ID, Rating_ID, Review_Text, Review_Date, Review_Status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uid, pid, rating_id, rtext, dt, rstatus),
        )

    # Seed one user-submitted report so Admin Moderation queue is populated for demo
    flagged_review = conn.execute(
        "SELECT Review_ID FROM reviews WHERE Review_Status = 'Flagged' LIMIT 1"
    ).fetchone()
    if flagged_review:
        conn.execute(
            """
            INSERT INTO reports (Review_ID, User_ID, Reason, Report_Date, Report_Status)
            VALUES (?, ?, ?, ?, 'Pending')
            """,
            (flagged_review["Review_ID"], 2, "Contains abusive/harsh wording instead of constructive feedback.", ts(1)),
        )


def calculate_product_stats(db, product_id):
    """
    Calculate average rating, valid rating count, and 5-to-1 star distribution.
    Excludes ratings paired with 'Removed' reviews so moderated/invalid entries do not skew averages.
    """
    rows = db.execute(
        """
        SELECT r.Rating_Value, COUNT(*) AS cnt
        FROM ratings r
        LEFT JOIN reviews rv ON rv.Rating_ID = r.Rating_ID
        WHERE r.Product_ID = ?
          AND (rv.Review_Status IS NULL OR rv.Review_Status != 'Removed')
        GROUP BY r.Rating_Value
        """,
        (product_id,),
    ).fetchall()

    distribution = {5: 0, 4: 0, 3: 0, 2: 0, 1: 0}
    total_ratings = 0
    weighted_sum = 0
    for row in rows:
        val = int(row["Rating_Value"])
        cnt = int(row["cnt"])
        if 1 <= val <= 5:
            distribution[val] = cnt
            total_ratings += cnt
            weighted_sum += val * cnt

    avg_rating = round(weighted_sum / total_ratings, 2) if total_ratings > 0 else 0.0
    return {
        "average_rating": avg_rating,
        "total_ratings": total_ratings,
        "distribution": distribution,
    }


def add_notification(db, user_id, message):
    """Store an in-app notification for a user (SRS 3.2.10)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """
        INSERT INTO notifications (User_ID, Message, Is_Read, Created_At)
        VALUES (?, ?, 0, ?)
        """,
        (user_id, message, now),
    )
