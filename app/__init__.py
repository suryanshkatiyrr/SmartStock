import os
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, flash, redirect, render_template, request, url_for
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

from app.migrations import migrate_sqlite_schema_if_needed
from app.models import Product, StoreSetting, User, db
from app.routes import ALL_BLUEPRINTS
from config import config_by_name

login_manager = LoginManager()
csrf = CSRFProtect()


def create_app(config_name: str | None = None, config_overrides: dict | None = None) -> Flask:
    """Application factory for SmartStock."""
    app = Flask(__name__, instance_relative_config=True)

    env_name = config_name or os.environ.get("FLASK_ENV", "development")
    config_cls = config_by_name.get(env_name, config_by_name["development"])
    app.config.from_object(config_cls)
    if config_overrides:
        app.config.update(config_overrides)

    # Support Render / reverse-proxy TLS headers
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to access SmartStock."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def load_user(user_id: str):
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    for bp in ALL_BLUEPRINTS:
        app.register_blueprint(bp)

    @app.after_request
    def apply_security_and_cache_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")

        # Never allow browsers or service workers to cache private pages, invoices, or exports
        if not request.path.startswith("/static/") and request.path not in {
            "/manifest.webmanifest",
            "/sw.js",
            "/offline",
            "/health",
        }:
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.context_processor
    def inject_globals():
        store = None
        alert_count = 0
        try:
            if current_user.is_authenticated:
                store = StoreSetting.query.filter_by(user_id=current_user.id).first()
                enable_low = store.enable_low_stock_alerts if store else True
                enable_out = store.enable_out_of_stock_alerts if store else True
                if enable_low and enable_out:
                    alert_count = Product.query.filter(
                        Product.user_id == current_user.id,
                        Product.quantity <= Product.min_stock_level,
                    ).count()
                elif enable_low:
                    alert_count = Product.query.filter(
                        Product.user_id == current_user.id,
                        Product.quantity > 0,
                        Product.quantity <= Product.min_stock_level,
                    ).count()
                elif enable_out:
                    alert_count = Product.query.filter(
                        Product.user_id == current_user.id,
                        Product.quantity <= 0,
                    ).count()
        except Exception:
            pass
        currency = store.currency_symbol if store else app.config.get("CURRENCY_SYMBOL", "$")
        return {
            "store_settings": store,
            "currency": currency,
            "low_stock_badge_count": alert_count,
            "current_year": datetime.now(timezone.utc).year,
        }

    @app.errorhandler(404)
    def not_found_error(_error):
        return (
            render_template(
                "errors/error.html",
                code=404,
                title="Page Not Found",
                message="The page you requested could not be found.",
            ),
            404,
        )

    @app.errorhandler(403)
    def forbidden_error(_error):
        return (
            render_template(
                "errors/error.html",
                code=403,
                title="Access Denied",
                message="You do not have permission to access this resource.",
            ),
            403,
        )

    @app.errorhandler(500)
    def internal_error(_error):
        db.session.rollback()
        return (
            render_template(
                "errors/error.html",
                code=500,
                title="Server Error",
                message="An unexpected error occurred. No partial data was saved.",
            ),
            500,
        )

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        if request.is_json:
            return {"success": False, "error": f"Security token invalid or expired: {error.description}"}, 400
        flash("Your security token expired. Please submit the form again.", "warning")
        return redirect(request.referrer or url_for("dashboard.index"))

    with app.app_context():
        migrate_sqlite_schema_if_needed(app)
        db.create_all()

    return app
