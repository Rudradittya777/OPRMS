import os
from flask import Flask, render_template
from config import Config
from database import close_db, init_db, get_db
from routes import get_current_user, is_admin_user
from routes.auth import auth_bp
from routes.products import products_bp
from routes.ratings import ratings_bp
from routes.admin import admin_bp


def create_app(test_config=None):
    """Create and configure the OPRMS Flask application."""
    app = Flask(__name__)
    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    init_db(
        app.config["DATABASE_PATH"],
        only_admin_email=app.config.get("ONLY_ADMIN_EMAIL"),
        database_url=app.config.get("DATABASE_URL"),
        admin_bootstrap={
            "email": app.config.get("ONLY_ADMIN_EMAIL"),
            "name": app.config.get("ONLY_ADMIN_NAME"),
            "username": app.config.get("ONLY_ADMIN_USERNAME"),
            "mobile_number": app.config.get("ONLY_ADMIN_MOBILE"),
            "password": app.config.get("ONLY_ADMIN_PASSWORD"),
        },
    )
    app.teardown_appcontext(close_db)

    app.register_blueprint(auth_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(ratings_bp)
    app.register_blueprint(admin_bp)

    @app.context_processor
    def inject_globals():
        user = get_current_user()
        unread_count = 0
        if user is not None:
            db = get_db()
            unread_count = db.execute(
                "SELECT COUNT(*) FROM notifications WHERE User_ID = ? AND Is_Read = 0",
                (user["User_ID"],),
            ).fetchone()[0]
        return {
            "current_user": user,
            "is_admin": is_admin_user(user),
            "unread_notifications": unread_count,
        }

    @app.errorhandler(404)
    def not_found(error):
        return render_template("error.html", code=404, message="Page Not Found"), 404

    @app.errorhandler(500)
    def internal_error(error):
        return (
            render_template(
                "error.html",
                code=500,
                message="An unexpected system error occurred. Please try again later.",
            ),
            500,
        )

    return app


app = create_app()
application = app

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(debug=True, host="127.0.0.1", port=port)
