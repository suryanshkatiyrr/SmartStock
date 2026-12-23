import time
from datetime import datetime, timedelta
from decimal import Decimal

from app.ai_engine import get_ai_intelligence_bundle, sync_reorder_recommendations
from app.models import (
    Category,
    ForecastSnapshot,
    Product,
    Purchase,
    PurchaseItem,
    ReorderRecommendation,
    Sale,
    SaleItem,
    SaleReturn,
    SaleReturnItem,
    Supplier,
    User,
    db,
    utc_now,
)
from app.tenancy import ensure_user_organization


def _seed_sale(org_id: int, user_id: int, prod: Product, qty: int, days_ago: int, idx: int) -> Sale:
    sale_dt = utc_now() - timedelta(days=days_ago)
    sale = Sale(
        invoice_number=f"AI-INV-{days_ago}-{idx}",
        organization_id=org_id,
        user_id=user_id,
        customer_name_snapshot="Walk-in Customer",
        subtotal=Decimal(prod.selling_price) * qty,
        total_amount=Decimal(prod.selling_price) * qty,
        paid_amount=Decimal(prod.selling_price) * qty,
        due_amount=Decimal("0.00"),
        payment_method="Cash",
        payment_status="Paid",
        sale_date=sale_dt,
    )
    db.session.add(sale)
    db.session.flush()
    db.session.add(
        SaleItem(
            sale_id=sale.id,
            product_id=prod.id,
            product_sku=prod.sku,
            product_name=prod.name,
            quantity=qty,
            unit_price=prod.selling_price,
            purchase_price_snapshot=prod.purchase_price,
            line_total=Decimal(prod.selling_price) * qty,
        )
    )
    return sale


