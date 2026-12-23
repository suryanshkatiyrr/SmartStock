import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import func

from app.ai_engine import get_ai_intelligence_bundle
from app.models import (
    AssistantConversation,
    AssistantMessage,
    Customer,
    Product,
    Purchase,
    Sale,
    SaleItem,
    Supplier,
    db,
    utc_now,
)
from app.services import get_sales_report_data, get_store_settings
from app.services_phase3 import get_expense_summary
from app.tenancy import has_permission

MAX_PROMPT_LENGTH = 1000
MAX_HISTORY_FOR_LLM = 8

SUGGESTED_QUESTIONS = [
    "What were my total sales this month?",
    "Compare this month with last month.",
    "Which products sold the most?",
    "Which products are running out of stock?",
    "Which products should I reorder?",
    "What is my estimated gross profit?",
    "Which products have low demand?",
    "How much inventory value do I have?",
    "Which customers have outstanding balances?",
    "What are my pending supplier payments?",
    "Give me business improvement recommendations.",
]

INTENT_REQUIRED_PERMISSION: dict[str, str] = {
    "sales_summary": "reports.view",
    "compare_months": "reports.view",
    "top_products": "reports.view",
    "low_or_out_of_stock": "inventory.view",
    "gross_profit": "reports.view",
    "low_demand_products": "ai.view",
    "inventory_valuation": "inventory.view",
    "customer_balances": "customers.view",
    "supplier_payables": "suppliers.view",
    "purchase_summary": "purchases.view",
    "expense_summary": "expenses.view",
    "reorder_suggestions": "ai.view",
    "recommendations": "reports.view",
    "product_lookup": "inventory.view",
    "unsupported_query": "assistant.use",
}

_SQL_PROBE_RE = re.compile(
    r"\b(select\s+.+\s+from|drop\s+table|delete\s+from|insert\s+into|update\s+\w+\s+set|alter\s+table|union\s+select|--|;)\b",
    re.IGNORECASE,
)


def _fmt_money(amount: Decimal | float | int, currency: str) -> str:
    val = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    return f"{currency}{val:,.2f}"


