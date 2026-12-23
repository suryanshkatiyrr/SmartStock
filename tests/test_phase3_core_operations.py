import io
from datetime import date, timedelta
from decimal import Decimal

from app.models import (
    Category,
    Customer,
    CustomerPayment,
    Expense,
    ExpenseCategory,
    OrganizationMember,
    Product,
    ProductBatch,
    Purchase,
    PurchaseReturn,
    Sale,
    SalePayment,
    Supplier,
    SupplierPayment,
    User,
    db,
)
from app.services import get_dashboard_metrics, get_sales_report_data


def _tiny_png_bytes() -> bytes:
    # Minimal valid 1x1 transparent PNG
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def test_advanced_inventory_subcategories_barcode_units_images_batches_and_import_export(auth_client, app):
    with app.app_context():
        parent_cat = Category.query.first()
        parent_id = parent_cat.id

    # Create subcategory
    sub_resp = auth_client.post(
        "/categories/",
        data={"parent_id": parent_id, "name": "Wireless Peripherals", "color": "#10b981"},
        follow_redirects=True,
    )
    assert sub_resp.status_code == 200
    with app.app_context():
        sub_cat = Category.query.filter_by(name="Wireless Peripherals").first()
        assert sub_cat is not None
        assert sub_cat.parent_id == parent_id
        sub_id = sub_cat.id

    # Create product with barcode, unit='kg', batch tracking, and PNG image
    create_resp = auth_client.post(
        "/products/create",
        data={
            "sku": "RICE-5KG",
            "barcode": "8901234567890",
            "name": "Basmati Rice",
            "category_id": sub_id,
            "unit": "kg",
            "purchase_price": "40.00",
            "selling_price": "55.00",
            "quantity": 0,
            "min_stock_level": 5,
            "track_batches": "y",
            "is_active": "y",
            "image": (io.BytesIO(_tiny_png_bytes()), "rice.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert create_resp.status_code == 200

    with app.app_context():
        prod = Product.query.filter_by(sku="RICE-5KG").first()
        assert prod is not None
        assert prod.barcode == "8901234567890"
        assert prod.unit == "kg"
        assert prod.image_filename.endswith(".png")
        prod_id = prod.id
        img_name = prod.image_filename

    # Serve uploaded image cleanly
    img_resp = auth_client.get(f"/products/image/{img_name}")
    assert img_resp.status_code == 200
    assert img_resp.data.startswith(b"\x89PNG")

    # Add two batches with different expiry dates
    soon = (date.today() + timedelta(days=10)).strftime("%Y-%m-%d")
    later = (date.today() + timedelta(days=120)).strftime("%Y-%m-%d")
    auth_client.post(
        f"/products/{prod_id}/batches",
        data={"batch_number": "LOT-EARLY", "expiry_date": soon, "quantity": 4, "cost_price": "40.00"},
    )
    auth_client.post(
        f"/products/{prod_id}/batches",
        data={"batch_number": "LOT-LATER", "expiry_date": later, "quantity": 6, "cost_price": "40.00"},
    )

    with app.app_context():
        assert db.session.get(Product, prod_id).quantity == 10

    # Barcode lookup API
    bc_resp = auth_client.get("/products/api/barcode?code=8901234567890")
    assert bc_resp.status_code == 200
    assert bc_resp.get_json()["product"]["sku"] == "RICE-5KG"

    # Sell 5 kg -> FEFO deducts all 4 from LOT-EARLY and 1 from LOT-LATER
    sale_resp = auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": prod_id, "quantity": 5}], "payment_method": "UPI"},
    )
    assert sale_resp.status_code == 200
    with app.app_context():
        b_early = ProductBatch.query.filter_by(product_id=prod_id, batch_number="LOT-EARLY").first()
        b_later = ProductBatch.query.filter_by(product_id=prod_id, batch_number="LOT-LATER").first()
        assert b_early.quantity == 0
        assert b_later.quantity == 5
        assert db.session.get(Product, prod_id).quantity == 5

    # Bulk CSV import (including formula-like name to verify export neutralization)
    csv_body = (
        "sku,barcode,name,category,unit,purchase_price,selling_price,quantity,min_stock_level\n"
        "IMP-001,111222333444,=MALICIOUS,Groceries,packet,10.00,15.00,20,3\n"
    ).encode("utf-8")
    imp_resp = auth_client.post(
        "/products/import",
        data={"file": (io.BytesIO(csv_body), "catalog.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert imp_resp.status_code == 200
    assert b"1 created" in imp_resp.data

    exp_csv = auth_client.get("/products/export/csv")
    assert exp_csv.status_code == 200
    assert b"'=MALICIOUS" in exp_csv.data

    exp_xlsx = auth_client.get("/products/export/excel")
    assert exp_xlsx.status_code == 200
    assert exp_xlsx.data[:2] == b"PK"


def test_pos_split_payments_tax_udhaar_credit_and_customer_statements(auth_client, app):
    with app.app_context():
        prod = Product.query.filter_by(sku="TST-001").first()  # price 45.00, qty 10
        cust = Customer.query.first()
        cust.credit_limit = Decimal("100.00")
        db.session.commit()
        pid, cid = prod.id, cust.id

    # Walk-in credit sale must be blocked
    anon_credit = auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": pid, "quantity": 1}], "payment_method": "Credit / Udhaar"},
    )
    assert anon_credit.status_code == 400
    assert "registered customer" in anon_credit.get_json()["error"]

    # Over-credit-limit sale must be blocked (3 * 45 = 135 > 100 limit)
    over_credit = auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": pid, "quantity": 3}], "customer_id": cid, "payment_method": "Credit / Udhaar"},
    )
    assert over_credit.status_code == 400
    assert "credit limit" in over_credit.get_json()["error"]

    # Split payment with 10% tax: 2 * 45 = 90 + 10% tax (9) = 99 total. Pay 30 Cash + 29 UPI = 59 paid, 40 due!
    split_resp = auth_client.post(
        "/sales/new",
        json={
            "items": [{"product_id": pid, "quantity": 2}],
            "customer_id": cid,
            "tax_rate": "10.00",
            "payment_method": "Split Payment",
            "payments": [
                {"method": "Cash", "amount": "30.00"},
                {"method": "UPI", "amount": "29.00"},
            ],
        },
    )
    assert split_resp.status_code == 200
    sale_id = split_resp.get_json()["sale_id"]

    with app.app_context():
        sale = db.session.get(Sale, sale_id)
        assert sale.subtotal == Decimal("90.00")
        assert sale.tax_amount == Decimal("9.00")
        assert sale.total_amount == Decimal("99.00")
        assert sale.paid_amount == Decimal("59.00")
        assert sale.due_amount == Decimal("40.00")
        assert sale.payment_status == "Partial"
        assert sale.payment_method == "Split Payment"
        assert SalePayment.query.filter_by(sale_id=sale_id).count() == 2
        assert db.session.get(Customer, cid).outstanding_balance == Decimal("40.00")

    # PDF generation handles split payment & balance due cleanly
    pdf_resp = auth_client.get(f"/invoices/{sale_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.data[:4] == b"%PDF"

    # Record Udhaar payment of 25.00
    pay_resp = auth_client.post(
        f"/customers/{cid}/payments",
        data={"amount": "25.00", "payment_method": "UPI", "reference": "UPI-991", "sale_id": sale_id},
        follow_redirects=True,
    )
    assert pay_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Customer, cid).outstanding_balance == Decimal("15.00")
        assert db.session.get(Sale, sale_id).due_amount == Decimal("15.00")
        assert CustomerPayment.query.filter_by(customer_id=cid).count() == 1

    # Customer statement & CSV export
    stmt_resp = auth_client.get(f"/customers/{cid}/statement")
    assert stmt_resp.status_code == 200
    assert b"UPI-991" in stmt_resp.data
    stmt_csv = auth_client.get(f"/customers/{cid}/statement/csv")
    assert stmt_csv.status_code == 200
    assert b"Customer Statement" in stmt_csv.data


def test_suppliers_purchase_orders_receiving_returns_and_payments(auth_client, app):
    with app.app_context():
        prod = Product.query.filter_by(sku="TST-001").first()  # qty 10
        pid = prod.id

    sup_resp = auth_client.post(
        "/suppliers/create",
        data={
            "name": "Metro Distributors",
            "phone": "9998887776",
            "email": "orders@metrodistributors.com",
            "tax_id": "27AAACM1234F1Z5",
            "opening_balance": "0.00",
        },
        follow_redirects=True,
    )
    assert sup_resp.status_code == 200
    with app.app_context():
        sup = Supplier.query.filter_by(name="Metro Distributors").first()
        assert sup is not None
        sup_id = sup.id

    # Create ORDERED PO (stock must NOT change yet)
    po_resp = auth_client.post(
        "/purchases/new",
        json={
            "supplier_id": sup_id,
            "status": "ORDERED",
            "paid_amount": "50.00",
            "items": [
                {
                    "product_id": pid,
                    "quantity": 10,
                    "unit_cost": "18.00",
                    "batch_number": "SUP-B1",
                    "expiry_date": "2027-06-01",
                }
            ],
        },
    )
    assert po_resp.status_code == 200
    po_id = po_resp.get_json()["purchase_id"]
    with app.app_context():
        assert db.session.get(Product, pid).quantity == 10
        po = db.session.get(Purchase, po_id)
        assert po.status == "ORDERED"
        assert po.due_amount == Decimal("130.00")  # 180 - 50

    # Receive PO -> stock rises 10 -> 20, batch SUP-B1 created
    rec_resp = auth_client.post(f"/purchases/{po_id}/receive", follow_redirects=True)
    assert rec_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Product, pid).quantity == 20
        assert db.session.get(Purchase, po_id).status == "RECEIVED"
        assert ProductBatch.query.filter_by(product_id=pid, batch_number="SUP-B1").first().quantity == 10
        assert db.session.get(Supplier, sup_id).outstanding_balance == Decimal("130.00")
        po_item_id = db.session.get(Purchase, po_id).items[0].id

    # Return 2 defective units to supplier -> stock 20 -> 18, credit 36.00 reduces due 130 -> 94
    ret_resp = auth_client.post(
        f"/purchases/{po_id}/return",
        json={"reason": "Damaged boxes", "items": [{"purchase_item_id": po_item_id, "quantity": 2}]},
    )
    assert ret_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Product, pid).quantity == 18
        assert db.session.get(Purchase, po_id).due_amount == Decimal("94.00")
        assert PurchaseReturn.query.filter_by(purchase_id=po_id).count() == 1

    # Pay remaining 94.00 to supplier
    pay_resp = auth_client.post(
        f"/suppliers/{sup_id}/payments",
        data={"amount": "94.00", "payment_method": "Bank Transfer", "reference": "NEFT-881"},
        follow_redirects=True,
    )
    assert pay_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Supplier, sup_id).outstanding_balance == Decimal("0.00")
        assert SupplierPayment.query.filter_by(supplier_id=sup_id).count() == 1


