from functools import wraps
from flask import session, redirect, url_for, flash, request
from database import get_db


def get_current_user():
    """Return the logged-in user's row if active, otherwise None."""
    user_id = session.get("user_id")
    if not user_id:
        return None
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE User_ID = ? AND Account_Status = 'Active'",
        (user_id,),
    ).fetchone()
    if user is None:
        session.clear()
    return user


def login_required(view):
    """Require an authenticated active user for protected routes (SRS 3.2.12.4)."""
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if get_current_user() is None:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped_view


def admin_required(view):
    """Require an authenticated administrator (SRS 3.2.9.1)."""
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        user = get_current_user()
        if user is None:
            flash("Please log in as an administrator.", "warning")
            return redirect(url_for("auth.login", next=request.full_path))
        if user["Role"] != "admin":
            flash("Access denied: Administrator privileges required.", "danger")
            return redirect(url_for("products.index"))
        return view(*args, **kwargs)
    return wrapped_view
