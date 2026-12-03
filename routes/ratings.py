from datetime import datetime
import sqlite3
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from database import get_db, add_notification
from routes import get_current_user, login_required

ratings_bp = Blueprint("ratings", __name__)


def _contains_prohibited_content(text):
    lowered = text.lower()
    for word in current_app.config["PROHIBITED_WORDS"]:
        if word in lowered:
            return True
    return False


@ratings_bp.route("/product/<int:product_id>/feedback", methods=["POST"])
@login_required
def submit_feedback(product_id):
    """
    Submit or update a user's star rating and/or written review for a product.
    Enforces 1-5 rating validation, non-empty review check, one-user-one-rating
    policy, automated prohibited-word flagging, and notifications (SRS 3.2.4, 3.2.5, 3.2.6.1, 3.2.10, 3.2.12).
    """
    db = get_db()
    user = get_current_user()

    product = db.execute(
        "SELECT * FROM products WHERE Product_ID = ? AND Product_Status = 'Active'",
        (product_id,),
    ).fetchone()
    if product is None:
        flash("Requested product does not exist.", "danger")
        return redirect(url_for("products.index"))

    raw_rating = request.form.get("rating", "").strip()
    review_text = request.form.get("review_text", "").strip()

    # Validate rating if provided or required
    try:
        rating_val = int(raw_rating)
    except ValueError:
        flash("Please select a valid star rating between 1 and 5.", "danger")
        return redirect(url_for("products.product_detail", product_id=product_id))

    if rating_val < 1 or rating_val > 5:
        flash("Rating must be between 1 and 5 stars.", "danger")
        return redirect(url_for("products.product_detail", product_id=product_id))

    if not review_text:
        flash("Written review cannot be empty. Please share your feedback.", "danger")
        return redirect(url_for("products.product_detail", product_id=product_id))

    if len(review_text) < 5:
        flash("Review text must be at least 5 characters long.", "danger")
        return redirect(url_for("products.product_detail", product_id=product_id))

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    review_status = "Flagged" if _contains_prohibited_content(review_text) else "Active"

    try:
        existing_rating = db.execute(
            "SELECT Rating_ID FROM ratings WHERE User_ID = ? AND Product_ID = ?",
            (user["User_ID"], product_id),
        ).fetchone()

        if existing_rating:
            rating_id = existing_rating["Rating_ID"]
            db.execute(
                "UPDATE ratings SET Rating_Value = ?, Rating_Date = ? WHERE Rating_ID = ?",
                (rating_val, now, rating_id),
            )
            rating_action = "updated"
        else:
            cur = db.execute(
                """
                INSERT INTO ratings (User_ID, Product_ID, Rating_Value, Rating_Date)
                VALUES (?, ?, ?, ?)
                """,
                (user["User_ID"], product_id, rating_val, now),
            )
            rating_id = cur.lastrowid
            rating_action = "submitted"

        existing_review = db.execute(
            "SELECT Review_ID FROM reviews WHERE User_ID = ? AND Product_ID = ?",
            (user["User_ID"], product_id),
        ).fetchone()

        if existing_review:
            db.execute(
                """
                UPDATE reviews
                SET Rating_ID = ?, Review_Text = ?, Review_Date = ?, Review_Status = ?
                WHERE Review_ID = ?
                """,
                (rating_id, review_text, now, review_status, existing_review["Review_ID"]),
            )
            review_action = "updated"
        else:
            db.execute(
                """
                INSERT INTO reviews (User_ID, Product_ID, Rating_ID, Review_Text, Review_Date, Review_Status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user["User_ID"], product_id, rating_id, review_text, now, review_status),
            )
            review_action = "submitted"

        add_notification(
            db,
            user["User_ID"],
            f"Your {rating_val}-star rating and review for '{product['Product_Name']}' were {review_action}.",
        )
        db.commit()

        if review_status == "Flagged":
            flash(
                f"Your rating was {rating_action}, and your review was flagged for administrator moderation.",
                "warning",
            )
        else:
            flash(
                f"Thank you! Your rating and review have been {rating_action} and the average rating was recalculated.",
                "success",
            )
    except sqlite3.Error:
        db.rollback()
        flash("A database error occurred while saving your feedback.", "danger")

    return redirect(url_for("products.product_detail", product_id=product_id))


@ratings_bp.route("/product/<int:product_id>/delete-rating", methods=["POST"])
@login_required
def delete_rating(product_id):
    """Delete the logged-in user's rating (and linked review) for a product (SRS 3.2.4.4, 3.2.5.5)."""
    db = get_db()
    user = get_current_user()
    delete_type = request.form.get("target", "both")

    try:
        if delete_type == "review_only":
            db.execute(
                "DELETE FROM reviews WHERE User_ID = ? AND Product_ID = ?",
                (user["User_ID"], product_id),
            )
            flash("Your written review has been deleted.", "info")
        else:
            db.execute(
                "DELETE FROM reviews WHERE User_ID = ? AND Product_ID = ?",
                (user["User_ID"], product_id),
            )
            db.execute(
                "DELETE FROM ratings WHERE User_ID = ? AND Product_ID = ?",
                (user["User_ID"], product_id),
            )
            flash("Your rating and review have been deleted and the average rating updated.", "info")
        db.commit()
    except sqlite3.Error:
        db.rollback()
        flash("Unable to delete your feedback due to a system error.", "danger")

    return redirect(url_for("products.product_detail", product_id=product_id))


@ratings_bp.route("/review/<int:review_id>/report", methods=["POST"])
@login_required
def report_review(review_id):
    """Allow a user to report an inappropriate or misleading review (SRS 3.2.6.2)."""
    db = get_db()
    user = get_current_user()
    reason = request.form.get("reason", "").strip()

    review = db.execute(
        "SELECT * FROM reviews WHERE Review_ID = ? AND Review_Status != 'Removed'",
        (review_id,),
    ).fetchone()

    if review is None:
        flash("The review you tried to report was not found.", "danger")
        return redirect(url_for("products.index"))

    if review["User_ID"] == user["User_ID"]:
        flash("You cannot report your own review.", "warning")
        return redirect(url_for("products.product_detail", product_id=review["Product_ID"]))

    if not reason:
        flash("Please provide a reason for reporting this review.", "danger")
        return redirect(url_for("products.product_detail", product_id=review["Product_ID"]))

    already_reported = db.execute(
        """
        SELECT Report_ID FROM reports
        WHERE Review_ID = ? AND User_ID = ? AND Report_Status = 'Pending'
        """,
        (review_id, user["User_ID"]),
    ).fetchone()

    if already_reported:
        flash("You have already reported this review. It is pending moderator review.", "info")
        return redirect(url_for("products.product_detail", product_id=review["Product_ID"]))

    try:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.execute(
            """
            INSERT INTO reports (Review_ID, User_ID, Reason, Report_Date, Report_Status)
            VALUES (?, ?, ?, ?, 'Pending')
            """,
            (review_id, user["User_ID"], reason, now),
        )
        db.commit()
        flash("Review reported to administrators for moderation.", "success")
    except sqlite3.Error:
        db.rollback()
        flash("Could not submit your report right now.", "danger")

    return redirect(url_for("products.product_detail", product_id=review["Product_ID"]))


@ratings_bp.route("/history")
@login_required
def history():
    """
    Display logged-in user's rating & review history with search/filter
    by product, rating, or date (SRS 3.2.7).
    """
    db = get_db()
    user = get_current_user()

    product_query = request.args.get("product", "").strip()
    rating_filter = request.args.get("rating", "").strip()
    date_filter = request.args.get("date", "").strip()

    sql = """
        SELECT
            rt.Rating_ID,
            rt.User_ID,
            rt.Product_ID,
            rt.Rating_Value,
            rt.Rating_Date,
            rv.Review_ID,
            rv.Review_Text,
            rv.Review_Date,
            COALESCE(rv.Review_Status, 'Rating Only') AS Review_Status,
            p.Product_Name
        FROM ratings rt
        JOIN products p ON p.Product_ID = rt.Product_ID
        LEFT JOIN reviews rv ON rv.Rating_ID = rt.Rating_ID
        WHERE rt.User_ID = ?
    """
    params = [user["User_ID"]]

    if product_query:
        sql += " AND lower(p.Product_Name) LIKE ?"
        params.append(f"%{product_query.lower()}%")

    if rating_filter.isdigit() and 1 <= int(rating_filter) <= 5:
        sql += " AND rt.Rating_Value = ?"
        params.append(int(rating_filter))

    if date_filter:
        sql += " AND substr(rt.Rating_Date, 1, 10) = ?"
        params.append(date_filter)

    sql += " ORDER BY rt.Rating_Date DESC, rt.Rating_ID DESC"
    records = db.execute(sql, params).fetchall()

    return render_template(
        "history.html",
        records=records,
        product_query=product_query,
        rating_filter=rating_filter,
        date_filter=date_filter,
    )
