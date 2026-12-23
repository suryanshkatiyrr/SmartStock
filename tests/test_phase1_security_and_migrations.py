import sqlite3

from flask_migrate import upgrade as alembic_upgrade
from sqlalchemy import inspect, text
from werkzeug.security import generate_password_hash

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
        db.engine.dispose()


def test_pre_alembic_database_upgrades_preserving_data_and_all_columns(tmp_path):
    """
    Simulate a pre-Alembic production DB (tables created by commit 222815b db.create_all(),
    missing alembic_version, users.auth_token_version, and audit_logs) and verify startup +
    Alembic upgrade add missing schema safely while preserving existing accounts and business data.
    """
    pre_db_path = tmp_path / "pre_alembic_render.db"
    pw_hash_1 = generate_password_hash("ownerpass123")
    pw_hash_2 = generate_password_hash("ownerpass456")

    conn = sqlite3.connect(pre_db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                username VARCHAR(64) NOT NULL UNIQUE,
                email VARCHAR(120) NOT NULL UNIQUE,
                full_name VARCHAR(120) NOT NULL,
                password_hash VARCHAR(256) NOT NULL,
                role VARCHAR(32) NOT NULL,
                active BOOLEAN NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE store_settings (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
                business_name VARCHAR(150) NOT NULL,
                business_tagline VARCHAR(200) NOT NULL,
                business_email VARCHAR(120) NOT NULL,
                business_phone VARCHAR(40) NOT NULL,
                business_address TEXT NOT NULL,
                tax_id VARCHAR(64) NOT NULL,
                currency_symbol VARCHAR(8) NOT NULL,
                default_tax_rate NUMERIC(5, 2) NOT NULL,
                default_min_stock INTEGER NOT NULL,
                enable_low_stock_alerts BOOLEAN NOT NULL,
                enable_out_of_stock_alerts BOOLEAN NOT NULL,
                invoice_footer TEXT NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE categories (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name VARCHAR(80) NOT NULL,
                description TEXT,
                color VARCHAR(20) NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT uq_category_user_name UNIQUE (user_id, name)
            );
            CREATE TABLE customers (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name VARCHAR(120) NOT NULL,
                phone VARCHAR(40) NOT NULL,
                email VARCHAR(120),
                address TEXT,
                notes TEXT,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE purchases (
                id INTEGER PRIMARY KEY,
                purchase_number VARCHAR(40) NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                supplier_name VARCHAR(150) NOT NULL,
                supplier_invoice VARCHAR(80),
                notes TEXT,
                total_cost NUMERIC(12, 2) NOT NULL,
                purchase_date DATETIME NOT NULL,
                created_at DATETIME NOT NULL,
                CONSTRAINT uq_purchase_user_number UNIQUE (user_id, purchase_number)
            );
            CREATE TABLE products (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                sku VARCHAR(50) NOT NULL,
                name VARCHAR(150) NOT NULL,
                category_id INTEGER NOT NULL REFERENCES categories(id),
                purchase_price NUMERIC(12, 2) NOT NULL,
                selling_price NUMERIC(12, 2) NOT NULL,
                quantity INTEGER NOT NULL,
                min_stock_level INTEGER NOT NULL,
                description TEXT,
                is_active BOOLEAN NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT uq_product_user_sku UNIQUE (user_id, sku)
            );
            CREATE TABLE sales (
                id INTEGER PRIMARY KEY,
                invoice_number VARCHAR(40) NOT NULL,
                customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
                customer_name_snapshot VARCHAR(120) NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                subtotal NUMERIC(12, 2) NOT NULL,
                discount_type VARCHAR(16) NOT NULL,
                discount_value NUMERIC(12, 2) NOT NULL,
                discount_amount NUMERIC(12, 2) NOT NULL,
                tax_amount NUMERIC(12, 2) NOT NULL,
                total_amount NUMERIC(12, 2) NOT NULL,
                payment_method VARCHAR(32) NOT NULL,
                payment_status VARCHAR(24) NOT NULL,
                notes TEXT,
                sale_date DATETIME NOT NULL,
                created_at DATETIME NOT NULL,
                CONSTRAINT uq_sale_user_invoice UNIQUE (user_id, invoice_number)
            );
            CREATE TABLE purchase_items (
                id INTEGER PRIMARY KEY,
                purchase_id INTEGER NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                product_sku VARCHAR(50) NOT NULL,
                product_name VARCHAR(150) NOT NULL,
                quantity INTEGER NOT NULL,
                unit_cost NUMERIC(12, 2) NOT NULL,
                line_total NUMERIC(12, 2) NOT NULL
            );
            CREATE TABLE sale_items (
                id INTEGER PRIMARY KEY,
                sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                product_sku VARCHAR(50) NOT NULL,
                product_name VARCHAR(150) NOT NULL,
                quantity INTEGER NOT NULL,
                unit_price NUMERIC(12, 2) NOT NULL,
                purchase_price_snapshot NUMERIC(12, 2) NOT NULL,
                line_total NUMERIC(12, 2) NOT NULL
            );
            CREATE TABLE sale_returns (
                id INTEGER PRIMARY KEY,
                return_number VARCHAR(40) NOT NULL,
                sale_id INTEGER NOT NULL REFERENCES sales(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                reason VARCHAR(255) NOT NULL,
                refund_method VARCHAR(32) NOT NULL,
                total_refund NUMERIC(12, 2) NOT NULL,
                return_date DATETIME NOT NULL,
                created_at DATETIME NOT NULL,
                CONSTRAINT uq_return_user_number UNIQUE (user_id, return_number)
            );
            CREATE TABLE stock_movements (
                id INTEGER PRIMARY KEY,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                product_sku VARCHAR(50) NOT NULL,
                product_name VARCHAR(150) NOT NULL,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                sale_id INTEGER REFERENCES sales(id) ON DELETE SET NULL,
                purchase_id INTEGER REFERENCES purchases(id) ON DELETE SET NULL,
                movement_type VARCHAR(24) NOT NULL,
                quantity_change INTEGER NOT NULL,
                previous_quantity INTEGER NOT NULL,
                new_quantity INTEGER NOT NULL,
                reason VARCHAR(255) NOT NULL,
                reference VARCHAR(80),
                created_at DATETIME NOT NULL
            );
            CREATE TABLE sale_return_items (
                id INTEGER PRIMARY KEY,
                sale_return_id INTEGER NOT NULL REFERENCES sale_returns(id) ON DELETE CASCADE,
                sale_item_id INTEGER NOT NULL REFERENCES sale_items(id) ON DELETE CASCADE,
                product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
                product_sku VARCHAR(50) NOT NULL,
                product_name VARCHAR(150) NOT NULL,
                quantity INTEGER NOT NULL,
                unit_price NUMERIC(12, 2) NOT NULL,
                line_refund NUMERIC(12, 2) NOT NULL
            );
            """
        )
        now = "2026-12-20 10:00:00"
        conn.execute(
            "INSERT INTO users (id, username, email, full_name, password_hash, role, active, created_at, updated_at) "
            "VALUES (1, 'shopone', 'one@shop.test', 'Shop One', ?, 'owner', 1, ?, ?), "
            "(2, 'shoptwo', 'two@shop.test', 'Shop Two', ?, 'owner', 1, ?, ?)",
            (pw_hash_1, now, now, pw_hash_2, now, now),
        )
        conn.execute(
            "INSERT INTO store_settings (id, user_id, business_name, business_tagline, business_email, "
            "business_phone, business_address, tax_id, currency_symbol, default_tax_rate, "
            "default_min_stock, enable_low_stock_alerts, enable_out_of_stock_alerts, invoice_footer, updated_at) "
            "VALUES (1, 1, 'Existing Shop One', 'Quality Goods', 'one@shop.test', '', '', '', '$', 0.00, 5, 1, 1, '', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO categories (id, user_id, name, description, color, created_at, updated_at) "
            "VALUES (1, 1, 'Hardware', 'Tools', '#2563eb', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO products (id, user_id, sku, name, category_id, purchase_price, selling_price, "
            "quantity, min_stock_level, description, is_active, created_at, updated_at) "
            "VALUES (1, 1, 'HW-100', 'Hammer Pro', 1, 8.00, 15.00, 12, 3, '', 1, ?, ?)",
            (now, now),
        )
        conn.commit()
    finally:
        conn.close()

    prod_app = create_app(
        "production",
        {
            "SECRET_KEY": "a-very-strong-production-secret-key-2026",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{pre_db_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
            "SESSION_COOKIE_SECURE": False,
            "REMEMBER_COOKIE_SECURE": False,
            "RATELIMIT_ENABLED": False,
        },
    )

    with prod_app.app_context():
        inspector = inspect(db.engine)
        # Verify every model table and column exists after automatic upgrade
        for table_name, table_obj in db.metadata.tables.items():
            assert inspector.has_table(table_name), f"Missing table: {table_name}"
            actual_cols = {c["name"] for c in inspector.get_columns(table_name)}
            expected_cols = {c.name for c in table_obj.columns}
            assert expected_cols.issubset(actual_cols), (
                f"Missing columns on {table_name}: {expected_cols - actual_cols}"
            )

        version = db.session.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert version == "582d94ce3b86"

        users = User.query.order_by(User.id.asc()).all()
        assert [u.username for u in users] == ["shopone", "shoptwo"]
        assert all(u.auth_token_version and len(u.auth_token_version) == 32 for u in users)
        assert users[0].auth_token_version != users[1].auth_token_version
        assert Product.query.filter_by(user_id=1, sku="HW-100").first().quantity == 12

    client = prod_app.test_client()
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.get_json() == {"status": "ready", "database": "ok"}

    root_resp = client.get("/", follow_redirects=False)
    assert root_resp.status_code == 302
    assert "/login" in root_resp.headers["Location"]

    login_resp = client.post(
        "/login",
        data={"username": "shopone", "password": "ownerpass123"},
        follow_redirects=True,
    )
    assert login_resp.status_code == 200
    assert b"Dashboard" in login_resp.data
    assert b"Existing Shop One" in login_resp.data

    with prod_app.app_context():
        db.session.remove()
        db.engine.dispose()
