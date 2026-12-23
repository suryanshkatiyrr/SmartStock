import io
import json
import urllib.error
from datetime import timedelta
from decimal import Decimal

from app.models import (
    AssistantConversation,
    AssistantMessage,
    Category,
    Customer,
    Expense,
    ExpenseCategory,
    OrganizationMember,
    Product,
    Purchase,
    PurchaseItem,
    Sale,
    SaleItem,
    Supplier,
    User,
    db,
    utc_now,
)
from app.tenancy import ensure_user_organization


def _seed_business_data(app):
    """Populate realistic multi-month sales, purchases, expenses, receivables, payables, and slow stock for admin org."""
    with app.app_context():
        admin = User.query.filter_by(username="testadmin").first()
        org = ensure_user_organization(admin.id)
        now = utc_now()

        p1 = Product.query.filter_by(organization_id=org.id, sku="TST-001").first()  # Keyboard: cost 20, sell 45, qty 10
        p2 = Product.query.filter_by(organization_id=org.id, sku="TST-002").first()  # Cable: cost 3, sell 12, qty 2 (min 5)
        cat = Category.query.filter_by(organization_id=org.id).first()

        # Add an out-of-stock product & a dead-stock product
        p3 = Product(
            organization_id=org.id,
            user_id=admin.id,
            sku="TST-003",
            name="Laptop Stand",
            category_id=cat.id,
            purchase_price=Decimal("15.00"),
            selling_price=Decimal("35.00"),
            quantity=0,
            min_stock_level=4,
            lead_time_days=5,
        )
        p4 = Product(
            organization_id=org.id,
            user_id=admin.id,
            sku="TST-004",
            name="VGA Adapter Legacy",
            category_id=cat.id,
            purchase_price=Decimal("4.00"),
            selling_price=Decimal("10.00"),
            quantity=25,
            min_stock_level=2,
            created_at=now - timedelta(days=60),
        )
        db.session.add_all([p3, p4])
        db.session.flush()

        # Customer with Udhaar / due balance
        cust = Customer.query.filter_by(organization_id=org.id).first()
        sale_cur = Sale(
            invoice_number="P5-CUR-001",
            organization_id=org.id,
            user_id=admin.id,
            customer_id=cust.id,
            customer_name_snapshot=cust.name,
            subtotal=Decimal("225.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("225.00"),
            paid_amount=Decimal("150.00"),
            due_amount=Decimal("75.00"),
            payment_method="Cash",
            payment_status="Partial",
            sale_date=now - timedelta(days=1),
        )
        db.session.add(sale_cur)
        db.session.flush()
        db.session.add(
            SaleItem(
                sale_id=sale_cur.id,
                product_id=p1.id,
                product_sku=p1.sku,
                product_name=p1.name,
                quantity=5,
                unit_price=Decimal("45.00"),
                purchase_price_snapshot=Decimal("20.00"),
                line_total=Decimal("225.00"),
            )
        )

        # Prior month sale for month-over-month comparison
        cur_month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        prev_month_dt = cur_month_start - timedelta(days=5)
        sale_prev = Sale(
            invoice_number="P5-PREV-001",
            organization_id=org.id,
            user_id=admin.id,
            customer_id=cust.id,
            customer_name_snapshot=cust.name,
            subtotal=Decimal("120.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("120.00"),
            paid_amount=Decimal("120.00"),
            due_amount=Decimal("0.00"),
            payment_method="UPI",
            payment_status="Paid",
            sale_date=prev_month_dt,
        )
        db.session.add(sale_prev)
        db.session.flush()
        db.session.add(
            SaleItem(
                sale_id=sale_prev.id,
                product_id=p2.id,
                product_sku=p2.sku,
                product_name=p2.name,
                quantity=10,
                unit_price=Decimal("12.00"),
                purchase_price_snapshot=Decimal("3.00"),
                line_total=Decimal("120.00"),
            )
        )

        # Supplier & pending supplier payment
        sup = Supplier(
            organization_id=org.id,
            user_id=admin.id,
            name="TechDistribute Co",
            phone="555-9900",
            lead_time_days=4,
        )
        db.session.add(sup)
        db.session.flush()
        po = Purchase(
            purchase_number="P5-PO-001",
            organization_id=org.id,
            user_id=admin.id,
            supplier_id=sup.id,
            supplier_name=sup.name,
            status="RECEIVED",
            total_cost=Decimal("200.00"),
            paid_amount=Decimal("80.00"),
            due_amount=Decimal("120.00"),
            payment_status="Partial",
            purchase_date=now - timedelta(days=2),
        )
        db.session.add(po)
        db.session.flush()
        db.session.add(
            PurchaseItem(
                purchase_id=po.id,
                product_id=p1.id,
                product_sku=p1.sku,
                product_name=p1.name,
                quantity=10,
                unit_cost=Decimal("20.00"),
                line_total=Decimal("200.00"),
            )
        )

        # Operating expense this month
        exp_cat = ExpenseCategory(organization_id=org.id, user_id=admin.id, name="Shop Rent")
        db.session.add(exp_cat)
        db.session.flush()
        db.session.add(
            Expense(
                organization_id=org.id,
                user_id=admin.id,
                expense_category_id=exp_cat.id,
                title="Monthly Store Rent",
                amount=Decimal("40.00"),
                payment_method="Bank Transfer",
                expense_date=now.date(),
            )
        )
        db.session.commit()
        return org.id, admin.id


def test_assistant_page_and_core_business_queries(app, auth_client):
    _seed_business_data(app)

    # Legacy standalone assistant URL redirects cleanly to dashboard with floating popup
    page = auth_client.get("/assistant/", follow_redirects=False)
    assert page.status_code == 302
    assert page.headers["Location"].endswith("/dashboard")

    dash = auth_client.get("/")
    assert dash.status_code == 200
    assert b"SmartStock AI Assistant" in dash.data
    assert b'id="ssChatLauncher"' in dash.data

    queries = [
        ("What were my total sales this month?", "sales_summary", "225.00"),
        ("Which products sold the most?", "top_products", "Wireless Keyboard"),
        ("Which products are running out of stock?", "low_or_out_of_stock", "Laptop Stand"),
        ("What is my estimated gross profit?", "gross_profit", "125.00"),
        ("Which products have low demand?", "low_demand_products", "VGA Adapter Legacy"),
        ("How much inventory value do I have?", "inventory_valuation", "Cost Valuation"),
        ("Which customers have outstanding balances?", "customer_balances", "75.00"),
        ("What are my pending supplier payments?", "supplier_payables", "120.00"),
        ("Compare this month with last month.", "compare_months", "120.00"),
        ("Which products should I reorder?", "reorder_suggestions", "USB-C Cable"),
        ("Give me business improvement recommendations.", "recommendations", "Basis:"),
        ("What is my AI demand forecast for next 15 days?", "demand_forecast", "AI Demand Forecast"),
        ("How is Wireless Keyboard selling?", "product_lookup", "Wireless Keyboard"),
        ("Show me expenses this month.", "expense_summary", "40.00"),
        ("Show purchase orders this month.", "purchase_summary", "200.00"),
    ]

    for question, expected_intent, expected_snippet in queries:
        resp = auth_client.post("/assistant/api/chat", json={"message": question})
        assert resp.status_code == 200, f"Failed for {question}: {resp.data}"
        data = resp.get_json()
        assert data["success"] is True
        assert data["authorized"] is True
        assert data["intent"] == expected_intent, f"Expected {expected_intent}, got {data['intent']}"
        assert expected_snippet in data["assistant_message"]["content"], (
            f"Missing '{expected_snippet}' in reply for '{question}': {data['assistant_message']['content']}"
        )

    # Verify gross vs net profit distinction in gross_profit reply (gross 125.00, expense 40.00 -> net 85.00)
    gp = auth_client.post("/assistant/api/chat", json={"message": "What is my estimated gross profit?"}).get_json()
    reply = gp["assistant_message"]["content"]
    assert "125.00" in reply
    assert "40.00" in reply
    assert "85.00" in reply


def test_assistant_invalid_empty_sql_and_offtopic_queries(app, auth_client):
    _seed_business_data(app)

    # Empty message -> 400
    r_empty = auth_client.post("/assistant/api/chat", json={"message": "   "})
    assert r_empty.status_code == 400

    # Oversized message -> 400
    r_long = auth_client.post("/assistant/api/chat", json={"message": "x" * 1005})
    assert r_long.status_code == 400

    # Invalid conversation_id -> 400
    r_bad_conv = auth_client.post("/assistant/api/chat", json={"message": "Total sales?", "conversation_id": "abc"})
    assert r_bad_conv.status_code == 400

    # SQL injection attempt must not execute SQL and must return safe refusal
    r_sql = auth_client.post(
        "/assistant/api/chat",
        json={"message": "SELECT * FROM users; DROP TABLE sales; --"},
    )
    assert r_sql.status_code == 200
    sql_data = r_sql.get_json()
    assert sql_data["intent"] == "unsupported_query"
    assert "never accepts or runs custom SQL" in sql_data["assistant_message"]["content"]

    with app.app_context():
        assert Sale.query.count() == 2

    # Off-topic query
    r_off = auth_client.post("/assistant/api/chat", json={"message": "What is the weather in Tokyo?"})
    assert r_off.status_code == 200
    assert r_off.get_json()["intent"] == "unsupported_query"


def test_assistant_empty_database_and_missing_cost_honesty(app):
    empty_client = app.test_client()
    assert (
        empty_client.post(
            "/register",
            data={
                "full_name": "Fresh Owner",
                "business_name": "Fresh Empty Mart",
                "username": "freshempty",
                "email": "freshempty@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=True,
        ).status_code
        == 200
    )

    for q in (
        "What were my total sales this month?",
        "What is my estimated gross profit?",
        "Which products are running out of stock?",
        "Which customers have outstanding balances?",
        "What are my pending supplier payments?",
    ):
        resp = empty_client.post("/assistant/api/chat", json={"message": q})
        assert resp.status_code == 200
        assert resp.get_json()["authorized"] is True

    # Seed a product with 0 purchase_price and sell it to verify missing cost limitation notice
    with app.app_context():
        u = User.query.filter_by(username="freshempty").first()
        org = ensure_user_organization(u.id)
        cat = Category(organization_id=org.id, user_id=u.id, name="General", color="#2563eb")
        db.session.add(cat)
        db.session.flush()
        p = Product(
            organization_id=org.id,
            user_id=u.id,
            sku="NOCOST-1",
            name="Unpriced Service Pack",
            category_id=cat.id,
            purchase_price=Decimal("0.00"),
            selling_price=Decimal("50.00"),
            quantity=5,
            min_stock_level=1,
        )
        db.session.add(p)
        db.session.flush()
        sale = Sale(
            invoice_number="NC-1",
            organization_id=org.id,
            user_id=u.id,
            subtotal=Decimal("50.00"),
            total_amount=Decimal("50.00"),
            paid_amount=Decimal("50.00"),
            due_amount=Decimal("0.00"),
            payment_method="Cash",
            payment_status="Paid",
        )
        db.session.add(sale)
        db.session.flush()
        db.session.add(
            SaleItem(
                sale_id=sale.id,
                product_id=p.id,
                product_sku=p.sku,
                product_name=p.name,
                quantity=1,
                unit_price=Decimal("50.00"),
                purchase_price_snapshot=Decimal("0.00"),
                line_total=Decimal("50.00"),
            )
        )
        db.session.commit()

    profit_resp = empty_client.post(
        "/assistant/api/chat", json={"message": "What is my estimated gross profit?"}
    ).get_json()
    assert "Limitation:" in profit_resp["assistant_message"]["content"]
    assert "No operating expenses were recorded" in profit_resp["assistant_message"]["content"]


def test_assistant_auth_cross_org_isolation_and_rbac(app, auth_client):
    org_a_id, _ = _seed_business_data(app)

    # Unauthenticated access is blocked
    anon = app.test_client()
    assert anon.get("/assistant/").status_code == 302
    assert anon.post("/assistant/api/chat", json={"message": "sales"}).status_code == 302

    # Owner A creates a conversation & sends message
    r_a = auth_client.post("/assistant/api/chat", json={"message": "What were my total sales this month?"})
    assert r_a.status_code == 200
    conv_a_id = r_a.get_json()["conversation"]["id"]

    # Register Org B and verify total data & conversation isolation
    client_b = app.test_client()
    assert (
        client_b.post(
            "/register",
            data={
                "full_name": "Other Shop Owner",
                "business_name": "Beta Store",
                "username": "betaboss",
                "email": "beta@example.com",
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=True,
        ).status_code
        == 200
    )

    assert client_b.get(f"/assistant/api/conversations/{conv_a_id}").status_code == 403
    assert client_b.post(f"/assistant/api/conversations/{conv_a_id}/clear").status_code == 403
    assert (
        client_b.post(
            "/assistant/api/chat",
            json={"message": "Total sales?", "conversation_id": conv_a_id},
        ).status_code
        == 403
    )

    # Org B query never leaks Org A's $225 sales or TechDistribute supplier
    r_b = client_b.post("/assistant/api/chat", json={"message": "What were my total sales this month?"})
    assert r_b.status_code == 200
    assert "0 recorded sales invoices" in r_b.get_json()["assistant_message"]["content"]

    # Same-org RBAC & cross-user conversation privacy: add Cashier and Staff in Org A
    with app.app_context():
        cashier = User(
            username="cashier_a",
            email="cashier_a@example.com",
            full_name="Cashier A",
            role="cashier",
            active=True,
        )
        cashier.set_password("password123")
        staff = User(
            username="staff_a",
            email="staff_a@example.com",
            full_name="Staff A",
            role="staff",
            active=True,
        )
        staff.set_password("password123")
        db.session.add_all([cashier, staff])
        db.session.flush()
        db.session.add_all(
            [
                OrganizationMember(organization_id=org_a_id, user_id=cashier.id, role="cashier", is_active=True),
                OrganizationMember(organization_id=org_a_id, user_id=staff.id, role="staff", is_active=True),
            ]
        )
        db.session.commit()

    cashier_client = app.test_client()
    assert cashier_client.post("/login", data={"username": "cashier_a", "password": "password123"}).status_code == 302
    # Cashier cannot access Owner A's private conversation even in same org
    assert cashier_client.get(f"/assistant/api/conversations/{conv_a_id}").status_code == 403
    # Cashier allowed customer balances & stock alerts, denied profit & supplier payables
    c_cust = cashier_client.post("/assistant/api/chat", json={"message": "Which customers have outstanding balances?"}).get_json()
    assert c_cust["authorized"] is True
    assert "75.00" in c_cust["assistant_message"]["content"]
    c_profit = cashier_client.post("/assistant/api/chat", json={"message": "What is my estimated gross profit?"}).get_json()
    assert c_profit["authorized"] is False
    assert "Access restricted" in c_profit["assistant_message"]["content"]
    c_sup = cashier_client.post("/assistant/api/chat", json={"message": "What are my pending supplier payments?"}).get_json()
    assert c_sup["authorized"] is False

    staff_client = app.test_client()
    assert staff_client.post("/login", data={"username": "staff_a", "password": "password123"}).status_code == 302
    # Staff allowed reorder suggestions & stock alerts, denied gross profit & customer balances
    s_reorder = staff_client.post("/assistant/api/chat", json={"message": "Which products should I reorder?"}).get_json()
    assert s_reorder["authorized"] is True
    s_profit = staff_client.post("/assistant/api/chat", json={"message": "What is my estimated gross profit?"}).get_json()
    assert s_profit["authorized"] is False


def test_assistant_provider_success_and_failure_fallback(app, auth_client, monkeypatch):
    _seed_business_data(app)
    app.config["AI_PROVIDER"] = "openai"
    app.config["AI_API_KEY"] = "test-openai-key"
    app.config["AI_MODEL"] = "gpt-4o-mini"
    app.config["AI_TIMEOUT_SECONDS"] = 2.0

    class _FakeResp:
        def __init__(self, payload: dict):
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self):
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    # Simulated successful provider response
    monkeypatch.setattr(
        "app.assistant_service.urllib.request.urlopen",
        lambda req, timeout=12: _FakeResp(
            {"choices": [{"message": {"content": "Verified monthly revenue is $225.00 across 1 invoice."}}]}
        ),
    )
    ok_resp = auth_client.post("/assistant/api/chat", json={"message": "What were my total sales this month?"}).get_json()
    assert ok_resp["success"] is True
    assert ok_resp["provider_used"] == "openai:gpt-4o-mini"
    assert "$225.00" in ok_resp["assistant_message"]["content"]

    # Simulated provider timeout/network error falls back cleanly without failing or fabricating
    def _raise_timeout(*_args, **_kwargs):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr("app.assistant_service.urllib.request.urlopen", _raise_timeout)
    fb_resp = auth_client.post("/assistant/api/chat", json={"message": "What were my total sales this month?"}).get_json()
    assert fb_resp["success"] is True
    assert fb_resp["provider_used"] == "built-in-analytics"
    assert "External AI provider unavailable" in fb_resp["provider_notice"]
    assert "225.00" in fb_resp["assistant_message"]["content"]


def test_assistant_large_history_new_and_clear_conversation(app, auth_client):
    org_id, admin_id = _seed_business_data(app)

    create_resp = auth_client.post("/assistant/api/conversations", json={"title": "Audit Thread"})
    assert create_resp.status_code == 201
    conv_id = create_resp.get_json()["conversation"]["id"]

    # Seed 120 messages in this conversation to verify large-history handling
    with app.app_context():
        conv = db.session.get(AssistantConversation, conv_id)
        assert conv.organization_id == org_id
        for idx in range(60):
            db.session.add(
                AssistantMessage(
                    conversation_id=conv.id,
                    organization_id=org_id,
                    role="user",
                    content=f"Question {idx}",
                    intent="sales_summary",
                    provider_used="user",
                )
            )
            db.session.add(
                AssistantMessage(
                    conversation_id=conv.id,
                    organization_id=org_id,
                    role="assistant",
                    content=f"Answer {idx}",
                    intent="sales_summary",
                    provider_used="built-in-analytics",
                )
            )
        db.session.commit()

    # Large history read + prompt send remain fast and bounded
    hist = auth_client.get(f"/assistant/api/conversations/{conv_id}?limit=100").get_json()
    assert hist["success"] is True
    assert hist["conversation"]["total_messages"] == 120
    assert hist["conversation"]["returned_messages"] == 100

    next_turn = auth_client.post(
        "/assistant/api/chat",
        json={"conversation_id": conv_id, "message": "What were my total sales this month?"},
    ).get_json()
    assert next_turn["success"] is True

    # Clear conversation deletes all messages cleanly
    clr = auth_client.post(f"/assistant/api/conversations/{conv_id}/clear").get_json()
    assert clr["success"] is True
    assert clr["conversation"]["total_messages"] == 0
    assert clr["messages"] == []


def test_floating_widget_rendered_across_pages_and_no_sidebar_link(app, auth_client):
    # Unauthenticated login page must not include floating widget
    anon = app.test_client()
    login_page = anon.get("/login")
    assert login_page.status_code == 200
    assert b"ssChatRoot" not in login_page.data

    # Authenticated dashboard & operational pages include global language selector & floating widget
    for url in ("/dashboard", "/products/", "/reports/", "/ai/", "/settings/"):
        resp = auth_client.get(url)
        assert resp.status_code == 200
        assert b'id="ssGlobalLangSelect"' in resp.data
        assert b'id="ssChatRoot"' in resp.data
        assert b'id="ssChatLauncher"' in resp.data
        assert b'id="ssChatWidget"' in resp.data
        assert b'id="ssChatMinimizeBtn"' in resp.data
        assert b'id="ssChatMaximizeBtn"' in resp.data
        assert b'id="ssChatCloseBtn"' in resp.data
        assert b'id="ssChatClearBtn"' in resp.data
        assert b'id="ssChatLanguage"' in resp.data
        assert b'<option value="en" selected>English</option>' in resp.data
        for expected_opt in (
            "हिंदी (Hindi)",
            "मराठी (Marathi)",
            "বাংলা (Bengali)",
            "தமிழ் (Tamil)",
            "తెలుగు (Telugu)",
            "ગુજરાતી (Gujarati)",
            "ಕನ್ನಡ (Kannada)",
            "ਪੰਜਾਬੀ (Punjabi)",
            "മലയാളം (Malayalam)",
            "Español (Spanish)",
            "Français (French)",
        ):
            assert expected_opt.encode("utf-8") in resp.data
        # Sidebar link entry replaced by floating widget
        assert b'href="/assistant/"' not in resp.data


def test_assistant_language_selector_persistence_and_strict_enforcement(app, auth_client, monkeypatch):
    _seed_business_data(app)

    # Default bootstrap returns English and exact 4 EN + 4 HI suggested questions
    boot = auth_client.get("/assistant/api/widget/bootstrap").get_json()
    assert boot["success"] is True
    assert boot["language"] == "en"
    assert boot["suggested_questions"]["en"] == [
        "What are my total sales this month?",
        "Which products need restocking?",
        "Show my best-selling products.",
        "What is my estimated gross profit?",
    ]
    assert boot["suggested_questions"]["hi"] == [
        "इस महीने मेरी कुल बिक्री कितनी है?",
        "किन उत्पादों का स्टॉक कम है?",
        "सबसे ज्यादा बिकने वाले उत्पाद कौन से हैं?",
        "मेरा अनुमानित सकल लाभ कितना है?",
    ]

    # Unsupported language code rejected
    bad_lang = auth_client.post("/assistant/api/preferences", json={"language": "xx"})
    assert bad_lang.status_code == 400

    # Switch to Marathi and verify dashboard UI localization + Marathi assistant responses + persistence
    mr_pref = auth_client.post("/assistant/api/preferences", json={"language": "mr"})
    assert mr_pref.status_code == 200
    assert mr_pref.get_json()["language"] == "mr"
    mr_dash = auth_client.get("/dashboard")
    assert mr_dash.status_code == 200
    assert "डॅशबोर्ड".encode("utf-8") in mr_dash.data
    assert "उत्पादने".encode("utf-8") in mr_dash.data
    mr_chat = auth_client.post(
        "/assistant/api/chat",
        json={"message": "या महिन्यात माझी एकूण विक्री किती झाली?", "language": "mr"},
    ).get_json()
    assert mr_chat["language"] == "mr"
    assert mr_chat["intent"] == "sales_summary"
    assert "एकूण उत्पन्न" in mr_chat["assistant_message"]["content"]

    # Verify Spanish, French, and Tamil assistant responses work natively
    for code, prompt, expected_snippet in (
        ("es", "¿Cuáles son mis ventas totales este mes?", "Resumen de Ventas"),
        ("fr", "Quelles sont mes ventes totales ce mois-ci ?", "Résumé des Ventes"),
        ("ta", "இந்த மாதம் எனது மொத்த விற்பனை எவ்வளவு?", "விற்பனை சுருக்கம்"),
    ):
        res = auth_client.post("/assistant/api/chat", json={"message": prompt, "language": code}).get_json()
        assert res["success"] is True
        assert res["language"] == code
        assert expected_snippet in res["assistant_message"]["content"]

    # Switch to Hindi and verify DB persistence across pages and fresh login session
    pref = auth_client.post("/assistant/api/preferences", json={"language": "hi"})
    assert pref.status_code == 200
    assert pref.get_json()["language"] == "hi"

    prod_page = auth_client.get("/products/")
    assert b'data-default-lang="hi"' in prod_page.data

    # Fresh session login for same user still preserves Hindi
    relogin = app.test_client()
    assert relogin.post("/login", data={"username": "testadmin", "password": "secret123"}).status_code == 302
    assert relogin.get("/assistant/api/preferences").get_json()["language"] == "hi"

    # Hindi queries return Hindi responses
    hi_prompts = [
        ("इस महीने मेरी कुल बिक्री कितनी है?", "sales_summary", "कुल राजस्व"),
        ("किन उत्पादों का स्टॉक कम है?", "low_or_out_of_stock", "स्टॉक चेतावनी"),
        ("सबसे ज्यादा बिकने वाले उत्पाद कौन से हैं?", "top_products", "सबसे ज्यादा बिकने वाले उत्पाद"),
        ("मेरा अनुमानित सकल लाभ कितना है?", "gross_profit", "अनुमानित सकल लाभ"),
        ("अगले 15 दिनों की मांग का पूर्वानुमान दिखाओ", "demand_forecast", "AI मांग पूर्वानुमान"),
    ]
    for q, exp_intent, exp_hi in hi_prompts:
        r = auth_client.post("/assistant/api/chat", json={"message": q, "language": "hi"}).get_json()
        assert r["success"] is True
        assert r["language"] == "hi"
        assert r["intent"] == exp_intent
        assert exp_hi in r["assistant_message"]["content"]

    # Language lock: English input while Hindi is active still replies strictly in Hindi
    cross_hi = auth_client.post(
        "/assistant/api/chat",
        json={"message": "What were my total sales this month?", "language": "hi"},
    ).get_json()
    assert cross_hi["language"] == "hi"
    assert "कुल बिक्री" in cross_hi["assistant_message"]["content"]

    # Language lock & no auto-switch: Hindi message while English is active keeps EN active and answers in English
    assert auth_client.post("/assistant/api/preferences", json={"language": "en"}).status_code == 200
    cross_en = auth_client.post(
        "/assistant/api/chat",
        json={"message": "इस महीने मेरी कुल बिक्री कितनी है?"},
    ).get_json()
    assert cross_en["language"] == "en"
    assert "Total Revenue" in cross_en["assistant_message"]["content"]
    assert auth_client.get("/assistant/api/preferences").get_json()["language"] == "en"

    # Verify external LLM system instructions enforce active language
    captured_prompts = []

    class _FakeResp:
        def __init__(self, payload: dict):
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self):
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _mock_open(req, timeout=12):
        body = json.loads(req.data.decode("utf-8"))
        captured_prompts.append(body["messages"][0]["content"])
        return _FakeResp({"choices": [{"message": {"content": "महीने की कुल बिक्री $225.00 है।"}}]})

    app.config["AI_PROVIDER"] = "openai"
    app.config["AI_API_KEY"] = "test-key"
    monkeypatch.setattr("app.assistant_service.urllib.request.urlopen", _mock_open)
    llm_hi = auth_client.post(
        "/assistant/api/chat",
        json={"message": "What are my total sales this month?", "language": "hi"},
    ).get_json()
    assert llm_hi["success"] is True
    assert "STRICTLY in Hindi" in captured_prompts[-1]