def test_ai_empty_org_and_sparse_history_handling(app):
    # Register a brand-new empty org
    empty_client = app.test_client()
    assert (
        empty_client.post(
            "/register",
            data={
                "full_name": "Empty Shop Owner",
                "business_name": "Empty AI Shop",
                "username": "emptyai",
                "email": "emptyai@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=True,
        ).status_code
        == 200
    )

    page = empty_client.get("/ai/")
    assert page.status_code == 200
    assert b"Low Data Reliability Notice" in page.data

    fc = empty_client.get("/ai/api/forecast?horizon=15")
    assert fc.status_code == 200
    payload = fc.get_json()
    assert payload["predicted_total_units"] == 0.0
    assert payload["series"]["forecast_meta"]["confidence"] == "Insufficient Data"
    assert payload["series"]["forecast_meta"]["is_reliable"] is False

    # Add 1 product + 2 sales days -> Moving Average with Low confidence
    with app.app_context():
        u = User.query.filter_by(username="emptyai").first()
        org = ensure_user_organization(u.id)
        cat = Category(organization_id=org.id, user_id=u.id, name="Snacks", color="#2563eb")
        db.session.add(cat)
        db.session.flush()
        prod = Product(
            organization_id=org.id,
            user_id=u.id,
            sku="SNK-1",
            name="Chips Pack",
            category_id=cat.id,
            purchase_price=Decimal("5.00"),
            selling_price=Decimal("10.00"),
            quantity=20,
            min_stock_level=5,
        )
        db.session.add(prod)
        db.session.flush()
        _seed_sale(org.id, u.id, prod, 3, 2, 1)
        _seed_sale(org.id, u.id, prod, 4, 1, 2)
        db.session.commit()
        pid = prod.id

    fc2 = empty_client.get(f"/ai/api/forecast?horizon=7&product_id={pid}")
    assert fc2.status_code == 200
    meta2 = fc2.get_json()["series"]["forecast_meta"]
    assert meta2["method"] == "moving_average"
    assert meta2["confidence"] == "Low"
    assert meta2["is_reliable"] is False


def test_ai_forecasting_trends_seasonality_returns_and_backtest(auth_client, app):
    with app.app_context():
        admin = User.query.filter_by(username="testadmin").first()
        org = ensure_user_organization(admin.id)
        prod = Product.query.filter_by(sku="TST-001").first()
        prod.created_at = utc_now() - timedelta(days=60)
        prod.quantity = 50
        db.session.flush()

        # Seed 35 days with growing trend + weekend spikes (Fri=4, Sat=5)
        today = utc_now().date()
        for days_ago in range(35, 0, -1):
            d = today - timedelta(days=days_ago)
            base_qty = 2 if days_ago > 17 else 5
            if d.weekday() in (4, 5):
                base_qty *= 2
            _seed_sale(org.id, admin.id, prod, base_qty, days_ago, 1)

        # Add a returned sale of 20 units to ensure net demand subtracts returns
        ret_sale = _seed_sale(org.id, admin.id, prod, 20, 3, 99)
        db.session.flush()
        s_item = SaleItem.query.filter_by(sale_id=ret_sale.id).first()
        sr = SaleReturn(
            return_number="AI-RET-1",
            sale_id=ret_sale.id,
            organization_id=org.id,
            user_id=admin.id,
            reason="Test return excluded from demand",
            total_refund=s_item.line_total,
        )
        db.session.add(sr)
        db.session.flush()
        db.session.add(
            SaleReturnItem(
                sale_return_id=sr.id,
                sale_item_id=s_item.id,
                product_id=prod.id,
                product_sku=prod.sku,
                product_name=prod.name,
                quantity=20,
                unit_price=s_item.unit_price,
                line_refund=s_item.line_total,
            )
        )
        db.session.commit()
        pid = prod.id

    # Invalid horizon rejected cleanly
    assert auth_client.get("/ai/api/forecast?horizon=99").status_code == 400
    assert auth_client.get("/ai/api/forecast?horizon=abc").status_code == 400

    for h in (7, 15, 30):
        resp = auth_client.get(f"/ai/api/forecast?horizon={h}&product_id={pid}")
        assert resp.status_code == 200
        data = resp.get_json()
        series = data["series"]
        assert len(series["forecast_dates"]) == h
        assert len(series["forecast_units"]) == h
        assert series["forecast_meta"]["trend_direction"] == "Increasing"
        assert series["forecast_meta"]["seasonal_detected"] is True
        assert series["backtest"]["evaluated"] is True
        assert series["backtest"]["mae"] is not None
        assert series["backtest"]["wmape"] is not None

    # Refresh triggers persisted ForecastSnapshot
    assert auth_client.post("/ai/recommendations/refresh", data={"horizon": "15"}, follow_redirects=True).status_code == 200
    with app.app_context():
        assert ForecastSnapshot.query.count() >= 1


def test_smart_reorder_with_lead_time_incoming_po_and_draft_approval(auth_client, app):
    with app.app_context():
        admin = User.query.filter_by(username="testadmin").first()
        org = ensure_user_organization(admin.id)
        sup = Supplier(
            organization_id=org.id,
            user_id=admin.id,
            name="FastSupply Co",
            phone="5551234567",
            lead_time_days=5,
        )
        db.session.add(sup)
        db.session.flush()

        p1 = Product.query.filter_by(sku="TST-001").first()
        p1.quantity = 12
        p1.min_stock_level = 5
        p1.safety_stock_days = 3
        p1.created_at = utc_now() - timedelta(days=30)

        p2 = Product.query.filter_by(sku="TST-002").first()
        p2.quantity = 0
        p2.min_stock_level = 5

        # Link p1 to FastSupply via a past RECEIVED PO + add an incoming ORDERED PO of 5 units
        po_past = Purchase(
            purchase_number="PO-HIST-1",
            organization_id=org.id,
            user_id=admin.id,
            supplier_id=sup.id,
            supplier_name=sup.name,
            status="RECEIVED",
            total_cost=Decimal("100.00"),
            paid_amount=Decimal("100.00"),
            due_amount=Decimal("0.00"),
            purchase_date=utc_now() - timedelta(days=20),
        )
        db.session.add(po_past)
        db.session.flush()
        db.session.add(
            PurchaseItem(
                purchase_id=po_past.id,
                product_id=p1.id,
                product_sku=p1.sku,
                product_name=p1.name,
                quantity=10,
                unit_cost=p1.purchase_price,
                line_total=Decimal("200.00"),
            )
        )

        po_incoming = Purchase(
            purchase_number="PO-OPEN-1",
            organization_id=org.id,
            user_id=admin.id,
            supplier_id=sup.id,
            supplier_name=sup.name,
            status="ORDERED",
            total_cost=Decimal("100.00"),
            paid_amount=Decimal("0.00"),
            due_amount=Decimal("100.00"),
        )
        db.session.add(po_incoming)
        db.session.flush()
        db.session.add(
            PurchaseItem(
                purchase_id=po_incoming.id,
                product_id=p1.id,
                product_sku=p1.sku,
                product_name=p1.name,
                quantity=5,
                unit_cost=p1.purchase_price,
                line_total=Decimal("100.00"),
            )
        )

        # Steady demand of 3 units/day on p1
        for d_ago in range(1, 15):
            _seed_sale(org.id, admin.id, p1, 3, d_ago, 1)
        db.session.commit()
        p1_id, p2_id = p1.id, p2.id

    auth_client.post("/ai/recommendations/refresh", data={"horizon": "15"})

    with app.app_context():
        rec1 = ReorderRecommendation.query.filter_by(product_id=p1_id, status="PENDING").first()
        rec2 = ReorderRecommendation.query.filter_by(product_id=p2_id, status="PENDING").first()
        assert rec1 is not None
        assert rec1.incoming_stock == 5
        assert rec1.lead_time_days == 5
        assert rec1.suggested_qty > 0
        assert rec1.recommended_date is not None
        assert rec2 is not None and rec2.risk_level == "CRITICAL"
        rec1_id, rec2_id = rec1.id, rec2.id

    # User creates a DRAFT PO from rec1 -> stock stays 12, status becomes DRAFT, zero payments made
    po_create_resp = auth_client.post(f"/ai/recommendations/{rec1_id}/create-po", follow_redirects=True)
    assert po_create_resp.status_code == 200
    assert b"Draft Purchase Order" in po_create_resp.data

    with app.app_context():
        rec1_after = db.session.get(ReorderRecommendation, rec1_id)
        assert rec1_after.status == "APPROVED_PO"
        assert rec1_after.linked_purchase_id is not None
        draft_po = db.session.get(Purchase, rec1_after.linked_purchase_id)
        assert draft_po.status == "DRAFT"
        assert draft_po.paid_amount == Decimal("0.00")
        assert db.session.get(Product, p1_id).quantity == 12  # Never auto-received

    # User dismisses rec2
    auth_client.post(f"/ai/recommendations/{rec2_id}/dismiss", follow_redirects=True)
    with app.app_context():
        assert db.session.get(ReorderRecommendation, rec2_id).status == "DISMISSED"


def test_inventory_insights_and_large_dataset_performance(auth_client, app):
    with app.app_context():
        admin = User.query.filter_by(username="testadmin").first()
        org = ensure_user_organization(admin.id)
        cat = Category.query.first()

        # Dead stock product (old, 0 sales, stock > 0)
        dead = Product(
            organization_id=org.id,
            user_id=admin.id,
            sku="DEAD-01",
            name="Old VGA Adapter",
            category_id=cat.id,
            purchase_price=Decimal("10.00"),
            selling_price=Decimal("20.00"),
            quantity=15,
            min_stock_level=2,
            created_at=utc_now() - timedelta(days=45),
        )
        # Excess stock product (sold slowly, huge stock)
        excess = Product(
            organization_id=org.id,
            user_id=admin.id,
            sku="EX-01",
            name="Bulk Envelopes",
            category_id=cat.id,
            purchase_price=Decimal("2.00"),
            selling_price=Decimal("5.00"),
            quantity=500,
            min_stock_level=5,
            created_at=utc_now() - timedelta(days=45),
        )
        # Fast-moving product
        fast = Product.query.filter_by(sku="TST-001").first()
        fast.created_at = utc_now() - timedelta(days=30)
        db.session.add_all([dead, excess])
        db.session.flush()

        for d_ago in range(1, 20):
            _seed_sale(org.id, admin.id, fast, 2, d_ago, 1)
        _seed_sale(org.id, admin.id, excess, 1, 10, 2)

        # Add 80 extra catalog products + 200 historical sales to check large-dataset speed
        extra_prods = []
        for idx in range(80):
            p = Product(
                organization_id=org.id,
                user_id=admin.id,
                sku=f"SCALE-{idx:03d}",
                name=f"Scale Item {idx:03d}",
                category_id=cat.id,
                purchase_price=Decimal("5.00"),
                selling_price=Decimal("9.00"),
                quantity=25,
                min_stock_level=5,
            )
            extra_prods.append(p)
        db.session.add_all(extra_prods)
        db.session.flush()
        for idx, p in enumerate(extra_prods[:40]):
            _seed_sale(org.id, admin.id, p, 1, (idx % 20) + 1, 50 + idx)
        db.session.commit()
        org_id = org.id

    t0 = time.monotonic()
    with app.app_context():
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0

    insights = bundle["insights"]
    assert any(x["sku"] == "DEAD-01" for x in insights["dead_stock"])
    assert any(x["sku"] == "TST-001" for x in insights["fast_moving"])
    assert any(x["sku"] == "EX-01" for x in insights["excess_inventory"])

    api_resp = auth_client.get("/ai/api/insights")
    assert api_resp.status_code == 200
    assert api_resp.get_json()["success"] is True


def test_ai_rbac_and_cross_organization_isolation(app, auth_client):
    # Create a Cashier (forbidden from AI) and Staff (allowed) inside Org A
    assert (
        auth_client.post(
            "/settings/team/add",
            data={
                "full_name": "POS Cashier",
                "username": "aicashier",
                "email": "aicashier@example.com",
                "role": "cashier",
                "password": "password123",
            },
        ).status_code
        == 302
    )
    assert (
        auth_client.post(
            "/settings/team/add",
            data={
                "full_name": "Inventory Staff",
                "username": "aistaff",
                "email": "aistaff@example.com",
                "role": "staff",
                "password": "password123",
            },
        ).status_code
        == 302
    )

    auth_client.post("/ai/recommendations/refresh", data={"horizon": "15"})
    with app.app_context():
        org_a_prod = Product.query.filter_by(sku="TST-001").first()
        org_a_rec = ReorderRecommendation.query.first()
        prod_id = org_a_prod.id
        rec_id = org_a_rec.id

    # Cashier blocked (403)
    cashier_c = app.test_client()
    cashier_c.post("/login", data={"username": "aicashier", "password": "password123"})
    assert cashier_c.get("/ai/").status_code == 403
    assert cashier_c.get("/ai/api/forecast").status_code == 403
    assert cashier_c.get("/ai/api/insights").status_code == 403
    assert cashier_c.post("/ai/recommendations/refresh").status_code == 403
    assert cashier_c.post(f"/ai/recommendations/{rec_id}/create-po").status_code == 403

    # Staff allowed
    staff_c = app.test_client()
    staff_c.post("/login", data={"username": "aistaff", "password": "password123"})
    assert staff_c.get("/ai/").status_code == 200
    assert staff_c.get("/ai/api/forecast").status_code == 200

    # Separate Org B blocked from Org A products & recommendations (403)
    org_b_c = app.test_client()
    org_b_c.post(
        "/register",
        data={
            "full_name": "Org B Owner",
            "business_name": "Org B Store",
            "username": "aiorgb",
            "email": "aiorgb@example.com",
            "password": "password123",
            "confirm_password": "password123",
        },
    )
    assert org_b_c.get(f"/ai/api/forecast?product_id={prod_id}").status_code == 403
    assert org_b_c.post(f"/ai/recommendations/{rec_id}/create-po").status_code == 403
    assert org_b_c.post(f"/ai/recommendations/{rec_id}/dismiss").status_code == 403
