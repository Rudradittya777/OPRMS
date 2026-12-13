import os
import sqlite3
from datetime import datetime, timedelta
from flask import g, current_app
from werkzeug.security import generate_password_hash


def get_db():
    """Return a per-request SQLite connection with Row factory and foreign keys enabled."""
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE_PATH"])
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        g.db = conn
    return g.db


def close_db(e=None):
    """Close the SQLite connection at the end of a request."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


def sync_single_admin(conn, only_admin_email):
    """Ensure only the configured admin email holds the 'admin' role in SQLite."""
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


def init_db(db_path=None, only_admin_email=None):
    """Create database tables per SRS Section 3.2.11 and seed realistic demo data if empty."""
    path = db_path or current_app.config["DATABASE_PATH"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            User_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Name TEXT NOT NULL,
            Username TEXT NOT NULL UNIQUE,
            Email TEXT NOT NULL UNIQUE,
            Mobile_Number TEXT,
            Password TEXT NOT NULL,
            Account_Status TEXT NOT NULL DEFAULT 'Active' CHECK (Account_Status IN ('Active', 'Inactive')),
            Role TEXT NOT NULL DEFAULT 'user' CHECK (Role IN ('user', 'admin')),
            Created_At TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS categories (
            Category_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Category_Name TEXT NOT NULL UNIQUE
        );

        CREATE TABLE IF NOT EXISTS products (
            Product_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Product_Name TEXT NOT NULL,
            Category_ID INTEGER NOT NULL,
            Description TEXT NOT NULL,
            Price REAL NOT NULL CHECK (Price >= 0),
            Product_Status TEXT NOT NULL DEFAULT 'Active' CHECK (Product_Status IN ('Active', 'Removed')),
            FOREIGN KEY (Category_ID) REFERENCES categories(Category_ID)
        );

        CREATE TABLE IF NOT EXISTS ratings (
            Rating_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            User_ID INTEGER NOT NULL,
            Product_ID INTEGER NOT NULL,
            Rating_Value INTEGER NOT NULL CHECK (Rating_Value BETWEEN 1 AND 5),
            Rating_Date TEXT NOT NULL,
            UNIQUE (User_ID, Product_ID),
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE,
            FOREIGN KEY (Product_ID) REFERENCES products(Product_ID) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS reviews (
            Review_ID INTEGER PRIMARY KEY AUTOINCREMENT,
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
        );

        CREATE TABLE IF NOT EXISTS reports (
            Report_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Review_ID INTEGER NOT NULL,
            User_ID INTEGER NOT NULL,
            Reason TEXT NOT NULL,
            Report_Date TEXT NOT NULL,
            Report_Status TEXT NOT NULL DEFAULT 'Pending' CHECK (Report_Status IN ('Pending', 'Removed', 'Dismissed')),
            FOREIGN KEY (Review_ID) REFERENCES reviews(Review_ID) ON DELETE CASCADE,
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS notifications (
            Notification_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            User_ID INTEGER NOT NULL,
            Message TEXT NOT NULL,
            Is_Read INTEGER NOT NULL DEFAULT 0,
            Created_At TEXT NOT NULL,
            FOREIGN KEY (User_ID) REFERENCES users(User_ID) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS email_otps (
            OTP_ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Email TEXT NOT NULL,
            Purpose TEXT NOT NULL CHECK (Purpose IN ('register', 'recover_password')),
            OTP_Hash TEXT NOT NULL,
            Payload_JSON TEXT,
            Attempts INTEGER NOT NULL DEFAULT 0,
            Is_Used INTEGER NOT NULL DEFAULT 0,
            Created_At TEXT NOT NULL,
            Expires_At TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_email_otps_lookup
            ON email_otps (Email, Purpose, Is_Used);
        """
    )

    # Migrate existing databases safely before creating unique mobile index
    user_cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }
    if "Mobile_Number" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN Mobile_Number TEXT;")

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_mobile_unique
            ON users (Mobile_Number)
            WHERE Mobile_Number IS NOT NULL AND Mobile_Number != '';
        """
    )

    # Seed initial demo data only if users table is empty
    existing_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if existing_users == 0:
        _seed_demo_data(conn)

    if only_admin_email:
        sync_single_admin(conn, only_admin_email)

    conn.commit()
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
