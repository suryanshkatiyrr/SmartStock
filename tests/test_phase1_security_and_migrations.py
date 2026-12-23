from flask_migrate import upgrade as alembic_upgrade
from sqlalchemy import inspect

from app import create_app
from app.models import AuditLog, Category, Customer, Product, User, db
from config import DEV_DEFAULT_SECRET_KEY


def test_production_rejects_default_or_short_secret_key(tmp_path):
    db_file = (tmp_path / "prod_check.db").as_posix()

    try:
        create_app(
            "production",
            {
                "SECRET_KEY": DEV_DEFAULT_SECRET_KEY,
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            },
        )
        assert False, "Expected RuntimeError for default SECRET_KEY in production"
    except RuntimeError as exc:
        assert "SECRET_KEY" in str(exc)

    try:
        create_app(
            "production",
            {
                "SECRET_KEY": "too-short",
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            },
        )
        assert False, "Expected RuntimeError for short SECRET_KEY in production"
    except RuntimeError as exc:
        assert "SECRET_KEY" in str(exc)

    prod_app = create_app(
        "production",
        {
            "SECRET_KEY": "a-very-strong-production-secret-key-2026",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
        },
    )
    assert prod_app.config["MAX_CONTENT_LENGTH"] == 4 * 1024 * 1024


def test_min_password_length_8_enforced_on_register_and_change(app):
    anon_client = app.test_client()
    reg_resp = anon_client.post(
        "/register",
        data={
            "full_name": "Short Pass",
            "business_name": "Short Shop",
            "username": "shortpass",
            "email": "short@example.com",
            "password": "short1",
            "confirm_password": "short1",
        },
        follow_redirects=True,
    )
    assert reg_resp.status_code == 200
    assert b"at least 8 characters" in reg_resp.data

    authed_client = app.test_client()
    authed_client.post("/login", data={"username": "testadmin", "password": "secret123"})
    pw_resp = authed_client.post(
        "/settings/account",
        data={
            "full_name": "Test Admin",
            "email": "testadmin@smartstock.io",
            "current_password": "secret123",
            "new_password": "short1",
            "confirm_new_password": "short1",
        },
        follow_redirects=True,
    )
    assert pw_resp.status_code == 200
    assert b"at least 8 characters" in pw_resp.data


def test_session_revocation_on_revoke_all_and_password_change(app):
    client_a = app.test_client()
    client_b = app.test_client()

    assert client_a.post("/login", data={"username": "testadmin", "password": "secret123"}).status_code == 302
    assert client_b.post("/login", data={"username": "testadmin", "password": "secret123"}).status_code == 302

    assert client_a.get("/products/").status_code == 200
    assert client_b.get("/products/").status_code == 200

    # Revoke all other devices from client_a
    revoke_resp = client_a.post("/settings/revoke-sessions", follow_redirects=True)
    assert revoke_resp.status_code == 200
    assert b"All other active sessions have been signed out" in revoke_resp.data

    # client_a stays signed in; client_b is invalidated and redirected to /login
    assert client_a.get("/products/").status_code == 200
    b_after_revoke = client_b.get("/products/", follow_redirects=False)
    assert b_after_revoke.status_code == 302
    assert "/login" in b_after_revoke.headers["Location"]

    # Re-authenticate client_b, then change password from client_a
    assert client_b.post("/login", data={"username": "testadmin", "password": "secret123"}).status_code == 302
    assert client_b.get("/products/").status_code == 200

    pw_resp = client_a.post(
        "/settings/account",
        data={
            "full_name": "Test Admin",
            "email": "testadmin@smartstock.io",
            "current_password": "secret123",
            "new_password": "newsecret123",
            "confirm_new_password": "newsecret123",
        },
        follow_redirects=True,
    )
    assert pw_resp.status_code == 200
    assert b"Account profile updated" in pw_resp.data

    assert client_a.get("/products/").status_code == 200
    b_after_pw = client_b.get("/products/", follow_redirects=False)
    assert b_after_pw.status_code == 302
    assert "/login" in b_after_pw.headers["Location"]