def test_expenses_and_profit_analytics(auth_client, app):
    # Ensure expenses index creates default categories cleanly
    exp_idx = auth_client.get("/expenses/")
    assert exp_idx.status_code == 200

    with app.app_context():
        owner = User.query.filter_by(username="testadmin").first()
        owner_id = owner.id
        cat = ExpenseCategory.query.first()
        ecat_id = cat.id
        prod = Product.query.filter_by(sku="TST-001").first()  # cost 20, sell 45
        pid = prod.id

    # Sell 2 units -> Revenue 90, COGS 40 => Gross Profit = 50
    assert auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": pid, "quantity": 2}], "payment_method": "Cash"},
    ).status_code == 200

    # Record Expense of 15.00 today => Net Profit = 35.00
    exp_create = auth_client.post(
        "/expenses/create",
        data={
            "expense_category_id": ecat_id,
            "expense_date": date.today().strftime("%Y-%m-%d"),
            "title": "Electricity Bill",
            "amount": "15.00",
            "payment_method": "UPI",
        },
        follow_redirects=True,
    )
    assert exp_create.status_code == 200
    assert b"Electricity Bill" in exp_create.data

    with app.app_context():
        rep = get_sales_report_data(user_id=owner_id, period="daily")
        assert rep["total_revenue"] == Decimal("90.00")
        assert rep["estimated_profit"] == Decimal("50.00")
        assert rep["total_expenses"] == Decimal("15.00")
        assert rep["net_profit"] == Decimal("35.00")

        dash = get_dashboard_metrics(owner_id)
        assert dash["gross_profit"] == Decimal("50.00")
        assert dash["total_expenses"] == Decimal("15.00")
        assert dash["net_profit"] == Decimal("35.00")

    exp_csv = auth_client.get("/expenses/export/csv?period=daily")
    assert exp_csv.status_code == 200
    assert b"Electricity Bill" in exp_csv.data


