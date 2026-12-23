from decimal import Decimal

from app import create_app
from app.models import Category, Customer, Product, Sale, StockMovement, StoreSetting, User, db
from app.services import get_dashboard_metrics, get_sales_report_data


def _register_and_login(client, username, email, full_name, business_name, password="password123"):
    resp = client.post(
        "/register",
        data={
            "full_name": full_name,
            "business_name": business_name,
            "username": username,
            "email": email,
            "password": password,
            "confirm_password": password,
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return resp


def test_fresh_startup_has_no_demo_data():
    fresh_app = create_app("testing")
    with fresh_app.app_context():
        db.create_all()
        assert User.query.count() == 0
        assert Category.query.count() == 0
        assert Product.query.count() == 0
        assert Customer.query.count() == 0
        assert Sale.query.count() == 0
        assert StoreSetting.query.count() == 0
        db.session.remove()
        db.drop_all()


def test_multi_user_registration_empty_workspace_and_full_data_isolation(app):
    client_a = app.test_client()
    client_b = app.test_client()

    # 1. Register Shop Owner A and Shop Owner B
    _register_and_login(client_a, "shop_a", "a@shopa.com", "Alice Owner", "Alice Electronics")
    resp_b = _register_and_login(client_b, "shop_b", "b@shopb.com", "Bob Owner", "Bob Mart")

    # New account B must start completely empty (no demo data, no testadmin data)
    assert b"Your SmartStock workspace is ready" in resp_b.data
    assert b"Wireless Keyboard" not in resp_b.data
    assert b"Jane Doe" not in resp_b.data

    with app.app_context():
        user_a = User.query.filter_by(username="shop_a").first()
        user_b = User.query.filter_by(username="shop_b").first()
        assert user_a is not None and user_b is not None
        assert get_dashboard_metrics(user_a.id)["total_products"] == 0
        assert get_dashboard_metrics(user_b.id)["total_products"] == 0

    # 2. Shop A creates Category, Product, Customer, and completes a Sale
    client_a.post("/categories/", data={"name": "Shared Name", "description": "A cat", "color": "#2563eb"})
    with app.app_context():
        cat_a = Category.query.filter_by(user_id=user_a.id, name="Shared Name").first()
        assert cat_a is not None
        cat_a_id = cat_a.id

    client_a.post(
        "/products/create",
        data={
            "sku": "SHARED-001",
            "name": "Alice Secret Item",
            "category_id": cat_a_id,
            "purchase_price": "10.00",
            "selling_price": "30.00",
            "quantity": 12,
            "min_stock_level": 3,
            "is_active": "y",
        },
    )
    client_a.post(
        "/customers/create",
        data={"name": "Alice VIP", "phone": "555-1111", "email": "vip@shopa.com"},
    )

    with app.app_context():
        prod_a = Product.query.filter_by(user_id=user_a.id, sku="SHARED-001").first()
        cust_a = Customer.query.filter_by(user_id=user_a.id, name="Alice VIP").first()
        prod_a_id = prod_a.id
        cust_a_id = cust_a.id

    sale_a_resp = client_a.post(
        "/sales/new",
        json={
            "items": [{"product_id": prod_a_id, "quantity": 2}],
            "customer_id": cust_a_id,
            "payment_method": "Card",
        },
    )
    assert sale_a_resp.status_code == 200
    sale_a_id = sale_a_resp.get_json()["sale_id"]

    # 3. Shop B can use the exact same Category name and Product SKU independently
    client_b.post("/categories/", data={"name": "Shared Name", "description": "B cat", "color": "#10b981"})
    with app.app_context():
        cat_b = Category.query.filter_by(user_id=user_b.id, name="Shared Name").first()
        assert cat_b is not None and cat_b.id != cat_a_id
        cat_b_id = cat_b.id

    client_b.post(
        "/products/create",
        data={
            "sku": "SHARED-001",
            "name": "Bob Own Item",
            "category_id": cat_b_id,
            "purchase_price": "5.00",
            "selling_price": "15.00",
            "quantity": 5,
            "min_stock_level": 2,
            "is_active": "y",
        },
    )

    # 4. Verify Shop B's lists, dashboard, search API, reports, and exports contain ONLY Bob's data
    assert b"Alice Secret Item" not in client_b.get("/products/").data
    assert b"Bob Own Item" in client_b.get("/products/").data
    assert b"Alice VIP" not in client_b.get("/customers/").data
    assert b"INV-" not in client_b.get("/invoices/").data
    assert len(client_b.get("/products/api/search?q=Alice").get_json()) == 0
    assert b"Alice Secret Item" not in client_b.get("/reports/?period=all").data
    assert b"Alice Secret Item" not in client_b.get("/reports/export/csv?period=all").data

    with app.app_context():
        dash_b = get_dashboard_metrics(user_b.id)
        assert dash_b["total_products"] == 1
        assert dash_b["total_sales"] == 0
        assert dash_b["total_revenue"] == Decimal("0.00")
        rep_b = get_sales_report_data(user_id=user_b.id, period="all")
        assert rep_b["total_orders"] == 0
        assert rep_b["total_revenue"] == Decimal("0.00")

    # 5. Direct ID access / mutation attempts by Shop B against Shop A's records MUST be blocked (403)
    assert client_b.get(f"/categories/{cat_a_id}/edit").status_code == 403
    assert client_b.post(f"/categories/{cat_a_id}/delete").status_code == 403
    assert client_b.get(f"/products/{prod_a_id}/edit").status_code == 403
    assert client_b.post(f"/products/{prod_a_id}/delete").status_code == 403
    assert client_b.get(f"/inventory/?product_id={prod_a_id}").status_code == 403
    assert client_b.post(
        "/inventory/adjust",
        data={"product_id": prod_a_id, "movement_type": "IN", "quantity": 5, "reason": "Hacked"},
    ).status_code == 403
    assert client_b.get(f"/customers/{cust_a_id}").status_code == 403
    assert client_b.get(f"/customers/{cust_a_id}/edit").status_code == 403
    assert client_b.post(f"/customers/{cust_a_id}/delete").status_code == 403
    assert client_b.get(f"/sales/{sale_a_id}").status_code == 403
    assert client_b.get(f"/invoices/{sale_a_id}").status_code == 403
    assert client_b.get(f"/invoices/{sale_a_id}/print").status_code == 403
    assert client_b.get(f"/invoices/{sale_a_id}/pdf").status_code == 403

    # 6. Shop B cannot sell Shop A's product or attach Shop A's customer in POS
    cross_sale_prod = client_b.post(
        "/sales/new",
        json={"items": [{"product_id": prod_a_id, "quantity": 1}], "payment_method": "Cash"},
    )
    assert cross_sale_prod.status_code == 400

    with app.app_context():
        bob_prod = Product.query.filter_by(user_id=user_b.id, sku="SHARED-001").first()
        bob_prod_id = bob_prod.id

    cross_sale_cust = client_b.post(
        "/sales/new",
        json={
            "items": [{"product_id": bob_prod_id, "quantity": 1}],
            "customer_id": cust_a_id,
            "payment_method": "Cash",
        },
    )
    assert cross_sale_cust.status_code == 400

    # Confirm Shop A's product stock (12 - 2 = 10) and Bob's product stock (5) were completely untouched
    with app.app_context():
        assert db.session.get(Product, prod_a_id).quantity == 10
        assert db.session.get(Product, bob_prod_id).quantity == 5
        assert StockMovement.query.filter_by(user_id=user_b.id).count() == 1  # Only Bob's INITIAL
