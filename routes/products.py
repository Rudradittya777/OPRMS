from flask import Blueprint, render_template, request, flash
from database import get_db, calculate_product_stats
from routes import get_current_user

products_bp = Blueprint("products", __name__)


@products_bp.route("/")
def index():
    """
    Display product catalog with search, category filter, rating-range filter,
    and highlighted top-rated products (SRS 3.2.3, 3.2.8.3).
    """
    db = get_db()
    search_query = request.args.get("q", "").strip()
    category_id = request.args.get("category", "").strip()
    min_rating = request.args.get("min_rating", "").strip()

    categories = db.execute(
        "SELECT * FROM categories ORDER BY Category_Name ASC"
    ).fetchall()

    sql = """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        WHERE p.Product_Status = 'Active'
    """
    params = []

    if search_query:
        sql += " AND (lower(p.Product_Name) LIKE ? OR lower(p.Description) LIKE ?)"
        like_term = f"%{search_query.lower()}%"
        params.extend([like_term, like_term])

    if category_id.isdigit():
        sql += " AND p.Category_ID = ?"
        params.append(int(category_id))

    sql += " ORDER BY p.Product_ID ASC"
    rows = db.execute(sql, params).fetchall()

    products = []
    min_rating_val = None
    if min_rating:
        try:
            min_rating_val = float(min_rating)
        except ValueError:
            min_rating_val = None

    for row in rows:
        stats = calculate_product_stats(db, row["Product_ID"])
        if min_rating_val is not None:
            if min_rating_val == 5.0 and stats["average_rating"] < 5.0:
                continue
            elif stats["average_rating"] < min_rating_val:
                continue
        item = dict(row)
        item["average_rating"] = stats["average_rating"]
        item["total_ratings"] = stats["total_ratings"]
        products.append(item)

    # Identify highly rated products (avg >= 4.0 and at least 1 rating) per SRS 3.2.8.3
    all_active = db.execute(
        """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        WHERE p.Product_Status = 'Active'
        """
    ).fetchall()
    highly_rated = []
    for row in all_active:
        stats = calculate_product_stats(db, row["Product_ID"])
        if stats["total_ratings"] > 0 and stats["average_rating"] >= 4.0:
            item = dict(row)
            item["average_rating"] = stats["average_rating"]
            item["total_ratings"] = stats["total_ratings"]
            highly_rated.append(item)
    highly_rated.sort(key=lambda x: (x["average_rating"], x["total_ratings"]), reverse=True)

    return render_template(
        "index.html",
        products=products,
        highly_rated=highly_rated[:4],
        categories=categories,
        search_query=search_query,
        selected_category=category_id,
        selected_min_rating=min_rating,
    )


@products_bp.route("/product/<int:product_id>")
def product_detail(product_id):
    """
    Display full product details, average rating, 5-to-1 star distribution,
    and sorted reviews (SRS 3.2.3.2, 3.2.4.6, 3.2.5.3, 3.2.5.6, 3.2.12.3).
    """
    db = get_db()
    product = db.execute(
        """
        SELECT p.*, c.Category_Name
        FROM products p
        JOIN categories c ON c.Category_ID = p.Category_ID
        WHERE p.Product_ID = ? AND p.Product_Status = 'Active'
        """,
        (product_id,),
    ).fetchone()

    if product is None:
        flash("Requested product was not found or is no longer available.", "warning")
        return render_template("error.html", code=404, message="Product Not Found"), 404

    sort_by = request.args.get("sort", "recent")
    order_clause = "rv.Review_Date DESC, rv.Review_ID DESC"
    if sort_by == "highest":
        order_clause = "COALESCE(rt.Rating_Value, 0) DESC, rv.Review_Date DESC"
    elif sort_by == "lowest":
        order_clause = "COALESCE(rt.Rating_Value, 0) ASC, rv.Review_Date DESC"

    reviews = db.execute(
        f"""
        SELECT rv.*, u.Name AS Author_Name, u.Username AS Author_Username, rt.Rating_Value
        FROM reviews rv
        JOIN users u ON u.User_ID = rv.User_ID
        LEFT JOIN ratings rt ON rt.Rating_ID = rv.Rating_ID
        WHERE rv.Product_ID = ? AND rv.Review_Status != 'Removed'
        ORDER BY {order_clause}
        """,
        (product_id,),
    ).fetchall()

    stats = calculate_product_stats(db, product_id)

    user_rating = None
    user_review = None
    current_user = get_current_user()
    if current_user is not None:
        user_rating = db.execute(
            "SELECT * FROM ratings WHERE User_ID = ? AND Product_ID = ?",
            (current_user["User_ID"], product_id),
        ).fetchone()
        user_review = db.execute(
            "SELECT * FROM reviews WHERE User_ID = ? AND Product_ID = ? AND Review_Status != 'Removed'",
            (current_user["User_ID"], product_id),
        ).fetchone()

    return render_template(
        "product_detail.html",
        product=product,
        stats=stats,
        reviews=reviews,
        sort_by=sort_by,
        user_rating=user_rating,
        user_review=user_review,
    )
