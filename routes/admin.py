import csv
import io
from flask import Blueprint, render_template, request, redirect, url_for, flash, Response
from database import DB_ERRORS, DB_INTEGRITY_ERRORS, get_db, calculate_product_stats, add_notification
from routes import admin_required, get_current_user

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


@admin_bp.route("/")
@admin_required
def dashboard():
    """Admin analytics dashboard and summary reports (SRS 3.2.8, 3.2.9.6)."""
    db = get_db()

    total_users = db.execute("SELECT COUNT(*) FROM users WHERE Role = 'user'").fetchone()[0]
    total_products = db.execute("SELECT COUNT(*) FROM products WHERE Product_Status = 'Active'").fetchone()[0]
    total_ratings = db.execute(
        """
        SELECT COUNT(*) FROM ratings r
        LEFT JOIN reviews rv ON rv.Rating_ID = r.Rating_ID
        WHERE rv.Review_Status IS NULL OR rv.Review_Status != 'Removed'
        """
    ).fetchone()[0]
    total_reviews = db.execute(
        "SELECT COUNT(*) FROM reviews WHERE Review_Status != 'Removed'"
    ).fetchone()[0]
    pending_reports = db.execute(
        "SELECT COUNT(*) FROM reports WHERE Report_Status = 'Pending'"
    ).fetchone()[0]
    flagged_reviews = db.execute(
        "SELECT COUNT(*) FROM reviews WHERE Review_Status = 'Flagged'"
    ).fetchone()[0]

    products = db.execute(
        """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        WHERE p.Product_Status = 'Active'
        ORDER BY p.Product_ID ASC
        """
    ).fetchall()

    product_analytics = []
    highly_rated = []
    low_rated = []

    for prod in products:
        stats = calculate_product_stats(db, prod["Product_ID"])
        review_cnt = db.execute(
            "SELECT COUNT(*) FROM reviews WHERE Product_ID = ? AND Review_Status != 'Removed'",
            (prod["Product_ID"],),
        ).fetchone()[0]
        entry = {
            "Product_ID": prod["Product_ID"],
            "Product_Name": prod["Product_Name"],
            "Category_Name": prod["Category_Name"],
            "Price": prod["Price"],
            "average_rating": stats["average_rating"],
            "total_ratings": stats["total_ratings"],
            "total_reviews": review_cnt,
            "distribution": stats["distribution"],
        }
        product_analytics.append(entry)
        if stats["total_ratings"] > 0 and stats["average_rating"] >= 4.0:
            highly_rated.append(entry)
        elif stats["total_ratings"] > 0 and stats["average_rating"] < 3.0:
            low_rated.append(entry)

    return render_template(
        "admin/dashboard.html",
        summary={
            "total_users": total_users,
            "total_products": total_products,
            "total_ratings": total_ratings,
            "total_reviews": total_reviews,
            "pending_reports": pending_reports,
            "flagged_reviews": flagged_reviews,
        },
        product_analytics=product_analytics,
        highly_rated=highly_rated,
        low_rated=low_rated,
    )


@admin_bp.route("/report/csv")
@admin_required
def download_report_csv():
    """Export product rating and review summary report as CSV (SRS 3.2.9.6)."""
    db = get_db()
    products = db.execute(
        """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        WHERE p.Product_Status = 'Active'
        ORDER BY p.Product_ID ASC
        """
    ).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Product_ID",
            "Product_Name",
            "Category",
            "Price",
            "Average_Rating",
            "Total_Ratings",
            "Total_Reviews",
            "5_Star",
            "4_Star",
            "3_Star",
            "2_Star",
            "1_Star",
        ]
    )

    for prod in products:
        stats = calculate_product_stats(db, prod["Product_ID"])
        review_cnt = db.execute(
            "SELECT COUNT(*) FROM reviews WHERE Product_ID = ? AND Review_Status != 'Removed'",
            (prod["Product_ID"],),
        ).fetchone()[0]
        d = stats["distribution"]
        writer.writerow(
            [
                prod["Product_ID"],
                prod["Product_Name"],
                prod["Category_Name"],
                f"{prod['Price']:.2f}",
                stats["average_rating"],
                stats["total_ratings"],
                review_cnt,
                d[5],
                d[4],
                d[3],
                d[2],
                d[1],
            ]
        )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=oprms_summary_report.csv"},
    )


