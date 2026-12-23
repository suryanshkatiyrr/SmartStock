from decimal import Decimal

from app.models import Product, User
from app.services import get_dashboard_metrics, get_sales_report_data


def test_reports_calculations_and_exports(auth_client, app):
    with app.app_context():
        owner = User.query.filter_by(username="testadmin").first()
        owner_id = owner.id
        p1 = Product.query.filter_by(user_id=owner_id, sku="TST-001").first()  # cost 20, sell 45, qty 10
        p1_id = p1.id

    sale_resp = auth_client.post(
        "/sales/new",
        json={
            "items": [{"product_id": p1_id, "quantity": 2}],
            "payment_method": "Cash",
        },
    )
    assert sale_resp.status_code == 200

    with app.app_context():
        dash = get_dashboard_metrics(owner_id)
        assert dash["total_products"] == 2
        assert dash["total_stock_qty"] == 10
        assert dash["total_sales"] == 1
        assert dash["total_revenue"] == Decimal("90.00")
        assert dash["low_stock_count"] == 1

        rep = get_sales_report_data(user_id=owner_id, period="daily")
        assert rep["total_orders"] == 1
        assert rep["total_revenue"] == Decimal("90.00")
        assert rep["estimated_profit"] == Decimal("50.00")
        assert rep["total_cost_valuation"] == Decimal("166.00")
        assert len(rep["best_sellers"]) == 1
        assert rep["best_sellers"][0].units_sold == 2

    page_resp = auth_client.get("/reports/?period=daily")
    assert page_resp.status_code == 200
    assert b"Wireless Keyboard" in page_resp.data

    csv_resp = auth_client.get("/reports/export/csv?period=daily")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.mimetype
    assert b"SmartStock Business Report" in csv_resp.data

    xlsx_resp = auth_client.get("/reports/export/excel?period=daily")
    assert xlsx_resp.status_code == 200
    assert "spreadsheetml" in xlsx_resp.mimetype
    assert xlsx_resp.data[:2] == b"PK"