def get_ai_provider_status() -> dict:
    """Return non-sensitive AI provider status for backend/UI display."""
    provider = (current_app.config.get("AI_PROVIDER") or "none").strip().lower()
    timeout = float(current_app.config.get("AI_TIMEOUT_SECONDS") or 12.0)

    if provider == "openai":
        api_key = (
            current_app.config.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        ).strip()
        model = (current_app.config.get("AI_MODEL") or "gpt-4o-mini").strip()
        base_url = (current_app.config.get("AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    elif provider == "gemini":
        api_key = (
            current_app.config.get("AI_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
        ).strip()
        model = (current_app.config.get("AI_MODEL") or "gemini-2.0-flash").strip()
        base_url = (
            current_app.config.get("AI_BASE_URL")
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
    elif provider == "openai_compatible":
        api_key = (current_app.config.get("AI_API_KEY") or "").strip()
        model = (current_app.config.get("AI_MODEL") or "gpt-4o-mini").strip()
        base_url = (current_app.config.get("AI_BASE_URL") or "").rstrip("/")
    else:
        return {
            "configured": False,
            "provider": "none",
            "model": "",
            "base_url": "",
            "timeout_seconds": timeout,
            "message": (
                "No external LLM provider is configured (AI_PROVIDER=none). "
                "SmartStock Assistant is answering directly from verified SQLAlchemy analytics. "
                "To enable external LLM phrasing, set AI_PROVIDER and AI_API_KEY in your environment."
            ),
        }

    if not api_key or (provider == "openai_compatible" and not base_url):
        return {
            "configured": False,
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "timeout_seconds": timeout,
            "message": (
                f"AI_PROVIDER is set to '{provider}', but required API credentials/endpoint are missing. "
                "Set AI_API_KEY (and AI_BASE_URL for custom endpoints) in environment variables."
            ),
        }

    return {
        "configured": True,
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "timeout_seconds": timeout,
        "message": f"Connected to {provider.upper()} ({model}) grounded with live SmartStock data.",
    }


def _detect_period(text: str) -> str:
    q = text.lower()
    if any(k in q for k in ("today", "daily", "this day")):
        return "daily"
    if any(k in q for k in ("this week", "weekly", "last 7 days", "past 7 days", "7 days")):
        return "weekly"
    if any(k in q for k in ("all time", "overall", "ever", "total ever")):
        return "all"
    return "monthly"


def _match_org_product(text: str, org_id: int) -> Product | None:
    """Match a specific product inside org_id by SKU or product name substring."""
    q = text.lower()
    products = (
        Product.query.filter_by(organization_id=org_id, is_active=True)
        .order_by(func.length(Product.name).desc())
        .all()
    )
    for prod in products:
        sku = (prod.sku or "").strip().lower()
        name = (prod.name or "").strip().lower()
        if sku and len(sku) >= 3 and sku in q:
            return prod
        if name and len(name) >= 3 and name in q:
            return prod
    return None


def classify_intent(prompt: str, org_id: int) -> tuple[str, dict]:
    """Deterministically route natural-language prompt to a safe backend query intent."""
    text = (prompt or "").strip()
    q = text.lower()
    period = _detect_period(q)

    if _SQL_PROBE_RE.search(text):
        return "unsupported_query", {"reason": "sql_disallowed"}

    if any(k in q for k in ("compare", "vs last month", "versus last month", "previous month", "last month")):
        if any(k in q for k in ("sale", "revenue", "month", "profit", "growth", "perform", "order")):
            return "compare_months", {"period": "monthly"}

    if any(k in q for k in ("recommend", "improve", "insight", "advice", "suggest action", "what should i do", "highlight")):
        if "reorder" not in q:
            return "recommendations", {"period": period}

    if any(k in q for k in ("reorder", "restock", "replenish", "order more", "what should i buy")):
        return "reorder_suggestions", {"period": period}

    if any(k in q for k in ("low demand", "slow moving", "slow-moving", "dead stock", "not selling", "declining demand", "worst", "least selling", "low performing")):
        return "low_demand_products", {"period": period}

    if any(k in q for k in ("running out", "out of stock", "low stock", "stock alert", "shortage", "empty stock")):
        return "low_or_out_of_stock", {"period": period}

    if any(k in q for k in ("inventory value", "stock value", "valuation", "worth of inventory", "how much stock value")):
        return "inventory_valuation", {"period": period}

    if any(k in q for k in ("customer", "udhaar", "receivable", "owe me", "due from customer", "credit balance")):
        if any(k in q for k in ("balance", "due", "owe", "udhaar", "outstanding", "pending", "credit")):
            return "customer_balances", {"period": period}

    if any(k in q for k in ("supplier", "vendor", "payable", "pending payment", "owe supplier", "pending supplier")):
        return "supplier_payables", {"period": period}

    if any(k in q for k in ("gross profit", "net profit", "profit", "margin", "earnings")):
        return "gross_profit", {"period": period}

    if any(k in q for k in ("expense", "spending", "overhead", "rent", "utility", "cost spent")):
        return "expense_summary", {"period": period}

    if any(k in q for k in ("purchase", "procurement", "po ", "purchase order")):
        return "purchase_summary", {"period": period}

    if any(k in q for k in ("sold the most", "best selling", "best-selling", "top selling", "top product", "most sold", "popular product")):
        return "top_products", {"period": period}

    matched_product = _match_org_product(text, org_id)
    if matched_product and any(
        k in q for k in ("stock", "sell", "sold", "sales", "price", "forecast", "how is", "about", "status", "left")
    ):
        return "product_lookup", {"product_id": matched_product.id}

    if any(k in q for k in ("sale", "sales", "revenue", "turnover", "billing", "invoice", "business summary", "overview")):
        return "sales_summary", {"period": period}

    if matched_product:
        return "product_lookup", {"product_id": matched_product.id}

    if any(k in q for k in ("inventory", "stock")):
        return "inventory_valuation", {"period": period}

    return "unsupported_query", {"reason": "out_of_scope"}


def _build_facts_and_reply(intent: str, params: dict, org_id: int, currency: str) -> dict:
    """Execute strict parameterized backend queries for an authorized intent."""
    now = utc_now()

    if intent == "sales_summary":
        period = params.get("period", "monthly")
        report = get_sales_report_data(org_id=org_id, period=period)
        last7_start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        prev7_start = (now - timedelta(days=13)).replace(hour=0, minute=0, second=0, microsecond=0)
        prev7_end = last7_start - timedelta(microseconds=1)
        last7 = get_sales_report_data(org_id=org_id, period="custom", start_date=last7_start, end_date=now)
        prev7 = get_sales_report_data(org_id=org_id, period="custom", start_date=prev7_start, end_date=prev7_end)

        rev = report["total_revenue"]
        orders = report["total_orders"]
        aov = report["avg_order_value"]
        last7_rev = last7["total_revenue"]
        prev7_rev = prev7["total_revenue"]
        if prev7_rev > 0:
            trend_pct = float(((last7_rev - prev7_rev) / prev7_rev) * Decimal("100"))
            trend_text = f"7-day revenue trend is {trend_pct:+.1f}% ({_fmt_money(last7_rev, currency)} vs {_fmt_money(prev7_rev, currency)} prior 7 days)."
        elif last7_rev > 0:
            trend_text = f"Last 7 days recorded {_fmt_money(last7_rev, currency)} (no sales in prior 7 days)."
        else:
            trend_text = "No sales recorded in the last 14 days for a weekly trend."

        if orders == 0:
            answer = (
                f"For {report['period_label']}, there are 0 recorded sales invoices ({_fmt_money(0, currency)} total revenue).\n"
                f"Once you record sales in POS Billing, sales totals and trends will appear here."
            )
        else:
            pay_bits = ", ".join(
                f"{m}: {_fmt_money(amt, currency)}" for m, amt in report["payment_totals"].items()
            )
            answer = (
                f"{report['period_label']}:\n"
                f"- Total Revenue: {_fmt_money(rev, currency)} across {orders} invoice(s)\n"
                f"- Average Order Value: {_fmt_money(aov, currency)}\n"
                f"- Discounts Given: {_fmt_money(report['total_discounts'], currency)} | Tax Collected: {_fmt_money(report['total_tax'], currency)}\n"
                f"- Payment Breakdown: {pay_bits or 'N/A'}\n"
                f"- Trend: {trend_text}"
            )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "period_label": report["period_label"],
                "total_revenue": float(rev),
                "total_orders": orders,
                "avg_order_value": float(aov),
                "discounts": float(report["total_discounts"]),
                "tax": float(report["total_tax"]),
                "last_7d_revenue": float(last7_rev),
                "prev_7d_revenue": float(prev7_rev),
            },
            "basis": [
                {"label": "Period", "value": report["period_label"]},
                {"label": "Revenue", "value": _fmt_money(rev, currency)},
                {"label": "Invoices", "value": str(orders)},
                {"label": "Avg Order", "value": _fmt_money(aov, currency)},
            ],
        }

    if intent == "compare_months":
        cur_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        prev_end = cur_start - timedelta(microseconds=1)
        prev_start = prev_end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        cur = get_sales_report_data(org_id=org_id, period="custom", start_date=cur_start, end_date=now)
        prev = get_sales_report_data(org_id=org_id, period="custom", start_date=prev_start, end_date=prev_end)

        cur_rev = cur["total_revenue"]
        prev_rev = prev["total_revenue"]
        rev_diff = cur_rev - prev_rev
        if prev_rev > 0:
            rev_pct_str = f"{float((rev_diff / prev_rev) * Decimal('100')):+.1f}%"
        elif cur_rev > 0:
            rev_pct_str = "N/A (no sales recorded last month)"
        else:
            rev_pct_str = "0.0% (no sales in either month)"

        cur_name = now.strftime("%B %Y")
        prev_name = prev_start.strftime("%B %Y")
        answer = (
            f"Month-over-Month Comparison ({cur_name} vs. {prev_name}):\n"
            f"- Revenue: {_fmt_money(cur_rev, currency)} vs. {_fmt_money(prev_rev, currency)} ({_fmt_money(rev_diff, currency)}, {rev_pct_str})\n"
            f"- Invoices: {cur['total_orders']} vs. {prev['total_orders']}\n"
            f"- Estimated Gross Profit: {_fmt_money(cur['estimated_profit'], currency)} vs. {_fmt_money(prev['estimated_profit'], currency)}\n"
            f"- Recorded Expenses: {_fmt_money(cur['total_expenses'], currency)} vs. {_fmt_money(prev['total_expenses'], currency)}\n"
            f"- Estimated Net Profit: {_fmt_money(cur['net_profit'], currency)} vs. {_fmt_money(prev['net_profit'], currency)}"
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "current_month": cur_name,
                "previous_month": prev_name,
                "current_revenue": float(cur_rev),
                "previous_revenue": float(prev_rev),
                "current_orders": cur["total_orders"],
                "previous_orders": prev["total_orders"],
                "current_gross_profit": float(cur["estimated_profit"]),
                "previous_gross_profit": float(prev["estimated_profit"]),
                "current_net_profit": float(cur["net_profit"]),
                "previous_net_profit": float(prev["net_profit"]),
            },
            "basis": [
                {"label": cur_name, "value": _fmt_money(cur_rev, currency)},
                {"label": prev_name, "value": _fmt_money(prev_rev, currency)},
                {"label": "Change", "value": rev_pct_str},
                {"label": "Orders", "value": f"{cur['total_orders']} vs {prev['total_orders']}"},
            ],
        }

    if intent == "top_products":
        period = params.get("period", "monthly")
        report = get_sales_report_data(org_id=org_id, period=period)
        best = report["best_sellers"]
        if not best:
            answer = f"No product sales were recorded in {report['period_label']}."
            basis = [{"label": "Period", "value": report["period_label"]}, {"label": "Sold SKUs", "value": "0"}]
        else:
            lines = [f"Top Selling Products ({report['period_label']}):"]
            for idx, row in enumerate(best[:7], start=1):
                lines.append(
                    f"{idx}. {row.product_name} ({row.product_sku}): {int(row.units_sold or 0)} units | {_fmt_money(row.revenue or 0, currency)}"
                )
            answer = "\n".join(lines)
            basis = [
                {"label": "Period", "value": report["period_label"]},
                {"label": "#1 Product", "value": f"{best[0].product_name} ({int(best[0].units_sold or 0)} units)"},
                {"label": "Top SKUs Listed", "value": str(min(len(best), 7))},
            ]
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "period_label": report["period_label"],
                "top_products": [
                    {
                        "sku": r.product_sku,
                        "name": r.product_name,
                        "units_sold": int(r.units_sold or 0),
                        "revenue": float(r.revenue or 0),
                    }
                    for r in best[:7]
                ],
            },
            "basis": basis,
        }

    if intent == "low_or_out_of_stock":
        products = (
            Product.query.filter_by(organization_id=org_id, is_active=True)
            .order_by(Product.quantity.asc(), Product.name.asc())
            .all()
        )
        out_of_stock = [p for p in products if int(p.quantity) <= 0]
        low_stock = [p for p in products if 0 < int(p.quantity) <= int(p.min_stock_level)]
        if not products:
            answer = "Your catalog currently has no active products."
        elif not out_of_stock and not low_stock:
            answer = f"All {len(products)} active product(s) are above their minimum stock thresholds."
        else:
            lines = [
                f"Stock Alerts across {len(products)} active product(s):",
                f"- Out of Stock: {len(out_of_stock)} | Low Stock (at or below min level): {len(low_stock)}",
            ]
            for p in out_of_stock[:5]:
                lines.append(f"  [OUT] {p.name} ({p.sku}): 0 {p.unit} left (min {p.min_stock_level})")
            for p in low_stock[:7]:
                lines.append(f"  [LOW] {p.name} ({p.sku}): {p.quantity} {p.unit} left (min {p.min_stock_level})")
            answer = "\n".join(lines)
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_active": len(products),
                "out_of_stock": [{"sku": p.sku, "name": p.name, "qty": p.quantity, "min": p.min_stock_level} for p in out_of_stock[:10]],
                "low_stock": [{"sku": p.sku, "name": p.name, "qty": p.quantity, "min": p.min_stock_level} for p in low_stock[:10]],
            },
            "basis": [
                {"label": "Out of Stock", "value": str(len(out_of_stock))},
                {"label": "Low Stock", "value": str(len(low_stock))},
                {"label": "Active SKUs", "value": str(len(products))},
            ],
        }

    if intent == "gross_profit":
        period = params.get("period", "monthly")
        report = get_sales_report_data(org_id=org_id, period=period)
        sales = (
            Sale.query.filter(
                Sale.organization_id == org_id,
                Sale.sale_date >= report["range_start"],
                Sale.sale_date <= report["range_end"],
            ).all()
        )
        missing_cost_items = 0
        cogs = Decimal("0.00")
        for s in sales:
            for item in s.items:
                net_qty = max(0, int(item.quantity) - int(item.returned_quantity or 0))
                if net_qty > 0:
                    unit_cost = Decimal(item.purchase_price_snapshot or 0)
                    if unit_cost <= 0:
                        missing_cost_items += 1
                    cogs += unit_cost * Decimal(net_qty)
        cogs = cogs.quantize(Decimal("0.01"))

        rev = report["total_revenue"]
        tax = report["total_tax"]
        gross = report["estimated_profit"]
        expenses = report["total_expenses"]
        net_profit = report["net_profit"]

        if report["total_orders"] == 0 and expenses == 0:
            answer = (
                f"No sales or expenses were recorded in {report['period_label']}, so Revenue, Gross Profit, and Net Profit are all {_fmt_money(0, currency)}."
            )
        else:
            notes = []
            if missing_cost_items > 0:
                notes.append(
                    f"Limitation: {missing_cost_items} sold line item(s) have a 0.00 purchase cost snapshot, which overstates gross profit."
                )
            if expenses == 0:
                notes.append(
                    "Note: No operating expenses were recorded in this period, so Net Profit equals Gross Profit."
                )
            note_block = ("\n" + "\n".join(notes)) if notes else ""
            answer = (
                f"Financial Profitability Summary ({report['period_label']}):\n"
                f"- Total Sales Revenue: {_fmt_money(rev, currency)} (incl. {_fmt_money(tax, currency)} tax)\n"
                f"- Estimated COGS (Purchase Cost Basis): {_fmt_money(cogs, currency)}\n"
                f"- Estimated Gross Profit (Revenue - Tax - COGS): {_fmt_money(gross, currency)}\n"
                f"- Recorded Operating Expenses: {_fmt_money(expenses, currency)}\n"
                f"- Estimated Net Profit (Gross Profit - Expenses): {_fmt_money(net_profit, currency)}"
                f"{note_block}"
            )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "period_label": report["period_label"],
                "revenue": float(rev),
                "tax": float(tax),
                "cogs": float(cogs),
                "gross_profit": float(gross),
                "expenses": float(expenses),
                "net_profit": float(net_profit),
                "missing_cost_items": missing_cost_items,
            },
            "basis": [
                {"label": "Revenue", "value": _fmt_money(rev, currency)},
                {"label": "Est. Gross Profit", "value": _fmt_money(gross, currency)},
                {"label": "Expenses", "value": _fmt_money(expenses, currency)},
                {"label": "Est. Net Profit", "value": _fmt_money(net_profit, currency)},
            ],
        }

    if intent == "low_demand_products":
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
        insights = bundle["insights"]
        slow = insights["slow_moving"]
        dead = insights["dead_stock"]
        declining = insights["decreasing_demand"]
        if bundle["total_active_products"] == 0:
            answer = "Your catalog has no active products to analyze for demand trends."
        elif not slow and not dead and not declining:
            answer = (
                f"Across {bundle['total_active_products']} active product(s), no products are currently flagged as slow-moving, dead stock, or declining."
            )
        else:
            lines = ["Low-Demand & Slow-Moving Inventory Analysis (15d AI bundle):"]
            if dead:
                lines.append(f"- Dead Stock Candidates ({len(dead)}):")
                for item in dead[:5]:
                    lines.append(f"  * {item['name']} ({item['sku']}): stock {item['current_stock']} — {item['why']}")
            if slow:
                lines.append(f"- Slow-Moving Products ({len(slow)}):")
                for item in slow[:5]:
                    lines.append(f"  * {item['name']} ({item['sku']}): 30d sold {item['sold_30d']} — {item['why']}")
            if declining:
                lines.append(f"- Decreasing Demand ({len(declining)}):")
                for item in declining[:5]:
                    lines.append(f"  * {item['name']} ({item['sku']}): {item['why']}")
            answer = "\n".join(lines)
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "dead_stock": [{"sku": i["sku"], "name": i["name"], "stock": i["current_stock"], "why": i["why"]} for i in dead[:8]],
                "slow_moving": [{"sku": i["sku"], "name": i["name"], "sold_30d": i["sold_30d"], "why": i["why"]} for i in slow[:8]],
                "decreasing_demand": [{"sku": i["sku"], "name": i["name"], "why": i["why"]} for i in declining[:8]],
            },
            "basis": [
                {"label": "Dead Stock", "value": str(len(dead))},
                {"label": "Slow Moving", "value": str(len(slow))},
                {"label": "Declining", "value": str(len(declining))},
            ],
        }

    if intent == "inventory_valuation":
        products = Product.query.filter_by(organization_id=org_id, is_active=True).all()
        total_units = sum(int(p.quantity or 0) for p in products)
        cost_val = sum((p.stock_value for p in products), Decimal("0.00")).quantize(Decimal("0.01"))
        retail_val = sum((p.retail_value for p in products), Decimal("0.00")).quantize(Decimal("0.01"))
        margin = (retail_val - cost_val).quantize(Decimal("0.01"))
        missing_cost = sum(1 for p in products if int(p.quantity or 0) > 0 and Decimal(p.purchase_price or 0) <= 0)
        if not products:
            answer = "Your active catalog is empty, so current inventory valuation is " + _fmt_money(0, currency) + "."
        else:
            note = (
                f"\nNote: {missing_cost} in-stock SKU(s) have a 0.00 purchase price, so cost valuation only reflects priced SKUs."
                if missing_cost > 0
                else ""
            )
            answer = (
                f"Current Inventory Valuation ({len(products)} active SKUs, {total_units} total units):\n"
                f"- Cost Valuation (at Purchase Price): {_fmt_money(cost_val, currency)}\n"
                f"- Potential Retail Valuation (at Selling Price): {_fmt_money(retail_val, currency)}\n"
                f"- Projected Margin on Current Stock: {_fmt_money(margin, currency)}{note}"
            )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "active_skus": len(products),
                "total_units": total_units,
                "cost_valuation": float(cost_val),
                "retail_valuation": float(retail_val),
                "projected_margin": float(margin),
            },
            "basis": [
                {"label": "Cost Value", "value": _fmt_money(cost_val, currency)},
                {"label": "Retail Value", "value": _fmt_money(retail_val, currency)},
                {"label": "Units in Stock", "value": str(total_units)},
            ],
        }

    if intent == "customer_balances":
        customers = Customer.query.filter_by(organization_id=org_id).all()
        with_due = [
            {"id": c.id, "name": c.name, "phone": c.phone, "due": c.outstanding_balance}
            for c in customers
            if c.outstanding_balance > Decimal("0.00")
        ]
        with_due.sort(key=lambda x: x["due"], reverse=True)
        total_due = sum((x["due"] for x in with_due), Decimal("0.00")).quantize(Decimal("0.01"))
        if not customers:
            answer = "No customers are registered in this workspace yet."
        elif not with_due:
            answer = f"All {len(customers)} registered customer(s) have zero outstanding balance ({_fmt_money(0, currency)})."
        else:
            lines = [f"Customer Outstanding Balances / Udhaar ({len(with_due)} customer(s), Total {_fmt_money(total_due, currency)}):"]
            for c in with_due[:8]:
                lines.append(f"- {c['name']} ({c['phone']}): {_fmt_money(c['due'], currency)}")
            answer = "\n".join(lines)
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_customers": len(customers),
                "customers_with_due": len(with_due),
                "total_receivable": float(total_due),
                "top_due": [{"name": c["name"], "due": float(c["due"])} for c in with_due[:8]],
            },
            "basis": [
                {"label": "Total Receivable", "value": _fmt_money(total_due, currency)},
                {"label": "Customers w/ Due", "value": str(len(with_due))},
            ],
        }

    if intent == "supplier_payables":
        suppliers = Supplier.query.filter_by(organization_id=org_id).all()
        with_due = [
            {"id": s.id, "name": s.name, "phone": s.phone, "due": s.outstanding_balance}
            for s in suppliers
            if s.outstanding_balance > Decimal("0.00")
        ]
        with_due.sort(key=lambda x: x["due"], reverse=True)
        total_payable = sum((x["due"] for x in with_due), Decimal("0.00")).quantize(Decimal("0.01"))
        if not suppliers:
            answer = "No suppliers are registered in this workspace yet."
        elif not with_due:
            answer = f"All {len(suppliers)} registered supplier(s) are settled ({_fmt_money(0, currency)} pending)."
        else:
            lines = [f"Pending Supplier Payments ({len(with_due)} supplier(s), Total {_fmt_money(total_payable, currency)}):"]
            for s in with_due[:8]:
                lines.append(f"- {s['name']} ({s['phone']}): {_fmt_money(s['due'], currency)}")
            answer = "\n".join(lines)
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_suppliers": len(suppliers),
                "suppliers_with_due": len(with_due),
                "total_payable": float(total_payable),
                "top_payables": [{"name": s["name"], "due": float(s["due"])} for s in with_due[:8]],
            },
            "basis": [
                {"label": "Total Payable", "value": _fmt_money(total_payable, currency)},
                {"label": "Suppliers w/ Due", "value": str(len(with_due))},
            ],
        }

    if intent == "expense_summary":
        period = params.get("period", "monthly")
        exp = get_expense_summary(org_id, period=period)
        if exp["count"] == 0:
            answer = f"No expenses recorded for {exp['period_label']} ({_fmt_money(0, currency)})."
        else:
            cats = ", ".join(
                f"{c['name']}: {_fmt_money(c['total'], currency)}" for c in exp["by_category"][:5]
            )
            answer = (
                f"{exp['period_label']}:\n"
                f"- Total Expenses: {_fmt_money(exp['total_amount'], currency)} across {exp['count']} entry/entries\n"
                f"- Top Categories: {cats}"
            )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "period_label": exp["period_label"],
                "total_amount": float(exp["total_amount"]),
                "count": exp["count"],
                "by_category": [
                    {"name": c["name"], "total": float(c["total"]), "count": c["count"]}
                    for c in exp["by_category"][:6]
                ],
            },
            "basis": [
                {"label": "Period", "value": exp["period_label"]},
                {"label": "Total Expenses", "value": _fmt_money(exp["total_amount"], currency)},
                {"label": "Entries", "value": str(exp["count"])},
            ],
        }

    if intent == "purchase_summary":
        period = params.get("period", "monthly")
        report = get_sales_report_data(org_id=org_id, period=period)
        purchases = Purchase.query.filter(
            Purchase.organization_id == org_id,
            Purchase.purchase_date >= report["range_start"],
            Purchase.purchase_date <= report["range_end"],
        ).all()
        received = [p for p in purchases if p.status == "RECEIVED"]
        ordered = [p for p in purchases if p.status == "ORDERED"]
        unpaid_total = sum((Decimal(p.due_amount or 0) for p in received), Decimal("0.00")).quantize(Decimal("0.01"))
        answer = (
            f"Purchase Summary ({report['period_label']}):\n"
            f"- Received POs: {len(received)} | Pending Ordered POs: {len(ordered)}\n"
            f"- Net Received Purchase Cost: {_fmt_money(report['total_purchases'], currency)}\n"
            f"- Outstanding Due on Received POs in Period: {_fmt_money(unpaid_total, currency)}"
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "received_count": len(received),
                "ordered_count": len(ordered),
                "total_purchases": float(report["total_purchases"]),
                "unpaid_period_due": float(unpaid_total),
            },
            "basis": [
                {"label": "Received POs", "value": str(len(received))},
                {"label": "Ordered POs", "value": str(len(ordered))},
                {"label": "Net Purchases", "value": _fmt_money(report["total_purchases"], currency)},
            ],
        }

    if intent == "reorder_suggestions":
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
        cands = bundle["reorder_candidates"]
        if bundle["total_active_products"] == 0:
            answer = "Your catalog has no active products to evaluate for reordering."
        elif not cands:
            answer = "No products currently need immediate replenishment based on current stock, incoming POs, lead times, and safety stock."
        else:
            lines = [
                f"Smart Reorder Suggestions ({len(cands)} product(s) flagged; human review required before ordering):"
            ]
            for item in cands[:8]:
                days_txt = f"{item['days_remaining']:.1f}d left" if item["days_remaining"] is not None else "0 stock"
                rec_date = item["recommended_date"].strftime("%Y-%m-%d") if item["recommended_date"] else "Now"
                lines.append(
                    f"- [{item['risk_level']}] {item['name']} ({item['sku']}): Stock {item['current_stock']} | "
                    f"Avg {item['avg_daily_demand']:.2f}/day ({days_txt}) | Suggest +{item['suggested_qty']} by {rec_date}"
                )
            answer = "\n".join(lines)
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "reorder_count": len(cands),
                "items": [
                    {
                        "sku": i["sku"],
                        "name": i["name"],
                        "risk": i["risk_level"],
                        "current_stock": i["current_stock"],
                        "suggested_qty": i["suggested_qty"],
                        "days_remaining": i["days_remaining"],
                        "lead_time_days": i["lead_time_days"],
                        "why": i["reason"],
                    }
                    for i in cands[:8]
                ],
            },
            "basis": [
                {"label": "Reorder Candidates", "value": str(len(cands))},
                {"label": "At-Risk SKUs", "value": str(bundle["health"]["at_risk_count"])},
                {"label": "Health Score", "value": f"{bundle['health']['score']}/100"},
            ],
        }

    if intent == "product_lookup":
        prod_id = params.get("product_id")
        prod = Product.query.filter_by(id=prod_id, organization_id=org_id).first()
        if not prod:
            return {
                "intent": "unsupported_query",
                "answer": "I could not find that product in your organization's active catalog.",
                "facts": {},
                "basis": [],
            }
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15, product_id=prod.id)
        pf = next((p for p in bundle["product_forecasts"] if p["product_id"] == prod.id), None)
        cutoff_30 = now - timedelta(days=30)
        sold_30_rev = (
            db.session.query(func.coalesce(func.sum(SaleItem.line_total), 0))
            .join(Sale, Sale.id == SaleItem.sale_id)
            .filter(Sale.organization_id == org_id, SaleItem.product_id == prod.id, Sale.sale_date >= cutoff_30)
            .scalar()
        )
        fc_15 = pf["forecast_selected"] if pf else 0
        sold_30_units = pf["sold_30d"] if pf else 0
        answer = (
            f"Product Analysis — {prod.name} ({prod.sku}):\n"
            f"- Stock on Hand: {prod.quantity} {prod.unit} (Min level: {prod.min_stock_level}, Status: {prod.stock_status})\n"
            f"- Purchase / Selling Price: {_fmt_money(prod.purchase_price, currency)} / {_fmt_money(prod.selling_price, currency)}\n"
            f"- Last 30 Days Sales: {int(sold_30_units)} units ({_fmt_money(sold_30_rev or 0, currency)} gross item sales)\n"
            f"- 15-Day Predicted Demand: {fc_15:.1f} units (Confidence: {pf['confidence'] if pf else 'Insufficient Data'})"
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "sku": prod.sku,
                "name": prod.name,
                "stock": prod.quantity,
                "sold_30d_units": sold_30_units,
                "sold_30d_revenue": float(sold_30_rev or 0),
                "forecast_15d": fc_15,
            },
            "basis": [
                {"label": "Stock", "value": f"{prod.quantity} {prod.unit}"},
                {"label": "30d Sold", "value": f"{int(sold_30_units)} units"},
                {"label": "15d Forecast", "value": f"{fc_15:.1f} units"},
            ],
        }

    if intent == "recommendations":
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
        insights = bundle["insights"]
        recs: list[dict] = []

        if bundle["reorder_candidates"]:
            top_r = bundle["reorder_candidates"][:3]
            names = ", ".join(f"{r['name']} (+{r['suggested_qty']})" for r in top_r)
            recs.append(
                {
                    "title": f"Reorder {len(bundle['reorder_candidates'])} at-risk SKU(s): {names}",
                    "basis": top_r[0]["reason"],
                }
            )
        if insights["decreasing_demand"]:
            top_d = insights["decreasing_demand"][0]
            recs.append(
                {
                    "title": f"Review pricing or promotions for {top_d['name']} ({top_d['sku']})",
                    "basis": top_d["why"],
                }
            )
        if insights["excess_inventory"]:
            top_e = insights["excess_inventory"][0]
            recs.append(
                {
                    "title": f"Reduce overstock on {top_e['name']} ({top_e['sku']})",
                    "basis": top_e["why"],
                }
            )
        if insights["dead_stock"]:
            top_dead = insights["dead_stock"][0]
            recs.append(
                {
                    "title": f"Clear slow/dead stock on {top_dead['name']} ({top_dead['sku']})",
                    "basis": top_dead["why"],
                }
            )

        last7_start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        prev7_start = (now - timedelta(days=13)).replace(hour=0, minute=0, second=0, microsecond=0)
        prev7_end = last7_start - timedelta(microseconds=1)
        last7 = get_sales_report_data(org_id=org_id, period="custom", start_date=last7_start, end_date=now)
        prev7 = get_sales_report_data(org_id=org_id, period="custom", start_date=prev7_start, end_date=prev7_end)
        if prev7["total_revenue"] > 0:
            chg = float(((last7["total_revenue"] - prev7["total_revenue"]) / prev7["total_revenue"]) * Decimal("100"))
            if abs(chg) >= 20:
                direction = "surge" if chg > 0 else "drop"
                recs.append(
                    {
                        "title": f"Investigate recent {chg:+.1f}% weekly sales {direction}",
                        "basis": f"Last 7 days revenue was {_fmt_money(last7['total_revenue'], currency)} vs {_fmt_money(prev7['total_revenue'], currency)} in the prior 7 days.",
                    }
                )

        if not recs:
            answer = (
                "No urgent inventory or sales anomalies were detected right now. "
                "Continue recording daily sales, purchase costs, and operating expenses so SmartStock can surface actionable recommendations."
            )
        else:
            lines = ["Data-Backed Business Recommendations:"]
            for idx, r in enumerate(recs[:6], start=1):
                lines.append(f"{idx}. {r['title']}\n   Basis: {r['basis']}")
            answer = "\n".join(lines)

        return {
            "intent": intent,
            "answer": answer,
            "facts": {"recommendations": recs[:6]},
            "basis": [
                {"label": "Health Score", "value": f"{bundle['health']['score']}/100"},
                {"label": "Insights Generated", "value": str(len(recs))},
            ],
        }

    # Unsupported / out-of-scope / SQL probe
    if params.get("reason") == "sql_disallowed":
        answer = (
            "For security, SmartStock Assistant never accepts or runs custom SQL queries. "
            "Ask a plain-English business question about your sales, profit, stock alerts, reorders, expenses, or balances."
        )
    else:
        answer = (
            "I can answer questions strictly from your organization's SmartStock business data—such as monthly sales, "
            "month-over-month comparisons, top-selling or low-demand products, stockouts, reorder suggestions, inventory valuation, "
            "gross/net profit, expenses, customer receivables, and pending supplier payments. Try one of the suggested questions below."
        )
    return {"intent": "unsupported_query", "answer": answer, "facts": {}, "basis": []}


