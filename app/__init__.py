import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from flask_migrate import upgrade as alembic_upgrade
from flask_wtf.csrf import CSRFError
from sqlalchemy import inspect, text
from werkzeug.middleware.proxy_fix import ProxyFix

from app.extensions import csrf, limiter, login_manager, migrate
from app.i18n import LANGUAGE_OPTIONS, normalize_language, translate_ui
from app.migrations import migrate_sqlite_schema_if_needed
from app.models import Organization, OrganizationMember, Product, ProductBatch, StoreSetting, User, db
from app.routes import ALL_BLUEPRINTS
from app.tenancy import get_current_membership, has_permission
from config import DEV_DEFAULT_SECRET_KEY, config_by_name


def create_app(config_name: str | None = None, config_overrides: dict | None = None) -> Flask:
    """Application factory for SmartStock."""
    app = Flask(__name__, instance_relative_config=True)

    env_name = config_name or os.environ.get("FLASK_ENV", "development")
    config_cls = config_by_name.get(env_name, config_by_name["development"])
    app.config.from_object(config_cls)
    if config_overrides:
        app.config.update(config_overrides)

    if env_name == "production" and not app.config.get("TESTING"):
        secret = app.config.get("SECRET_KEY") or ""
        if secret == DEV_DEFAULT_SECRET_KEY or len(secret) < 16:
            raise RuntimeError(
                "SECRET_KEY must be configured with a strong secret (>= 16 characters) in production."
            )

    # Support Render / reverse-proxy TLS headers
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please sign in to access SmartStock."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def load_user(user_id_token: str):
        if not user_id_token:
            return None
        try:
            if ":" in user_id_token:
                raw_id, token_version = user_id_token.split(":", 1)
                user = db.session.get(User, int(raw_id))
                if user is None or (user.auth_token_version or "") != token_version:
                    return None
                return user
            return db.session.get(User, int(user_id_token))
        except (TypeError, ValueError):
            return None

    for bp in ALL_BLUEPRINTS:
        app.register_blueprint(bp)

    @app.after_request
    def apply_security_and_cache_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "frame-ancestors 'self'"
            ),
        )
        if request.is_secure or (not app.debug and not app.testing):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )

        # Never allow browsers or service workers to cache private pages, invoices, or exports
        if not request.path.startswith("/static/") and request.path not in {
            "/manifest.webmanifest",
            "/sw.js",
            "/offline",
            "/health",
            "/health/ready",
        }:
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.context_processor
    def inject_globals():
        store = None
        alert_count = 0
        expiring_count = 0
        membership = None
        org = None
        try:
            if current_user.is_authenticated:
                membership = get_current_membership()
                org = membership.organization if membership else None
                if org:
                    store = StoreSetting.query.filter_by(organization_id=org.id).first()
                    if not store:
                        store = StoreSetting.query.filter_by(user_id=current_user.id).first()
                    enable_low = store.enable_low_stock_alerts if store else True
                    enable_out = store.enable_out_of_stock_alerts if store else True
                    if enable_low and enable_out:
                        alert_count = Product.query.filter(
                            Product.organization_id == org.id,
                            Product.quantity <= Product.min_stock_level,
                        ).count()
                    elif enable_low:
                        alert_count = Product.query.filter(
                            Product.organization_id == org.id,
                            Product.quantity > 0,
                            Product.quantity <= Product.min_stock_level,
                        ).count()
                    elif enable_out:
                        alert_count = Product.query.filter(
                            Product.organization_id == org.id,
                            Product.quantity <= 0,
                        ).count()
                    from datetime import timedelta

                    soon_date = datetime.now(timezone.utc).date() + timedelta(days=30)
                    expiring_count = ProductBatch.query.filter(
                        ProductBatch.organization_id == org.id,
                        ProductBatch.quantity > 0,
                        ProductBatch.expiry_date.isnot(None),
                        ProductBatch.expiry_date <= soon_date,
                    ).count()
        except Exception:
            pass
        currency = store.currency_symbol if store else app.config.get("CURRENCY_SYMBOL", "$")

        def paginate_url(endpoint: str, page: int) -> str:
            args = request.args.to_dict(flat=False)
            args["page"] = [str(page)]
            view_args = request.view_args or {}
            return url_for(endpoint, **{**view_args, **args})

        def can(permission: str) -> bool:
            if not membership:
                return False
            return has_permission(permission, role=membership.role)

        active_lang = "en"
        try:
            if current_user.is_authenticated:
                active_lang = normalize_language(getattr(current_user, "assistant_language", "en"))
        except Exception:
            active_lang = "en"

        def t(key: str, default: str | None = None) -> str:
            return translate_ui(key, active_lang, default)

        return {
            "store_settings": store,
            "current_org": org,
            "org_role": membership.role if membership else "",
            "can": can,
            "currency": currency,
            "low_stock_badge_count": alert_count,
            "expiring_batch_count": expiring_count,
            "current_year": datetime.now(timezone.utc).year,
            "paginate_url": paginate_url,
            "active_language": active_lang,
            "language_options": LANGUAGE_OPTIONS,
            "t": t,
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

    @app.errorhandler(429)
    def rate_limit_error(_error):
        if request.is_json:
            return jsonify({"success": False, "error": "Too many requests. Please wait a moment and try again."}), 429
        return (
            render_template(
                "errors/error.html",
                code=429,
                title="Too Many Requests",
                message="Too many attempts in a short period. Please wait a minute and try again.",
            ),
            429,
        )

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        if request.is_json:
            return {"success": False, "error": f"Security token invalid or expired: {error.description}"}, 400
        flash("Your security token expired. Please submit the form again.", "warning")
        return redirect(request.referrer or url_for("dashboard.index"))

    is_flask_db_cmd = (
        len(sys.argv) > 1
        and Path(sys.argv[0]).stem.lower().startswith("flask")
        and "db" in sys.argv[1:]
    )

    if app.config.get("TESTING") or (
        env_name != "production" and os.environ.get("SMARTSTOCK_SKIP_CREATE_ALL") != "1"
    ):
        with app.app_context():
            migrate_sqlite_schema_if_needed(app)
            db.create_all()
    elif (
        env_name == "production"
        and os.environ.get("SMARTSTOCK_SKIP_CREATE_ALL") != "1"
        and not is_flask_db_cmd
    ):
        with app.app_context():
            _ensure_production_schema_ready()

    return app


def _schema_needs_phase1_upgrade() -> bool:
    """Return True if any required Alembic-managed table or column is missing."""
    inspector = inspect(db.engine)
    required_tables = (
        "users",
        "audit_logs",
        "organizations",
        "organization_members",
        "suppliers",
        "expenses",
        "product_batches",
        "forecast_snapshots",
        "reorder_recommendations",
        "assistant_conversations",
        "assistant_messages",
    )
    if any(not inspector.has_table(tbl) for tbl in required_tables):
        return True
    user_cols = {col["name"] for col in inspector.get_columns("users")}
    product_cols = {col["name"] for col in inspector.get_columns("products")}
    return (
        "auth_token_version" not in user_cols
        or "assistant_language" not in user_cols
        or "barcode" not in product_cols
    )


def _ensure_production_schema_ready() -> None:
    """
    Safely apply pending Alembic migrations once on production startup when needed.
    Uses a PostgreSQL advisory lock so concurrent Gunicorn workers do not race on DDL.
    """
    if not _schema_needs_phase1_upgrade():
        return

    migrations_dir = str(Path(__file__).resolve().parent.parent / "migrations")
    if db.engine.dialect.name == "postgresql":
        with db.engine.connect() as lock_conn:
            lock_conn.execute(text("SELECT pg_advisory_lock(84729104)"))
            try:
                if _schema_needs_phase1_upgrade():
                    alembic_upgrade(directory=migrations_dir)
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(84729104)"))
    else:
        alembic_upgrade(directory=migrations_dir)
