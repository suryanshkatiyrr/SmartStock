import json
import os
import tempfile

from PIL import Image

from app import create_app
from app.models import Category, Product, Sale, User, db
from config import ProductionConfig, build_engine_options, normalize_database_url


def test_database_url_normalization_and_engine_options():
    assert normalize_database_url("postgres://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("postgresql://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("sqlite:///smartstock.db") == "sqlite:///smartstock.db"

    pg_opts = build_engine_options("postgresql+psycopg://u:p@host:5432/db")
    assert "connect_args" not in pg_opts
    assert pg_opts["pool_pre_ping"] is True

    sq_opts = build_engine_options("sqlite:///smartstock.db")
    assert sq_opts["connect_args"] == {"check_same_thread": False}


def test_production_config_cookie_security():
    assert ProductionConfig.DEBUG is False
    assert ProductionConfig.SESSION_COOKIE_HTTPONLY is True
    assert ProductionConfig.REMEMBER_COOKIE_HTTPONLY is True
    assert ProductionConfig.SESSION_COOKIE_SAMESITE == "Lax"
    assert ProductionConfig.SESSION_COOKIE_SECURE is True
    assert ProductionConfig.REMEMBER_COOKIE_SECURE is True


def test_pwa_manifest_icons_service_worker_and_health(client, app):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}

    manifest_resp = client.get("/manifest.webmanifest")
    assert manifest_resp.status_code == 200
    data = json.loads(manifest_resp.data.decode("utf-8"))
    assert data["display"] == "standalone"
    sizes = {icon["sizes"] for icon in data["icons"]}
    assert "192x192" in sizes and "512x512" in sizes

    for size_num in (192, 512):
        icon_path = os.path.join(app.static_folder, "images", f"icon-{size_num}.png")
        assert os.path.exists(icon_path)
        with Image.open(icon_path) as im:
            assert im.size == (size_num, size_num)

    sw_resp = client.get("/sw.js")
    assert sw_resp.status_code == 200
    assert sw_resp.headers.get("Service-Worker-Allowed") == "/"
    assert b"/invoices" in sw_resp.data
    assert b"/dashboard" in sw_resp.data

    off_resp = client.get("/offline")
    assert off_resp.status_code == 200


def test_private_routes_enforce_no_store_and_security_headers(auth_client):
    resp = auth_client.get("/dashboard")
    assert resp.status_code == 200
    cache_ctrl = resp.headers.get("Cache-Control", "")
    assert "no-store" in cache_ctrl
    assert "private" in cache_ctrl
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "SAMEORIGIN"


def test_file_database_persistence_across_app_restarts():
    fd, tmp_db = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    db_uri = f"sqlite:///{tmp_db.replace(os.sep, '/')}"
    try:
        app1 = create_app("testing", config_overrides={"SQLALCHEMY_DATABASE_URI": db_uri})

        c1 = app1.test_client()
        c1.post(
            "/register",
            data={
                "full_name": "Persist Owner",
                "username": "persist_u",
                "email": "persist@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
        )
        c1.post("/categories/", data={"name": "Hardware", "color": "#2563eb"})
        with app1.app_context():
            u = User.query.filter_by(username="persist_u").first()
            cat = Category.query.filter_by(user_id=u.id).first()
            cat_id = cat.id
            u_id = u.id

        c1.post(
            "/products/create",
            data={
                "sku": "PER-1",
                "name": "Persistent Hammer",
                "category_id": cat_id,
                "purchase_price": "8.00",
                "selling_price": "16.00",
                "quantity": 10,
                "min_stock_level": 2,
                "is_active": "y",
            },
        )
        with app1.app_context():
            prod = Product.query.filter_by(user_id=u_id, sku="PER-1").first()
            prod_id = prod.id

        c1.post("/sales/new", json={"items": [{"product_id": prod_id, "quantity": 3}], "payment_method": "Cash"})
        with app1.app_context():
            db.session.remove()
            db.engine.dispose()

        # Re-open a fresh app instance pointing at the same SQLite file
        app2 = create_app("testing", config_overrides={"SQLALCHEMY_DATABASE_URI": db_uri})
        with app2.app_context():
            u2 = User.query.filter_by(username="persist_u").first()
            assert u2 is not None
            prod2 = Product.query.filter_by(user_id=u2.id, sku="PER-1").first()
            assert prod2 is not None and prod2.quantity == 7
            assert Sale.query.filter_by(user_id=u2.id).count() == 1
            db.session.remove()
            db.engine.dispose()
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)