@admin_bp.route("/products", methods=["GET", "POST"])
@admin_required
def manage_products():
    """Add, update, remove products and manage categories (SRS 3.2.9.3)."""
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "add_category":
            cat_name = request.form.get("category_name", "").strip()
            if not cat_name:
                flash("Category name cannot be empty.", "danger")
            else:
                try:
                    db.execute("INSERT INTO categories (Category_Name) VALUES (?)", (cat_name,))
                    db.commit()
                    flash(f"Category '{cat_name}' added.", "success")
                except DB_INTEGRITY_ERRORS:
                    db.rollback()
                    flash("That category already exists.", "warning")
                except DB_ERRORS:
                    db.rollback()
                    flash("Failed to add category.", "danger")

        elif action == "add_product":
            name = request.form.get("product_name", "").strip()
            cat_id = request.form.get("category_id", "").strip()
            desc = request.form.get("description", "").strip()
            price_raw = request.form.get("price", "").strip()
            try:
                price = float(price_raw)
            except ValueError:
                price = -1

            if not name or not desc or not cat_id.isdigit() or price < 0:
                flash("Please fill all product fields with a valid non-negative price.", "danger")
            else:
                try:
                    db.execute(
                        """
                        INSERT INTO products (Product_Name, Category_ID, Description, Price, Product_Status)
                        VALUES (?, ?, ?, ?, 'Active')
                        """,
                        (name, int(cat_id), desc, price),
                    )
                    db.commit()
                    flash(f"Product '{name}' added successfully.", "success")
                except DB_ERRORS:
                    db.rollback()
                    flash("Could not add product due to a database error.", "danger")

        elif action == "update_product":
            prod_id = request.form.get("product_id", "").strip()
            name = request.form.get("product_name", "").strip()
            cat_id = request.form.get("category_id", "").strip()
            desc = request.form.get("description", "").strip()
            price_raw = request.form.get("price", "").strip()
            try:
                price = float(price_raw)
            except ValueError:
                price = -1

            if not prod_id.isdigit() or not name or not desc or not cat_id.isdigit() or price < 0:
                flash("Invalid product update details.", "danger")
            else:
                try:
                    db.execute(
                        """
                        UPDATE products
                        SET Product_Name = ?, Category_ID = ?, Description = ?, Price = ?
                        WHERE Product_ID = ?
                        """,
                        (name, int(cat_id), desc, price, int(prod_id)),
                    )
                    db.commit()
                    flash(f"Product '{name}' updated.", "success")
                except DB_ERRORS:
                    db.rollback()
                    flash("Could not update product.", "danger")

        elif action == "toggle_product":
            prod_id = request.form.get("product_id", "").strip()
            new_status = request.form.get("new_status", "Removed")
            if prod_id.isdigit() and new_status in ("Active", "Removed"):
                db.execute(
                    "UPDATE products SET Product_Status = ? WHERE Product_ID = ?",
                    (new_status, int(prod_id)),
                )
                db.commit()
                flash(f"Product status changed to {new_status}.", "info")

        return redirect(url_for("admin.manage_products"))

    categories = db.execute("SELECT * FROM categories ORDER BY Category_Name ASC").fetchall()
    products = db.execute(
        """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        ORDER BY p.Product_ID DESC
        """
    ).fetchall()
    return render_template("admin/products.html", products=products, categories=categories)