def _call_external_llm(
    provider_status: dict,
    question: str,
    structured_result: dict,
    history_messages: list[AssistantMessage],
) -> tuple[str | None, str | None]:
    """
    Optional external LLM phrasing strictly grounded on backend-computed `structured_result`.
    Returns (response_text, error_message). Never fabricates missing data.
    """
    if not provider_status.get("configured"):
        return None, None

    provider = provider_status["provider"]
    model = provider_status["model"]
    base_url = provider_status["base_url"]
    timeout = float(provider_status["timeout_seconds"])

    system_prompt = (
        "You are SmartStock AI Business Assistant. Answer concisely and accurately using ONLY the verified JSON business data provided below. "
        "Never invent numbers, products, or profit figures. Explicitly state any data limitations or missing costs mentioned in the verified summary."
    )
    grounded_context = json.dumps(
        {
            "intent": structured_result["intent"],
            "verified_summary": structured_result["answer"],
            "verified_facts": structured_result["facts"],
        },
        ensure_ascii=False,
    )

    try:
        if provider in {"openai", "openai_compatible"}:
            api_key = (
                current_app.config.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
            ).strip()
            messages = [{"role": "system", "content": system_prompt}]
            for msg in history_messages[-MAX_HISTORY_FOR_LLM:]:
                messages.append({"role": msg.role, "content": msg.content[:600]})
            messages.append(
                {
                    "role": "user",
                    "content": f"User question: {question}\n\nVerified SmartStock Data:\n{grounded_context}",
                }
            )
            payload = json.dumps(
                {"model": model, "messages": messages, "temperature": 0.2, "max_tokens": 450}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/chat/completions",
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = (
                data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
            )
            if not text:
                return None, "External AI provider returned an empty response."
            return text, None

        if provider == "gemini":
            api_key = (
                current_app.config.get("AI_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
            ).strip()
            url = f"{base_url}/models/{model}:generateContent"
            prompt_blob = (
                f"{system_prompt}\n\nUser question: {question}\n\nVerified SmartStock Data:\n{grounded_context}"
            )
            payload = json.dumps(
                {
                    "contents": [{"role": "user", "parts": [{"text": prompt_blob}]}],
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": 450},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            parts = (
                data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            )
            text = "".join(p.get("text", "") for p in parts).strip()
            if not text:
                return None, "Gemini provider returned an empty response."
            return text, None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        return None, f"External AI provider unavailable ({exc.__class__.__name__}). Showing verified local analytics."
    except Exception as exc:
        return None, f"External AI provider error ({exc.__class__.__name__}). Showing verified local analytics."

    return None, None


def get_or_create_conversation(org_id: int, user_id: int, conversation_id: int | None = None) -> AssistantConversation:
    """Fetch an owned conversation strictly scoped to (org_id, user_id), or create one."""
    if conversation_id is not None:
        conv = AssistantConversation.query.filter_by(id=conversation_id).first()
        if not conv or conv.organization_id != org_id or conv.user_id != user_id:
            raise PermissionError("Conversation not found or access denied.")
        return conv

    conv = (
        AssistantConversation.query.filter_by(organization_id=org_id, user_id=user_id)
        .order_by(AssistantConversation.updated_at.desc(), AssistantConversation.id.desc())
        .first()
    )
    if conv:
        return conv

    conv = AssistantConversation(
        organization_id=org_id,
        user_id=user_id,
        title="Business Assistant",
    )
    db.session.add(conv)
    db.session.commit()
    return conv


def create_conversation(org_id: int, user_id: int, title: str = "New Business Chat") -> AssistantConversation:
    conv = AssistantConversation(
        organization_id=org_id,
        user_id=user_id,
        title=(title or "New Business Chat")[:150],
    )
    db.session.add(conv)
    db.session.commit()
    return conv


def clear_conversation_messages(org_id: int, user_id: int, conversation_id: int) -> AssistantConversation:
    conv = get_or_create_conversation(org_id, user_id, conversation_id=conversation_id)
    AssistantMessage.query.filter_by(conversation_id=conv.id, organization_id=org_id).delete()
    conv.title = "New Business Chat"
    conv.updated_at = utc_now()
    db.session.commit()
    return conv


def list_user_conversations(org_id: int, user_id: int, limit: int = 25) -> list[dict]:
    rows = (
        AssistantConversation.query.filter_by(organization_id=org_id, user_id=user_id)
        .order_by(AssistantConversation.updated_at.desc(), AssistantConversation.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": c.id,
            "title": c.title,
            "updated_at": c.updated_at.isoformat() if c.updated_at else "",
            "message_count": AssistantMessage.query.filter_by(conversation_id=c.id).count(),
        }
        for c in rows
    ]


def serialize_conversation_messages(org_id: int, user_id: int, conversation_id: int, limit: int = 100) -> dict:
    conv = get_or_create_conversation(org_id, user_id, conversation_id=conversation_id)
    safe_limit = max(1, min(int(limit or 100), 200))
    total_count = AssistantMessage.query.filter_by(
        conversation_id=conv.id, organization_id=org_id
    ).count()
    recent_desc = (
        AssistantMessage.query.filter_by(conversation_id=conv.id, organization_id=org_id)
        .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
        .limit(safe_limit)
        .all()
    )
    messages = list(reversed(recent_desc))
    serialized = []
    for m in messages:
        try:
            meta = json.loads(m.data_basis_json) if m.data_basis_json else []
        except json.JSONDecodeError:
            meta = []
        serialized.append(
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "intent": m.intent or "",
                "provider_used": m.provider_used or "built-in",
                "basis": meta,
                "created_at": m.created_at.strftime("%Y-%m-%d %H:%M") if m.created_at else "",
            }
        )
    return {
        "conversation": {
            "id": conv.id,
            "title": conv.title,
            "total_messages": total_count,
            "returned_messages": len(serialized),
        },
        "messages": serialized,
    }


def process_assistant_message(
    *,
    org_id: int,
    user_id: int,
    role: str,
    prompt: str,
    conversation_id: int | None = None,
) -> dict:
    """Validate input, enforce per-intent RBAC, run safe analytics, optionally format via LLM, and persist."""
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Please enter a question for the AI Business Assistant.")
    if len(clean_prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(f"Question must be {MAX_PROMPT_LENGTH} characters or fewer.")

    conv = get_or_create_conversation(org_id, user_id, conversation_id=conversation_id)
    store = get_store_settings(user_id=user_id, org_id=org_id)
    currency = (store.currency_symbol if store else None) or current_app.config.get("CURRENCY_SYMBOL", "$")

    intent, params = classify_intent(clean_prompt, org_id)
    required_perm = INTENT_REQUIRED_PERMISSION.get(intent, "assistant.use")
    provider_status = get_ai_provider_status()

    prior_messages_desc = (
        AssistantMessage.query.filter_by(conversation_id=conv.id, organization_id=org_id)
        .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
        .limit(MAX_HISTORY_FOR_LLM)
        .all()
    )
    prior_messages = list(reversed(prior_messages_desc))

    if not has_permission(required_perm, role=role):
        authorized = False
        reply_text = (
            f"Access restricted: your current organization role ({role}) does not include the '{required_perm}' permission "
            f"required to inspect '{intent.replace('_', ' ')}' business data."
        )
        basis = [{"label": "Access Control", "value": f"Requires {required_perm}"}]
        provider_used = "rbac-guard"
        provider_notice = ""
    else:
        authorized = True
        structured = _build_facts_and_reply(intent, params, org_id, currency)
        llm_text, llm_error = _call_external_llm(
            provider_status, clean_prompt, structured, prior_messages
        )
        if llm_text:
            reply_text = llm_text
            provider_used = f"{provider_status['provider']}:{provider_status['model']}"
            provider_notice = ""
        else:
            reply_text = structured["answer"]
            provider_used = "built-in-analytics"
            provider_notice = llm_error or (
                "" if provider_status["configured"] else provider_status["message"]
            )
        basis = structured["basis"]

    user_msg = AssistantMessage(
        conversation_id=conv.id,
        organization_id=org_id,
        role="user",
        content=clean_prompt,
        intent=intent,
        provider_used="user",
    )
    assistant_msg = AssistantMessage(
        conversation_id=conv.id,
        organization_id=org_id,
        role="assistant",
        content=reply_text,
        intent=intent,
        provider_used=provider_used,
        data_basis_json=json.dumps(basis, ensure_ascii=False),
    )
    if conv.title in {"Business Assistant", "New Business Chat"}:
        conv.title = clean_prompt[:75] + ("..." if len(clean_prompt) > 75 else "")
    conv.updated_at = utc_now()
    db.session.add(user_msg)
    db.session.add(assistant_msg)
    db.session.commit()

    return {
        "success": True,
        "authorized": authorized,
        "intent": intent,
        "provider_status": provider_status,
        "provider_used": provider_used,
        "provider_notice": provider_notice,
        "conversation": {
            "id": conv.id,
            "title": conv.title,
        },
        "user_message": {
            "id": user_msg.id,
            "role": "user",
            "content": user_msg.content,
            "created_at": user_msg.created_at.strftime("%Y-%m-%d %H:%M"),
        },
        "assistant_message": {
            "id": assistant_msg.id,
            "role": "assistant",
            "content": assistant_msg.content,
            "intent": intent,
            "provider_used": provider_used,
            "basis": basis,
            "created_at": assistant_msg.created_at.strftime("%Y-%m-%d %H:%M"),
        },
    }
