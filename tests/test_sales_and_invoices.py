from decimal import Decimal

from app.models import Customer, Product, Sale, StockMovement, db


def test_sale_transaction_deducts_stock_and_generates_invoice(auth_client, app):
    with app.app_context():
        p1 = Product.query.filter_by(sku="TST-001").first()  # price 45.00, qty 10
        p2 = Product.query.filter_by(sku="TST-002").first()  # price 12.00, qty 2
        cust = Customer.query.first()
        p1_id, p2_id, cust_id = p1.id, p2.id, cust.id

    resp = auth_client.post(
        "/sales/new",
        json={
            "items": [
                {"product_id": p1_id, "quantity": 2},  # 90.00
                {"product_id": p2_id, "quantity": 1},  # 12.00
            ],
            "customer_id": cust_id,
            "discount_type": "fixed",
            "discount_value": "10.00",
            "payment_method": "Card",
            "notes": "Test POS checkout",
        },
    )
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["success"] is True
    assert payload["invoice_number"].startswith("INV-")
    sale_id = payload["sale_id"]

    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        assert sale is not None
        assert sale.subtotal == Decimal("102.00")
        assert sale.discount_amount == Decimal("10.00")
        assert sale.total_amount == Decimal("92.00")
        assert len(sale.items) == 2

        assert db.session.get(Product, p1_id).quantity == 8
        assert db.session.get(Product, p2_id).quantity == 1

        mvs = StockMovement.query.filter_by(sale_id=sale_id, movement_type="SALE").all()
        assert len(mvs) == 2

    # Second sale on the same day must produce a distinct sequential invoice number
    resp2 = auth_client.post(
        "/sales/new",
        data={
            "product_id[]": [str(p1_id)],
            "quantity[]": ["3"],
            "discount_type": "percent",
            "discount_value": "10",
            "payment_method": "Cash",
        },
        follow_redirects=False,
    )
    assert resp2.status_code == 302
    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 5
        sales = Sale.query.order_by(Sale.id.asc()).all()
        assert len(sales) == 2
        assert sales[0].invoice_number != sales[1].invoice_number
        assert sales[1].discount_amount == Decimal("13.50")  # 10% of 135.00
        assert sales[1].total_amount == Decimal("121.50")

    inv_resp = auth_client.get(f"/invoices/{sale_id}")
    assert inv_resp.status_code == 200
    assert payload["invoice_number"].encode() in inv_resp.data

    print_resp = auth_client.get(f"/invoices/{sale_id}/print")
    assert print_resp.status_code == 200

    pdf_resp = auth_client.get(f"/invoices/{sale_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.mimetype == "application/pdf"
    assert pdf_resp.data.startswith(b"%PDF")


def test_failed_sale_does_not_partially_deduct_inventory(auth_client, app):
    with app.app_context():
        p1 = Product.query.filter_by(sku="TST-001").first()  # qty 10
        p2 = Product.query.filter_by(sku="TST-002").first()  # qty 2
        p1_id, p2_id = p1.id, p2.id

    # Request valid qty for p1, but invalid excessive qty for p2
    resp = auth_client.post(
        "/sales/new",
        json={
            "items": [
                {"product_id": p1_id, "quantity": 3},
                {"product_id": p2_id, "quantity": 99},
            ],
            "payment_method": "Cash",
        },
    )
    assert resp.status_code == 400
    data = resp.get_json()
    assert data["success"] is False
    assert "Insufficient stock" in data["error"]

    # Aggregated duplicate line items exceeding stock (6 + 6 = 12 > 10) must also fail
    dup_resp = auth_client.post(
        "/sales/new",
        json={
            "items": [
                {"product_id": p1_id, "quantity": 6},
                {"product_id": p1_id, "quantity": 6},
            ],
            "payment_method": "Cash",
        },
    )
    assert dup_resp.status_code == 400

    # Malformed payloads & excessive discounts must fail with 400
    for bad_payload in [
        {"items": ["invalid"], "payment_method": "Cash"},
        {"items": [{"product_id": p1_id, "quantity": True}], "payment_method": "Cash"},
        {"items": [{"product_id": p1_id, "quantity": 1}], "discount_type": "percent", "discount_value": "150"},
        {"items": [{"product_id": p1_id, "quantity": 1}], "discount_type": "fixed", "discount_value": "9999"},
    ]:
        bad_r = auth_client.post("/sales/new", json=bad_payload)
        assert bad_r.status_code == 400

    with app.app_context():
        assert db.session.get(Product, p1_id).quantity == 10
        assert db.session.get(Product, p2_id).quantity == 2
        assert Sale.query.count() == 0