@admin_bp.route("/moderation", methods=["GET", "POST"])
@admin_required
def moderation():
    """
    Inspect reported and flagged reviews, view all ratings/reviews,
    remove inappropriate content, and notify authors (SRS 3.2.6.3, 3.2.6.4, 3.2.9.4, 3.2.9.5, 3.2.10.3).
    """
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "remove_review":
            review_id = request.form.get("review_id", "").strip()
            if review_id.isdigit():
                review = db.execute(
                    """
                    SELECT rv.*, p.Product_Name
                    FROM reviews rv
                    JOIN products p ON p.Product_ID = rv.Product_ID
                    WHERE rv.Review_ID = ?
                    """,
                    (int(review_id),),
                ).fetchone()
                if review:
                    try:
                        db.execute(
                            "UPDATE reviews SET Review_Status = 'Removed' WHERE Review_ID = ?",
                            (review["Review_ID"],),
                        )
                        db.execute(
                            "UPDATE reports SET Report_Status = 'Removed' WHERE Review_ID = ? AND Report_Status = 'Pending'",
                            (review["Review_ID"],),
                        )
                        add_notification(
                            db,
                            review["User_ID"],
                            f"Your review on '{review['Product_Name']}' was removed by an administrator for violating guidelines.",
                        )
                        db.commit()
                        flash("Review removed, pending reports resolved, and average rating updated.", "success")
                    except DB_ERRORS:
                        db.rollback()
                        flash("Failed to remove review.", "danger")

        elif action == "dismiss_report":
            report_id = request.form.get("report_id", "").strip()
            review_id = request.form.get("review_id", "").strip()
            if report_id.isdigit():
                db.execute(
                    "UPDATE reports SET Report_Status = 'Dismissed' WHERE Report_ID = ?",
                    (int(report_id),),
                )
            if review_id.isdigit():
                db.execute(
                    "UPDATE reviews SET Review_Status = 'Active' WHERE Review_ID = ? AND Review_Status = 'Flagged'",
                    (int(review_id),),
                )
            db.commit()
            flash("Report dismissed and review kept active.", "info")

        elif action == "approve_flagged":
            review_id = request.form.get("review_id", "").strip()
            if review_id.isdigit():
                db.execute(
                    "UPDATE reviews SET Review_Status = 'Active' WHERE Review_ID = ?",
                    (int(review_id),),
                )
                db.commit()
                flash("Flagged review approved and restored to Active.", "success")

        elif action == "delete_rating":
            rating_id = request.form.get("rating_id", "").strip()
            if rating_id.isdigit():
                try:
                    db.execute("DELETE FROM reviews WHERE Rating_ID = ?", (int(rating_id),))
                    db.execute("DELETE FROM ratings WHERE Rating_ID = ?", (int(rating_id),))
                    db.commit()
                    flash("Invalid rating removed and product average recalculated.", "info")
                except DB_ERRORS:
                    db.rollback()
                    flash("Could not delete rating.", "danger")

        return redirect(url_for("admin.moderation"))

    reports = db.execute(
        """
        SELECT rp.*, rv.Review_Text, rv.Review_Status, rv.Product_ID,
               p.Product_Name, author.Username AS Author_Username,
               reporter.Username AS Reporter_Username, rt.Rating_Value
        FROM reports rp
        JOIN reviews rv ON rv.Review_ID = rp.Review_ID
        JOIN products p ON p.Product_ID = rv.Product_ID
        JOIN users author ON author.User_ID = rv.User_ID
        JOIN users reporter ON reporter.User_ID = rp.User_ID
        LEFT JOIN ratings rt ON rt.Rating_ID = rv.Rating_ID
        ORDER BY CASE WHEN rp.Report_Status = 'Pending' THEN 0 ELSE 1 END, rp.Report_ID DESC
        """
    ).fetchall()

    flagged_reviews = db.execute(
        """
        SELECT rv.*, p.Product_Name, u.Username AS Author_Username, rt.Rating_Value
        FROM reviews rv
        JOIN products p ON p.Product_ID = rv.Product_ID
        JOIN users u ON u.User_ID = rv.User_ID
        LEFT JOIN ratings rt ON rt.Rating_ID = rv.Rating_ID
        WHERE rv.Review_Status = 'Flagged'
        ORDER BY rv.Review_ID DESC
        """
    ).fetchall()

    all_ratings = db.execute(
        """
        SELECT rt.*, u.Username, p.Product_Name, rv.Review_ID, rv.Review_Text, rv.Review_Status
        FROM ratings rt
        JOIN users u ON u.User_ID = rt.User_ID
        JOIN products p ON p.Product_ID = rt.Product_ID
        LEFT JOIN reviews rv ON rv.Rating_ID = rt.Rating_ID
        ORDER BY rt.Rating_ID DESC
        """
    ).fetchall()

    return render_template(
        "admin/moderation.html",
        reports=reports,
        flagged_reviews=flagged_reviews,
        all_ratings=all_ratings,
    )


@admin_bp.route("/users", methods=["GET", "POST"])
@admin_required
def manage_users():
    """View, search, and activate/deactivate user accounts (SRS 3.2.9.2)."""
    db = get_db()
    current_admin = get_current_user()

    if request.method == "POST":
        user_id = request.form.get("user_id", "").strip()
        new_status = request.form.get("new_status", "")
        if user_id.isdigit() and new_status in ("Active", "Inactive"):
            if int(user_id) == current_admin["User_ID"]:
                flash("You cannot deactivate your own administrator account.", "warning")
            else:
                db.execute(
                    "UPDATE users SET Account_Status = ? WHERE User_ID = ?",
                    (new_status, int(user_id)),
                )
                db.commit()
                flash(f"User status updated to {new_status}.", "success")
        return redirect(url_for("admin.manage_users"))

    query = request.args.get("q", "").strip()
    sql = "SELECT * FROM users"
    params = []
    if query:
        sql += (
            " WHERE lower(Name) LIKE ? OR lower(Username) LIKE ? "
            "OR lower(Email) LIKE ? OR COALESCE(Mobile_Number, '') LIKE ?"
        )
        like = f"%{query.lower()}%"
        params.extend([like, like, like, like])
    sql += " ORDER BY User_ID ASC"

    users = db.execute(sql, params).fetchall()
    return render_template("admin/users.html", users=users, query=query)
