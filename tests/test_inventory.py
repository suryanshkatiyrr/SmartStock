from app.models import Product, StockMovement, db


def test_stock_adjustments_and_negative_guard(auth_client, app):
    with app.app_context():
        prod = Product.query.filter_by(sku="TST-001").first()
        prod_id = prod.id
        assert prod.quantity == 10

    # Add 5 units
    resp_in = auth_client.post(
        "/inventory/adjust",
        data={
            "product_id": prod_id,
            "movement_type": "IN",
            "quantity": 5,
            "reason": "Supplier delivery",
            "reference": "PO-100",
        },
        follow_redirects=True,
    )
    assert resp_in.status_code == 200
    with app.app_context():
        assert db.session.get(Product, prod_id).quantity == 15

    # Reduce 4 units
    resp_out = auth_client.post(
        "/inventory/adjust",
        data={
            "product_id": prod_id,
            "movement_type": "OUT",
            "quantity": 4,
            "reason": "Damaged packaging",
            "reference": "DMG-01",
        },
        follow_redirects=True,
    )
    assert resp_out.status_code == 200
    with app.app_context():
        assert db.session.get(Product, prod_id).quantity == 11

    # Exact audit adjustment to 20 units
    resp_adj = auth_client.post(
        "/inventory/adjust",
        data={
            "product_id": prod_id,
            "movement_type": "ADJUSTMENT",
            "quantity": 20,
            "reason": "Physical cycle count",
            "reference": "AUDIT-1",
        },
        follow_redirects=True,
    )
    assert resp_adj.status_code == 200
    with app.app_context():
        assert db.session.get(Product, prod_id).quantity == 20

    # Empty quantity should fail validation gracefully (no 500)
    resp_empty = auth_client.post(
        "/inventory/adjust",
        data={
            "product_id": prod_id,
            "movement_type": "IN",
            "quantity": "",
            "reason": "Missing qty",
        },
        follow_redirects=True,
    )
    assert resp_empty.status_code == 200
    assert b"Quantity is required" in resp_empty.data

    # Attempt to reduce more than available (should be rejected without changing stock)
    resp_fail = auth_client.post(
        "/inventory/adjust",
        data={
            "product_id": prod_id,
            "movement_type": "OUT",
            "quantity": 50,
            "reason": "Invalid over-deduction",
        },
        follow_redirects=True,
    )
    assert b"Cannot reduce 50 units" in resp_fail.data
    with app.app_context():
        assert db.session.get(Product, prod_id).quantity == 20
        movements = StockMovement.query.filter_by(product_id=prod_id).all()
        assert len(movements) == 3
        # Net movement delta (+5 -4 +9 = +10) matches 10 -> 20
        assert 10 + sum(m.quantity_change for m in movements) == 20