def test_audit_logs_recorded_for_auth_and_mutations(app, client):
    # Failed login then successful login
    client.post("/login", data={"username": "testadmin", "password": "wrongpassword"})
    client.post("/login", data={"username": "testadmin", "password": "secret123"})

    with app.app_context():
        product = Product.query.filter_by(sku="TST-001").first()
        pid = product.id

    # Complete a sale
    sale_resp = client.post(
        "/sales/new",
        json={"items": [{"product_id": pid, "quantity": 1}], "payment_method": "Cash"},
    )
    assert sale_resp.status_code == 200

    # Update store settings
    client.post(
        "/settings/store",
        data={
            "business_name": "Audit Test Store",
            "business_tagline": "Fast & Safe",
            "business_email": "audit@smartstock.io",
            "currency_symbol": "$",
            "default_tax_rate": "0.00",
            "default_min_stock": "5",
            "enable_low_stock_alerts": "y",
            "enable_out_of_stock_alerts": "y",
        },
    )

    with app.app_context():
        actions = {row.action for row in AuditLog.query.all()}
        assert "auth.login.failure" in actions
        assert "auth.login.success" in actions
        assert "sale.create" in actions
        assert "settings.store.update" in actions


def test_login_rate_limiting_returns_429():
    limited_app = create_app("testing", {"RATELIMIT_ENABLED": True})
    with limited_app.app_context():
        db.create_all()
        user = User(username="rluser", email="rl@example.com", full_name="Rate User", role="owner", active=True)
        user.set_password("secret123")
        db.session.add(user)
        db.session.commit()

    rl_client = limited_app.test_client()
    env = {"REMOTE_ADDR": "198.51.100.77"}
    for _ in range(10):
        resp = rl_client.post(
            "/login",
            data={"username": "rluser", "password": "wrong-password"},
            environ_base=env,
        )
        assert resp.status_code == 200

    blocked = rl_client.post(
        "/login",
        data={"username": "rluser", "password": "wrong-password"},
        environ_base=env,
    )
    assert blocked.status_code == 429

    with limited_app.app_context():
        db.session.remove()
        db.drop_all()


def test_security_headers_and_health_ready(client):
    resp = client.get("/login")
    assert resp.status_code == 200
    assert "Content-Security-Policy" in resp.headers
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.get_json() == {"status": "ready", "database": "ok"}


def test_products_and_customers_pagination(app, auth_client):
    with app.app_context():
        admin = User.query.filter_by(username="testadmin").first()
        cat = Category.query.filter_by(user_id=admin.id).first()
        for idx in range(1, 30):
            db.session.add(
                Product(
                    user_id=admin.id,
                    sku=f"PG-{idx:03d}",
                    name=f"Paged Product {idx:02d}",
                    category_id=cat.id,
                    purchase_price=5.00,
                    selling_price=10.00,
                    quantity=15,
                    min_stock_level=2,
                )
            )
            db.session.add(
                Customer(
                    user_id=admin.id,
                    name=f"Paged Customer {idx:02d}",
                    phone=f"555-90{idx:02d}",
                )
            )
        db.session.commit()

    page1 = auth_client.get("/products/?page=1&sort=name_asc")
    assert page1.status_code == 200
    assert b"Showing 1&ndash;25 of 31" in page1.data
    assert b"?page=2" in page1.data or b"page=2" in page1.data

    page2 = auth_client.get("/products/?page=2&sort=name_asc")
    assert page2.status_code == 200
    assert b"Showing 26&ndash;31 of 31" in page2.data

    cust_page2 = auth_client.get("/customers/?page=2")
    assert cust_page2.status_code == 200
    assert b"Showing 26&ndash;30 of 30" in cust_page2.data


def test_alembic_upgrade_on_fresh_sqlite(tmp_path):
    fresh_db = (tmp_path / "alembic_fresh.db").as_posix()
    mig_app = create_app(
        "testing",
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{fresh_db}",
        },
    )
    with mig_app.app_context():
        db.drop_all()
        alembic_upgrade(directory="migrations")
        inspector = inspect(db.engine)
        tables = set(inspector.get_table_names())
        assert "audit_logs" in tables
        assert "users" in tables
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        assert "auth_token_version" in user_cols
        db.session.remove()