def test_rbac_team_members_and_cross_organization_isolation(app, auth_client):
    # Owner adds a Cashier and an Accountant in the same organization
    add_cashier = auth_client.post(
        "/settings/team/add",
        data={
            "full_name": "Counter Cashier",
            "username": "cashier1",
            "email": "cashier1@smartstock.io",
            "role": "cashier",
            "password": "cashierpass123",
        },
        follow_redirects=True,
    )
    assert add_cashier.status_code == 200

    add_acc = auth_client.post(
        "/settings/team/add",
        data={
            "full_name": "Chief Accountant",
            "username": "accountant1",
            "email": "acc1@smartstock.io",
            "role": "accountant",
            "password": "accountpass123",
        },
        follow_redirects=True,
    )
    assert add_acc.status_code == 200

    with app.app_context():
        prod_id = Product.query.filter_by(sku="TST-001").first().id

    # Cashier client shares Org A catalog/POS, blocked from Reports, Expenses, Team, Store Settings, Delete
    cashier_client = app.test_client()
    assert cashier_client.post(
        "/login", data={"username": "cashier1", "password": "cashierpass123"}, follow_redirects=True
    ).status_code == 200

    assert cashier_client.get("/sales/new").status_code == 200
    assert cashier_client.get("/products/api/barcode?code=TST-001").status_code == 200
    assert cashier_client.post(
        "/sales/new", json={"items": [{"product_id": prod_id, "quantity": 1}], "payment_method": "Cash"}
    ).status_code == 200

    assert cashier_client.get("/reports/").status_code == 403
    assert cashier_client.get("/expenses/").status_code == 403
    assert cashier_client.get("/purchases/new").status_code == 403
    assert cashier_client.post(f"/products/{prod_id}/delete").status_code == 403
    assert cashier_client.post("/settings/team/add", data={"username": "x"}).status_code == 403
    assert cashier_client.post("/settings/store", data={"business_name": "Hacked"}).status_code == 403

    # Accountant can view Reports & record Expenses, blocked from Team & Product Create
    acc_client = app.test_client()
    assert acc_client.post(
        "/login", data={"username": "accountant1", "password": "accountpass123"}, follow_redirects=True
    ).status_code == 200
    assert acc_client.get("/reports/").status_code == 200
    assert acc_client.get("/expenses/").status_code == 200
    assert acc_client.get("/products/create").status_code == 403
    assert acc_client.post("/settings/team/add", data={"username": "y"}).status_code == 403

    # Owner deactivates Cashier -> Cashier's existing session is immediately revoked
    with app.app_context():
        cashier_member_id = (
            OrganizationMember.query.join(User)
            .filter(User.username == "cashier1")
            .first()
            .id
        )
    assert auth_client.post(f"/settings/team/{cashier_member_id}/toggle").status_code == 302
    assert cashier_client.get("/sales/new", follow_redirects=False).status_code == 302

    # Separate Org B user cannot access Org A resources (cross-tenant 403)
    org_b_client = app.test_client()
    assert org_b_client.post(
        "/register",
        data={
            "full_name": "Org B Owner",
            "business_name": "Org B Retail",
            "username": "orgbowner",
            "email": "orgb@smartstock.io",
            "password": "orgbpassword123",
            "confirm_password": "orgbpassword123",
        },
        follow_redirects=True,
    ).status_code == 200
    assert org_b_client.get(f"/products/{prod_id}/batches").status_code == 403
    assert org_b_client.get("/products/api/barcode?code=TST-001").status_code == 404
