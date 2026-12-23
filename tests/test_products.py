from decimal import Decimal

from app.models import Category, Product, SaleItem, StockMovement, db


def test_create_product_and_initial_movement(auth_client, app):
    with app.app_context():
        cat = Category.query.first()
        cat_id = cat.id

    resp = auth_client.post(
        "/products/create",
        data={
            "sku": "TST-003",
            "name": "Ergonomic Mouse",
            "category_id": cat_id,
            "purchase_price": "15.00",
            "selling_price": "29.99",
            "quantity": 25,
            "min_stock_level": 5,
            "description": "Silent wireless mouse",
            "is_active": "y",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Ergonomic Mouse" in resp.data

    with app.app_context():
        prod = Product.query.filter_by(sku="TST-003").first()
        assert prod is not None
        assert prod.selling_price == Decimal("29.99")
        assert prod.quantity == 25
        mv = StockMovement.query.filter_by(product_id=prod.id, movement_type="INITIAL").first()
        assert mv is not None
        assert mv.quantity_change == 25


def test_zero_price_and_zero_quantity_allowed_but_negative_or_blank_rejected(auth_client, app):
    with app.app_context():
        cat_id = Category.query.first().id

    # Zero purchase price & zero stock should succeed
    ok_resp = auth_client.post(
        "/products/create",
        data={
            "sku": "FREE-01",
            "name": "Promo Sticker Pack",
            "category_id": cat_id,
            "purchase_price": "0.00",
            "selling_price": "0.00",
            "quantity": 0,
            "min_stock_level": 0,
            "is_active": "y",
        },
        follow_redirects=True,
    )
    assert ok_resp.status_code == 200
    with app.app_context():
        assert Product.query.filter_by(sku="FREE-01").first() is not None

    # Negative price/qty or whitespace SKU rejected
    for bad_sku, bad_price, bad_qty in [("BAD-001", "-5.00", -2), ("   ", "10.00", 5)]:
        auth_client.post(
            "/products/create",
            data={
                "sku": bad_sku,
                "name": "Invalid Item",
                "category_id": cat_id,
                "purchase_price": bad_price,
                "selling_price": "10.00",
                "quantity": bad_qty,
                "min_stock_level": 5,
            },
            follow_redirects=True,
        )
    with app.app_context():
        assert Product.query.filter_by(sku="BAD-001").first() is None
        assert Product.query.filter_by(sku="").first() is None


def test_update_and_delete_sold_product_preserves_invoice(auth_client, app):
    with app.app_context():
        prod = Product.query.filter_by(sku="TST-001").first()
        prod_id = prod.id
        cat_id = prod.category_id

    resp = auth_client.post(
        f"/products/{prod_id}/edit",
        data={
            "sku": "TST-001",
            "name": "Wireless Keyboard Pro",
            "category_id": cat_id,
            "purchase_price": "22.00",
            "selling_price": "49.50",
            "quantity": 15,
            "min_stock_level": 4,
            "description": "Updated keyboard",
            "is_active": "y",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Wireless Keyboard Pro" in resp.data

    with app.app_context():
        updated = db.session.get(Product, prod_id)
        assert updated.name == "Wireless Keyboard Pro"
        assert updated.quantity == 15
        mv = StockMovement.query.filter_by(product_id=prod_id, movement_type="ADJUSTMENT").first()
        assert mv is not None
        assert mv.quantity_change == 5

    # Sell 2 units, then delete product and ensure invoice & PDF remain intact
    sale_resp = auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": prod_id, "quantity": 2}], "payment_method": "Cash"},
    )
    assert sale_resp.status_code == 200
    sale_id = sale_resp.get_json()["sale_id"]

    del_resp = auth_client.post(f"/products/{prod_id}/delete", follow_redirects=True)
    assert del_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Product, prod_id) is None
        sale_item = SaleItem.query.filter_by(sale_id=sale_id).first()
        assert sale_item is not None
        assert sale_item.product_id is None
        assert sale_item.product_name == "Wireless Keyboard Pro"

    assert auth_client.get(f"/invoices/{sale_id}").status_code == 200
    pdf_resp = auth_client.get(f"/invoices/{sale_id}/pdf")
    assert pdf_resp.status_code == 200 and pdf_resp.data.startswith(b"%PDF")
