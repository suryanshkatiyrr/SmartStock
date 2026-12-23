from decimal import Decimal

from app.models import Product, Purchase, Sale, SaleItem, SaleReturn, StockMovement, User, db
from app.services import get_dashboard_metrics


def test_purchase_entry_increases_stock_and_logs_movement(auth_client, app):
    with app.app_context():
        owner = User.query.filter_by(username="testadmin").first()
        owner_id = owner.id
        p1 = Product.query.filter_by(user_id=owner_id, sku="TST-001").first()  # qty 10, cost 20.00
        p2 = Product.query.filter_by(user_id=owner_id, sku="TST-002").first()  # qty 2, cost 3.00
        p1_id, p2_id = p1.id, p2.id

    # Invalid purchase (empty supplier) must not touch stock
    bad_resp = auth_client.post(
        "/purchases/new",
        json={
            "supplier_name": "",
            "items": [{"product_id": p1_id, "quantity": 5, "unit_cost": "18.00"}],
        },
    )
    assert bad_resp.status_code == 400
    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 10

    # Valid multi-item purchase entry via HTML form POST
    resp = auth_client.post(
        "/purchases/new",
        data={
            "supplier_name": "Acme Distributors",
            "supplier_invoice": "SUP-8841",
            "notes": "Morning delivery",
            "update_cost_price": "on",
            "product_id[]": [str(p1_id), str(p2_id)],
            "quantity[]": ["6", "8"],
            "unit_cost[]": ["18.50", "2.75"],
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Acme Distributors" in resp.data

    with app.app_context():
        p1_after = db.session.get(Product, p1_id)
        p2_after = db.session.get(Product, p2_id)
        assert p1_after.quantity == 16
        assert p1_after.purchase_price == Decimal("18.50")
        assert p2_after.quantity == 10
        assert p2_after.purchase_price == Decimal("2.75")

        po = Purchase.query.filter_by(user_id=owner_id).first()
        assert po is not None
        assert po.purchase_number.startswith("PO-")
        assert po.total_cost == Decimal("133.00")  # 6*18.50 + 8*2.75 = 111 + 22

        mvs = StockMovement.query.filter_by(user_id=owner_id, purchase_id=po.id, movement_type="PURCHASE").all()
        assert len(mvs) == 2
        assert all("SUP-8841" in m.reference for m in mvs)


def test_sale_return_restores_stock_updates_dashboard_and_prevents_over_return(auth_client, app):
    with app.app_context():
        owner = User.query.filter_by(username="testadmin").first()
        owner_id = owner.id
        p1 = Product.query.filter_by(user_id=owner_id, sku="TST-001").first()  # price 45, qty 10
        p1_id = p1.id

    # Create a sale of 4 units ($180 subtotal - $20 discount = $160 total)
    sale_resp = auth_client.post(
        "/sales/new",
        json={
            "items": [{"product_id": p1_id, "quantity": 4}],
            "discount_type": "fixed",
            "discount_value": "20.00",
            "payment_method": "Card",
        },
    )
    assert sale_resp.status_code == 200
    sale_id = sale_resp.get_json()["sale_id"]

    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 6
        sale_item = SaleItem.query.filter_by(sale_id=sale_id, product_id=p1_id).first()
        si_id = sale_item.id
        assert get_dashboard_metrics(owner_id)["total_revenue"] == Decimal("160.00")

    # Partial return of 1 unit (proportional refund: 45 * (160/180) = 40.00)
    ret1 = auth_client.post(
        f"/invoices/{sale_id}/return",
        json={
            "items": [{"sale_item_id": si_id, "quantity": 1}],
            "reason": "Damaged box on arrival",
            "refund_method": "Card",
        },
    )
    assert ret1.status_code == 200
    assert ret1.get_json()["return_number"].startswith("RET-")
    assert ret1.get_json()["total_refund"] == 40.0

    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 7
        sale = db.session.get(Sale, sale_id)
        assert sale.payment_status == "Partially Returned"
        assert get_dashboard_metrics(owner_id)["total_revenue"] == Decimal("120.00")

    # Attempting to return 4 more units (only 3 left returnable) must fail atomically
    over_ret = auth_client.post(
        f"/invoices/{sale_id}/return",
        json={
            "items": [{"sale_item_id": si_id, "quantity": 4}],
            "reason": "Over-return test",
            "refund_method": "Cash",
        },
    )
    assert over_ret.status_code == 400
    assert b"only 3 returnable" in over_ret.data
    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 7

    # Return remaining 3 units via HTML form POST -> full return
    ret2 = auth_client.post(
        f"/invoices/{sale_id}/return",
        data={
            "sale_item_id[]": [str(si_id)],
            "quantity[]": ["3"],
            "reason": "Full remainder returned",
            "refund_method": "Cash",
        },
        follow_redirects=True,
    )
    assert ret2.status_code == 200
    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 10
        sale = db.session.get(Sale, sale_id)
        assert sale.payment_status == "Returned"
        assert sale.returned_total == Decimal("160.00")
        assert get_dashboard_metrics(owner_id)["total_revenue"] == Decimal("0.00")
        ret_mvs = StockMovement.query.filter_by(user_id=owner_id, sale_id=sale_id, movement_type="RETURN").all()
        assert len(ret_mvs) == 2
        assert sum(m.quantity_change for m in ret_mvs) == 4


def test_configurable_low_stock_and_out_of_stock_alerts(auth_client, app):
    with app.app_context():
        owner = User.query.filter_by(username="testadmin").first()
        owner_id = owner.id
        p1 = Product.query.filter_by(user_id=owner_id, sku="TST-001").first()  # qty 10
        p1_id = p1.id

    # Drain p1 to 0 (out of stock); p2 is already qty=2 <= min=5 (low stock)
    auth_client.post(
        "/inventory/adjust",
        data={"product_id": p1_id, "movement_type": "OUT", "quantity": 10, "reason": "Lost in transit"},
    )
    with app.app_context():
        m_on = get_dashboard_metrics(owner_id)
        assert m_on["out_of_stock_count"] == 1
        assert m_on["low_stock_count"] == 1

    # Disable low-stock alerts only (leave out-of-stock alerts enabled)
    auth_client.post(
        "/settings/store",
        data={
            "business_name": "SmartStock Test Store",
            "business_email": "testadmin@smartstock.io",
            "currency_symbol": "$",
            "default_tax_rate": "0.00",
            "default_min_stock": 12,
            "enable_out_of_stock_alerts": "y",
        },
        follow_redirects=True,
    )
    with app.app_context():
        m_partial = get_dashboard_metrics(owner_id)
        assert m_partial["low_stock_count"] == 0
        assert m_partial["out_of_stock_count"] == 1

    # Verify new product form pre-fills default_min_stock=12
    create_page = auth_client.get("/products/create")
    assert b'value="12"' in create_page.data


def test_purchase_and_return_respect_multi_user_isolation(app):
    client_a = app.test_client()
    client_b = app.test_client()

    client_a.post(
        "/register",
        data={
            "full_name": "Shop A",
            "username": "iso_a",
            "email": "isoa@example.com",
            "password": "password123",
            "confirm_password": "password123",
        },
    )
    client_b.post(
        "/register",
        data={
            "full_name": "Shop B",
            "username": "iso_b",
            "email": "isob@example.com",
            "password": "password123",
            "confirm_password": "password123",
        },
    )

    # Shop A creates category, product, purchase, and sale
    client_a.post("/categories/", data={"name": "General", "color": "#2563eb"})
    with app.app_context():
        ua = User.query.filter_by(username="iso_a").first()
        cat_a = ua.categories.first()
        cat_a_id = cat_a.id

    client_a.post(
        "/products/create",
        data={
            "sku": "ISO-1",
            "name": "Iso Item",
            "category_id": cat_a_id,
            "purchase_price": "10.00",
            "selling_price": "20.00",
            "quantity": 5,
            "min_stock_level": 2,
            "is_active": "y",
        },
    )
    with app.app_context():
        pa = Product.query.filter_by(user_id=ua.id, sku="ISO-1").first()
        pa_id = pa.id

    po_r = client_a.post(
        "/purchases/new",
        json={"supplier_name": "Sup A", "items": [{"product_id": pa_id, "quantity": 5, "unit_cost": "10.00"}]},
    )
    assert po_r.status_code == 200
    po_id = po_r.get_json()["purchase_id"]

    sale_r = client_a.post("/sales/new", json={"items": [{"product_id": pa_id, "quantity": 2}], "payment_method": "Cash"})
    assert sale_r.status_code == 200
    sale_id = sale_r.get_json()["sale_id"]

    with app.app_context():
        si_id = SaleItem.query.filter_by(sale_id=sale_id).first().id

    # Shop B cannot view Shop A's purchase, cannot receive stock into Shop A's product,
    # and cannot open or process a return on Shop A's invoice
    assert client_b.get(f"/purchases/{po_id}").status_code == 403
    assert b"PO-" not in client_b.get("/purchases/").data
    assert (
        client_b.post(
            "/purchases/new",
            json={"supplier_name": "Attacker", "items": [{"product_id": pa_id, "quantity": 10, "unit_cost": "1.00"}]},
        ).status_code
        == 400
    )
    assert client_b.get(f"/invoices/{sale_id}/return").status_code == 403
    assert (
        client_b.post(
            f"/invoices/{sale_id}/return",
            json={"items": [{"sale_item_id": si_id, "quantity": 1}], "reason": "Unauthorized"},
        ).status_code
        == 403
    )

    with app.app_context():
        assert db.session.get(Product, pa_id).quantity == 8  # 5 + 5 - 2 = 8 untouched
        assert SaleReturn.query.count() == 0
