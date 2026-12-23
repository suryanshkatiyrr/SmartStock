import json
import os
import re
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import func

from app.ai_engine import get_ai_intelligence_bundle
from app.i18n import (
    EXTRA_LANG_LABELS,
    LANGUAGE_MAP,
    SUGGESTED_QUESTIONS_BY_LANG,
    SUPPORTED_LANGUAGES,
    normalize_language,
)
from app.models import (
    AssistantConversation,
    AssistantMessage,
    Customer,
    Product,
    Purchase,
    Sale,
    SaleItem,
    Supplier,
    User,
    db,
    utc_now,
)
from app.services import get_sales_report_data, get_store_settings
from app.services_phase3 import get_expense_summary
from app.tenancy import has_permission

MAX_PROMPT_LENGTH = 1000
MAX_HISTORY_FOR_LLM = 8

# Backward-compatible alias
SUGGESTED_QUESTIONS = SUGGESTED_QUESTIONS_BY_LANG["en"]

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
    "demand_forecast": "ai.view",
    "recommendations": "reports.view",
    "product_lookup": "inventory.view",
    "unsupported_query": "assistant.use",
}

_SQL_PROBE_RE = re.compile(
    r"\b(select\s+.+\s+from|drop\s+table|delete\s+from|insert\s+into|update\s+\w+\s+set|alter\s+table|union\s+select|--|;)\b",
    re.IGNORECASE,
)


def get_user_assistant_language(user_id: int) -> str:
    user = db.session.get(User, user_id)
    if not user:
        return "en"
    return normalize_language(getattr(user, "assistant_language", "en"))


def set_user_assistant_language(user_id: int, language: str) -> str:
    lang = normalize_language(language, strict=True)
    user = db.session.get(User, user_id)
    if not user:
        raise PermissionError("Authenticated user not found.")
    user.assistant_language = lang
    db.session.commit()
    return lang


def _fmt_money(amount: Decimal | float | int, currency: str) -> str:
    val = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
    return f"{currency}{val:,.2f}"


def get_ai_provider_status(language: str = "en") -> dict:
    """Return non-sensitive AI provider status localized in the active language."""
    lang = normalize_language(language)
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
        msg = (
            "बाहरी LLM प्रदाता कॉन्फ़िगर नहीं है (AI_PROVIDER=none)। SmartStock Assistant सीधे सत्यापित डेटाबेस विश्लेषण से उत्तर दे रहा है।"
            if lang == "hi"
            else (
                "No external LLM provider is configured (AI_PROVIDER=none). "
                "SmartStock Assistant is answering directly from verified SQLAlchemy analytics. "
                "To enable external LLM phrasing, set AI_PROVIDER and AI_API_KEY in your environment."
            )
        )
        return {
            "configured": False,
            "provider": "none",
            "model": "",
            "base_url": "",
            "timeout_seconds": timeout,
            "message": msg,
        }

    if not api_key or (provider == "openai_compatible" and not base_url):
        msg = (
            f"AI_PROVIDER '{provider}' सेट है, लेकिन आवश्यक API कुंजी या एंडपॉइंट मौजूद नहीं है।"
            if lang == "hi"
            else (
                f"AI_PROVIDER is set to '{provider}', but required API credentials/endpoint are missing. "
                "Set AI_API_KEY (and AI_BASE_URL for custom endpoints) in environment variables."
            )
        )
        return {
            "configured": False,
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "timeout_seconds": timeout,
            "message": msg,
        }

    msg = (
        f"{provider.upper()} ({model}) लाइव SmartStock डेटा से जुड़ा है।"
        if lang == "hi"
        else f"Connected to {provider.upper()} ({model}) grounded with live SmartStock data."
    )
    return {
        "configured": True,
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "timeout_seconds": timeout,
        "message": msg,
    }


def _detect_period(text: str) -> str:
    q = text.lower()
    if any(k in q for k in ("today", "daily", "this day", "आज", "दैनिक")):
        return "daily"
    if any(k in q for k in ("this week", "weekly", "last 7 days", "past 7 days", "7 days", "सप्ताह", "साप्ताहिक")):
        return "weekly"
    if any(k in q for k in ("all time", "overall", "ever", "total ever", "अब तक", "कुल मिलाकर")):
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
    """Deterministically route English/Hindi natural-language prompt to a safe backend query intent."""
    text = (prompt or "").strip()
    q = text.lower()
    period = _detect_period(q)

    if _SQL_PROBE_RE.search(text):
        return "unsupported_query", {"reason": "sql_disallowed"}

    if any(k in q for k in ("compare", "vs last month", "versus last month", "previous month", "last month", "तुलना", "पिछले महीने", "पिछला महीना")):
        if any(k in q for k in ("sale", "revenue", "month", "profit", "growth", "perform", "order", "बिक्री", "महीने", "लाभ")):
            return "compare_months", {"period": "monthly"}

    if any(k in q for k in ("recommend", "improve", "insight", "advice", "suggest action", "what should i do", "highlight", "सुझाव", "सलाह", "बेहतर")):
        if "reorder" not in q and "रीऑर्डर" not in q:
            return "recommendations", {"period": period}

    if any(k in q for k in ("reorder", "restock", "replenish", "order more", "what should i buy", "रीऑर्डर", "फिर से मंगवा", "पुनः ऑर्डर", "reordenar", "réapprovisionner")):
        return "reorder_suggestions", {"period": period}

    if any(k in q for k in ("forecast", "demand prediction", "predict demand", "future demand", "पूर्वानुमान", "डिमांड फोरकास्ट", "मांग अनुमान", "भविष्य की मांग", "अंदाज", "পূর্বাভাস", "கணிப்பு", "అంచనా", "અંદાજ", "ಮುನ್ಸೂಚನೆ", "ਅੰਦਾਜ਼ਾ", "പ്രവചനം", "pronóstico", "prévision")):
        horizon = 30 if ("30" in q or "month" in q or "महीने" in q or "महिन" in q) else (7 if ("7" in q or "week" in q or "सप्ताह" in q) else 15)
        return "demand_forecast", {"horizon": horizon}

    if any(k in q for k in ("low demand", "slow moving", "slow-moving", "dead stock", "not selling", "declining demand", "worst", "least selling", "low performing", "कम मांग", "धीमी बिक्री", "डेड स्टॉक", "नहीं बिक", "कमी मागणी", "কম চাহিদা", "குறைந்த தேவை", "తక్కువ డిమాండ్", "ઓછી માંગ", "ಕಡಿಮೆ ಬೇಡಿಕೆ", "ਘੱਟ ਮੰਗ", "കുറഞ്ഞ ഡിമാൻഡ്", "baja demanda", "faible demande")):
        return "low_demand_products", {"period": period}

    if any(k in q for k in ("running out", "out of stock", "low stock", "stock alert", "shortage", "empty stock", "स्टॉक कम", "कम स्टॉक", "खत्म", "स्टॉक खत्म", "स्टॉक कमी", "स्टॉक संप", "স্টক কম", "கையிருப்பு குறை", "స్టాక్ తక్కువ", "સ્ટોક ઓછો", "ಸ್ಟಾಕ್ ಕಡಿಮೆ", "ਸਟਾਕ ਘੱਟ", "സ്റ്റോക്ക് കുറവ", "bajo stock", "stock faible", "rupture")):
        return "low_or_out_of_stock", {"period": period}

    if any(k in q for k in ("inventory value", "stock value", "valuation", "worth of inventory", "how much stock value", "इन्वेंटरी मूल्य", "स्टॉक मूल्य", "स्टॉक कीमत", "इन्व्हेंटरी मूल्य", "স্টক মূল্য", "சரக்கு மதிப்பு", "ఇన్వెంటరీ విలువ", "સ્ટોક મૂલ્ય", "ಇನ್ವೆಂಟರಿ ಮೌಲ್ಯ", "ਇਨਵੈਂਟਰੀ ਮੁੱਲ", "ഇൻവെന്ററി മൂല്യം", "valoración", "valorisation")):
        return "inventory_valuation", {"period": period}

    if any(k in q for k in ("customer", "udhaar", "receivable", "owe me", "due from customer", "credit balance", "ग्राहक", "उधार", "থকবাকী", "বকেয়া", "வாடிக்கையாளர்", "కస్టమర్", "ગ્રાહક", "ಗ್ರಾಹಕ", "ਗਾਹਕ", "ഉപഭോക്ത", "clientes", "clients")):
        if any(k in q for k in ("balance", "due", "owe", "udhaar", "outstanding", "pending", "credit", "बकाया", "उधार", "बाकी", "थकबाकी", "বকেয়া", "நிலுவை", "బకాయి", "બાકી", "ಬಾಕಿ", "ਬਕਾਇਆ", "കുടിശ്ശിക", "saldo", "créance")):
            return "customer_balances", {"period": period}

    if any(k in q for k in ("supplier", "vendor", "payable", "pending payment", "owe supplier", "pending supplier", "सप्लायर", "आपूर्तिकर्ता", "देय", "पुरवठादार", "সরবরাহকারী", "சப்ளையர்", "సరఫరాదారు", "સપ્લાયર", "ಪೂರೈಕೆದಾರ", "ਸਪਲਾਇਰ", "വിതരണ", "proveedores", "fournisseurs")):
        return "supplier_payables", {"period": period}

    if any(k in q for k in ("gross profit", "net profit", "profit", "margin", "earnings", "सकल लाभ", "लाभ", "मुनाफा", "शुद्ध लाभ", "नफा", "লাভ", "லாபம்", "లాభం", "નફો", "ಲಾಭ", "ਮੁਨਾਫ਼ਾ", "ലാഭം", "beneficio", "ganancia", "bénéfice")):
        return "gross_profit", {"period": period}

    if any(k in q for k in ("expense", "spending", "overhead", "rent", "utility", "cost spent", "खर्च", "व्यय", "ব্যয়", "செலவு", "ఖర్చు", "ખર્ચ", "ವೆಚ್ಚ", "ਖਰਚ", "ചെലവ്", "gastos", "dépenses")):
        return "expense_summary", {"period": period}

    if any(k in q for k in ("purchase", "procurement", "po ", "purchase order", "खरीद", "परचेज", "खरेदी", "ক্রয়", "கொள்முதல்", "కొనుగో", "ખરીદી", "ಖರೀದಿ", "ਖਰੀਦ", "വാങ്ങൽ", "compras", "achats")):
        return "purchase_summary", {"period": period}

    if any(k in q for k in ("sold the most", "best selling", "best-selling", "top selling", "top product", "most sold", "popular product", "सबसे ज्यादा बिकने", "बेस्ट सेलिंग", "टॉप प्रोडक्ट", "जास्त विकली", "বেশি বিক্রি", "அதிகம் விற்பனை", "అత్యధికంగా అమ్ము", "સૌથી વધુ વેચા", "ಅತಿ ಹೆಚ್ಚು ಮಾರಾಟ", "ਸਭ ਤੋਂ ਵੱਧ ਵਿਕਣ", "ഏറ്റവും കൂടുതൽ വിറ്റ", "más vendidos", "plus vendus")):
        return "top_products", {"period": period}

    matched_product = _match_org_product(text, org_id)
    if matched_product and any(
        k in q for k in ("stock", "sell", "sold", "sales", "price", "forecast", "how is", "about", "status", "left", "बिक्री", "स्टॉक", "विक्री", "অবস্থা", "விற்பனை", "అమ్మకాలు", "વેચાણ", "ಮಾರಾಟ", "ਵਿਕਰੀ", "വിൽപ്പന", "ventas", "ventes")
    ):
        return "product_lookup", {"product_id": matched_product.id}

    if any(k in q for k in ("sale", "sales", "revenue", "turnover", "billing", "invoice", "business summary", "overview", "बिक्री", "राजस्व", "सेल", "विक्री", "একুণ", "বিক্রি", "விற்பனை", "అమ్మకాలు", "વેચાણ", "ಮಾರಾಟ", "ਵਿਕਰੀ", "വിൽപ്പന", "ventas", "ingresos", "ventes")):
        return "sales_summary", {"period": period}

    if matched_product:
        return "product_lookup", {"product_id": matched_product.id}

    if any(k in q for k in ("inventory", "stock", "इन्वेंटरी", "स्टॉक")):
        return "inventory_valuation", {"period": period}

    return "unsupported_query", {"reason": "out_of_scope"}


def _build_facts_and_reply(
    intent: str, params: dict, org_id: int, currency: str, language: str = "en"
) -> dict:
    """Execute strict parameterized backend queries and format strictly in English or Hindi."""
    lang = normalize_language(language)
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
            trend_text = (
                f"पिछले 7 दिनों की बिक्री प्रवृत्ति {trend_pct:+.1f}% है ({_fmt_money(last7_rev, currency)} बनाम पिछले 7 दिन {_fmt_money(prev7_rev, currency)})।"
                if lang == "hi"
                else f"7-day revenue trend is {trend_pct:+.1f}% ({_fmt_money(last7_rev, currency)} vs {_fmt_money(prev7_rev, currency)} prior 7 days)."
            )
        elif last7_rev > 0:
            trend_text = (
                f"पिछले 7 दिनों में {_fmt_money(last7_rev, currency)} की बिक्री दर्ज हुई (उससे पहले 7 दिनों में कोई बिक्री नहीं थी)।"
                if lang == "hi"
                else f"Last 7 days recorded {_fmt_money(last7_rev, currency)} (no sales in prior 7 days)."
            )
        else:
            trend_text = (
                "साप्ताहिक प्रवृत्ति के लिए पिछले 14 दिनों में कोई बिक्री दर्ज नहीं हुई है।"
                if lang == "hi"
                else "No sales recorded in the last 14 days for a weekly trend."
            )

        if orders == 0:
            answer = (
                f"{report['period_label']} में 0 बिक्री चालान दर्ज हैं (कुल राजस्व {_fmt_money(0, currency)})।\n"
                "POS Billing में बिक्री दर्ज करने के बाद यहाँ आंकड़े दिखाई देंगे।"
                if lang == "hi"
                else (
                    f"For {report['period_label']}, there are 0 recorded sales invoices ({_fmt_money(0, currency)} total revenue).\n"
                    "Once you record sales in POS Billing, sales totals and trends will appear here."
                )
            )
        else:
            pay_bits = ", ".join(
                f"{m}: {_fmt_money(amt, currency)}" for m, amt in report["payment_totals"].items()
            )
            if lang == "hi":
                answer = (
                    f"{report['period_label']} की कुल बिक्री:\n"
                    f"- कुल राजस्व: {_fmt_money(rev, currency)} ({orders} चालान/इनवॉइस)\n"
                    f"- औसत ऑर्डर मूल्य: {_fmt_money(aov, currency)}\n"
                    f"- दी गई छूट: {_fmt_money(report['total_discounts'], currency)} | कर (Tax): {_fmt_money(report['total_tax'], currency)}\n"
                    f"- भुगतान विवरण: {pay_bits or 'उपलब्ध नहीं'}\n"
                    f"- बिक्री प्रवृत्ति: {trend_text}"
                )
            else:
                answer = (
                    f"{report['period_label']}:\n"
                    f"- Total Revenue: {_fmt_money(rev, currency)} across {orders} invoice(s)\n"
                    f"- Average Order Value: {_fmt_money(aov, currency)}\n"
                    f"- Discounts Given: {_fmt_money(report['total_discounts'], currency)} | Tax Collected: {_fmt_money(report['total_tax'], currency)}\n"
                    f"- Payment Breakdown: {pay_bits or 'N/A'}\n"
                    f"- Trend: {trend_text}"
                )

        basis = (
            [
                {"label": "अवधि", "value": report["period_label"]},
                {"label": "कुल राजस्व", "value": _fmt_money(rev, currency)},
                {"label": "चालान", "value": str(orders)},
                {"label": "औसत ऑर्डर", "value": _fmt_money(aov, currency)},
            ]
            if lang == "hi"
            else [
                {"label": "Period", "value": report["period_label"]},
                {"label": "Revenue", "value": _fmt_money(rev, currency)},
                {"label": "Invoices", "value": str(orders)},
                {"label": "Avg Order", "value": _fmt_money(aov, currency)},
            ]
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
            "basis": basis,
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
            rev_pct_str = (
                "उपलब्ध नहीं (पिछले महीने कोई बिक्री नहीं थी)"
                if lang == "hi"
                else "N/A (no sales recorded last month)"
            )
        else:
            rev_pct_str = "0.0%"

        cur_name = now.strftime("%B %Y")
        prev_name = prev_start.strftime("%B %Y")
        if lang == "hi":
            answer = (
                f"मासिक तुलना ({cur_name} बनाम {prev_name}):\n"
                f"- कुल बिक्री राजस्व: {_fmt_money(cur_rev, currency)} बनाम {_fmt_money(prev_rev, currency)} (अंतर: {_fmt_money(rev_diff, currency)}, {rev_pct_str})\n"
                f"- चालान संख्या: {cur['total_orders']} बनाम {prev['total_orders']}\n"
                f"- अनुमानित सकल लाभ: {_fmt_money(cur['estimated_profit'], currency)} बनाम {_fmt_money(prev['estimated_profit'], currency)}\n"
                f"- दर्ज खर्च: {_fmt_money(cur['total_expenses'], currency)} बनाम {_fmt_money(prev['total_expenses'], currency)}\n"
                f"- अनुमानित शुद्ध लाभ: {_fmt_money(cur['net_profit'], currency)} बनाम {_fmt_money(prev['net_profit'], currency)}"
            )
            basis = [
                {"label": cur_name, "value": _fmt_money(cur_rev, currency)},
                {"label": prev_name, "value": _fmt_money(prev_rev, currency)},
                {"label": "बदलाव", "value": rev_pct_str},
                {"label": "चालान", "value": f"{cur['total_orders']} बनाम {prev['total_orders']}"},
            ]
        else:
            answer = (
                f"Month-over-Month Comparison ({cur_name} vs. {prev_name}):\n"
                f"- Revenue: {_fmt_money(cur_rev, currency)} vs. {_fmt_money(prev_rev, currency)} ({_fmt_money(rev_diff, currency)}, {rev_pct_str})\n"
                f"- Invoices: {cur['total_orders']} vs. {prev['total_orders']}\n"
                f"- Estimated Gross Profit: {_fmt_money(cur['estimated_profit'], currency)} vs. {_fmt_money(prev['estimated_profit'], currency)}\n"
                f"- Recorded Expenses: {_fmt_money(cur['total_expenses'], currency)} vs. {_fmt_money(prev['total_expenses'], currency)}\n"
                f"- Estimated Net Profit: {_fmt_money(cur['net_profit'], currency)} vs. {_fmt_money(prev['net_profit'], currency)}"
            )
            basis = [
                {"label": cur_name, "value": _fmt_money(cur_rev, currency)},
                {"label": prev_name, "value": _fmt_money(prev_rev, currency)},
                {"label": "Change", "value": rev_pct_str},
                {"label": "Orders", "value": f"{cur['total_orders']} vs {prev['total_orders']}"},
            ]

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
            "basis": basis,
        }

    if intent == "top_products":
        period = params.get("period", "monthly")
        report = get_sales_report_data(org_id=org_id, period=period)
        best = report["best_sellers"]
        if not best:
            answer = (
                f"{report['period_label']} में कोई उत्पाद बिक्री दर्ज नहीं हुई है।"
                if lang == "hi"
                else f"No product sales were recorded in {report['period_label']}."
            )
            basis = (
                [{"label": "अवधि", "value": report["period_label"]}, {"label": "बिक्री उत्पाद", "value": "0"}]
                if lang == "hi"
                else [{"label": "Period", "value": report["period_label"]}, {"label": "Sold SKUs", "value": "0"}]
            )
        else:
            if lang == "hi":
                lines = [f"सबसे ज्यादा बिकने वाले उत्पाद ({report['period_label']}):"]
                for idx, row in enumerate(best[:7], start=1):
                    lines.append(
                        f"{idx}. {row.product_name} ({row.product_sku}): {int(row.units_sold or 0)} यूनिट | {_fmt_money(row.revenue or 0, currency)}"
                    )
                basis = [
                    {"label": "अवधि", "value": report["period_label"]},
                    {"label": "शीर्ष उत्पाद", "value": f"{best[0].product_name} ({int(best[0].units_sold or 0)} यूनिट)"},
                    {"label": "कुल सूचीबद्ध", "value": str(min(len(best), 7))},
                ]
            else:
                lines = [f"Top Selling Products ({report['period_label']}):"]
                for idx, row in enumerate(best[:7], start=1):
                    lines.append(
                        f"{idx}. {row.product_name} ({row.product_sku}): {int(row.units_sold or 0)} units | {_fmt_money(row.revenue or 0, currency)}"
                    )
                basis = [
                    {"label": "Period", "value": report["period_label"]},
                    {"label": "#1 Product", "value": f"{best[0].product_name} ({int(best[0].units_sold or 0)} units)"},
                    {"label": "Top SKUs Listed", "value": str(min(len(best), 7))},
                ]
            answer = "\n".join(lines)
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
            answer = (
                "आपके कैटलॉग में अभी कोई सक्रिय उत्पाद नहीं है।"
                if lang == "hi"
                else "Your catalog currently has no active products."
            )
        elif not out_of_stock and not low_stock:
            answer = (
                f"सभी {len(products)} सक्रिय उत्पाद अपने न्यूनतम स्टॉक स्तर से ऊपर हैं।"
                if lang == "hi"
                else f"All {len(products)} active product(s) are above their minimum stock thresholds."
            )
        else:
            if lang == "hi":
                lines = [
                    f"{len(products)} सक्रिय उत्पादों में स्टॉक चेतावनी:",
                    f"- आउट ऑफ स्टॉक: {len(out_of_stock)} | कम स्टॉक (न्यूनतम स्तर या कम): {len(low_stock)}",
                ]
                for p in out_of_stock[:5]:
                    lines.append(f"  [स्टॉक खत्म] {p.name} ({p.sku}): 0 {p.unit} शेष (न्यूनतम {p.min_stock_level})")
                for p in low_stock[:7]:
                    lines.append(f"  [कम स्टॉक] {p.name} ({p.sku}): {p.quantity} {p.unit} शेष (न्यूनतम {p.min_stock_level})")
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

        basis = (
            [
                {"label": "आउट ऑफ स्टॉक", "value": str(len(out_of_stock))},
                {"label": "कम स्टॉक", "value": str(len(low_stock))},
                {"label": "सक्रिय उत्पाद", "value": str(len(products))},
            ]
            if lang == "hi"
            else [
                {"label": "Out of Stock", "value": str(len(out_of_stock))},
                {"label": "Low Stock", "value": str(len(low_stock))},
                {"label": "Active SKUs", "value": str(len(products))},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_active": len(products),
                "out_of_stock": [{"sku": p.sku, "name": p.name, "qty": p.quantity, "min": p.min_stock_level} for p in out_of_stock[:10]],
                "low_stock": [{"sku": p.sku, "name": p.name, "qty": p.quantity, "min": p.min_stock_level} for p in low_stock[:10]],
            },
            "basis": basis,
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
                f"{report['period_label']} में कोई बिक्री या खर्च दर्ज नहीं है, इसलिए राजस्व, सकल लाभ और शुद्ध लाभ सभी {_fmt_money(0, currency)} हैं।"
                if lang == "hi"
                else f"No sales or expenses were recorded in {report['period_label']}, so Revenue, Gross Profit, and Net Profit are all {_fmt_money(0, currency)}."
            )
        else:
            notes = []
            if missing_cost_items > 0:
                notes.append(
                    f"सीमा (Limitation): {missing_cost_items} बेचे गए आइटम की खरीद लागत 0.00 दर्ज है, जिससे सकल लाभ अधिक दिख सकता है।"
                    if lang == "hi"
                    else f"Limitation: {missing_cost_items} sold line item(s) have a 0.00 purchase cost snapshot, which overstates gross profit."
                )
            if expenses == 0:
                notes.append(
                    "नोट: इस अवधि में कोई परिचालन खर्च दर्ज नहीं हुआ है, इसलिए शुद्ध लाभ और सकल लाभ समान हैं।"
                    if lang == "hi"
                    else "Note: No operating expenses were recorded in this period, so Net Profit equals Gross Profit."
                )
            note_block = ("\n" + "\n".join(notes)) if notes else ""
            if lang == "hi":
                answer = (
                    f"वित्तीय लाभ सारांश ({report['period_label']}):\n"
                    f"- कुल बिक्री राजस्व: {_fmt_money(rev, currency)} (कर {_fmt_money(tax, currency)} सहित)\n"
                    f"- अनुमानित खरीद लागत (COGS): {_fmt_money(cogs, currency)}\n"
                    f"- अनुमानित सकल लाभ (राजस्व - कर - लागत): {_fmt_money(gross, currency)}\n"
                    f"- दर्ज परिचालन खर्च: {_fmt_money(expenses, currency)}\n"
                    f"- अनुमानित शुद्ध लाभ (सकल लाभ - खर्च): {_fmt_money(net_profit, currency)}"
                    f"{note_block}"
                )
            else:
                answer = (
                    f"Financial Profitability Summary ({report['period_label']}):\n"
                    f"- Total Sales Revenue: {_fmt_money(rev, currency)} (incl. {_fmt_money(tax, currency)} tax)\n"
                    f"- Estimated COGS (Purchase Cost Basis): {_fmt_money(cogs, currency)}\n"
                    f"- Estimated Gross Profit (Revenue - Tax - COGS): {_fmt_money(gross, currency)}\n"
                    f"- Recorded Operating Expenses: {_fmt_money(expenses, currency)}\n"
                    f"- Estimated Net Profit (Gross Profit - Expenses): {_fmt_money(net_profit, currency)}"
                    f"{note_block}"
                )

        basis = (
            [
                {"label": "कुल राजस्व", "value": _fmt_money(rev, currency)},
                {"label": "सकल लाभ", "value": _fmt_money(gross, currency)},
                {"label": "खर्च", "value": _fmt_money(expenses, currency)},
                {"label": "शुद्ध लाभ", "value": _fmt_money(net_profit, currency)},
            ]
            if lang == "hi"
            else [
                {"label": "Revenue", "value": _fmt_money(rev, currency)},
                {"label": "Est. Gross Profit", "value": _fmt_money(gross, currency)},
                {"label": "Expenses", "value": _fmt_money(expenses, currency)},
                {"label": "Est. Net Profit", "value": _fmt_money(net_profit, currency)},
            ]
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
            "basis": basis,
        }

    if intent == "low_demand_products":
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
        insights = bundle["insights"]
        slow = insights["slow_moving"]
        dead = insights["dead_stock"]
        declining = insights["decreasing_demand"]
        if bundle["total_active_products"] == 0:
            answer = (
                "मांग विश्लेषण के लिए आपके कैटलॉग में कोई सक्रिय उत्पाद नहीं है।"
                if lang == "hi"
                else "Your catalog has no active products to analyze for demand trends."
            )
        elif not slow and not dead and not declining:
            answer = (
                f"{bundle['total_active_products']} सक्रिय उत्पादों में अभी कोई धीमी बिक्री या डेड स्टॉक उत्पाद नहीं मिला।"
                if lang == "hi"
                else f"Across {bundle['total_active_products']} active product(s), no products are currently flagged as slow-moving, dead stock, or declining."
            )
        else:
            if lang == "hi":
                lines = ["कम मांग और धीमी बिक्री वाले उत्पाद (AI विश्लेषण):"]
                if dead:
                    lines.append(f"- डेड स्टॉक उत्पाद ({len(dead)}):")
                    for item in dead[:5]:
                        lines.append(f"  * {item['name']} ({item['sku']}): स्टॉक {item['current_stock']} यूनिट — {item['why']}")
                if slow:
                    lines.append(f"- धीमी बिक्री वाले उत्पाद ({len(slow)}):")
                    for item in slow[:5]:
                        lines.append(f"  * {item['name']} ({item['sku']}): 30 दिन बिक्री {item['sold_30d']} — {item['why']}")
                if declining:
                    lines.append(f"- घटती मांग वाले उत्पाद ({len(declining)}):")
                    for item in declining[:5]:
                        lines.append(f"  * {item['name']} ({item['sku']}): {item['why']}")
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

        basis = (
            [
                {"label": "डेड स्टॉक", "value": str(len(dead))},
                {"label": "धीमी बिक्री", "value": str(len(slow))},
                {"label": "घटती मांग", "value": str(len(declining))},
            ]
            if lang == "hi"
            else [
                {"label": "Dead Stock", "value": str(len(dead))},
                {"label": "Slow Moving", "value": str(len(slow))},
                {"label": "Declining", "value": str(len(declining))},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "dead_stock": [{"sku": i["sku"], "name": i["name"], "stock": i["current_stock"], "why": i["why"]} for i in dead[:8]],
                "slow_moving": [{"sku": i["sku"], "name": i["name"], "sold_30d": i["sold_30d"], "why": i["why"]} for i in slow[:8]],
                "decreasing_demand": [{"sku": i["sku"], "name": i["name"], "why": i["why"]} for i in declining[:8]],
            },
            "basis": basis,
        }

    if intent == "inventory_valuation":
        products = Product.query.filter_by(organization_id=org_id, is_active=True).all()
        total_units = sum(int(p.quantity or 0) for p in products)
        cost_val = sum((p.stock_value for p in products), Decimal("0.00")).quantize(Decimal("0.01"))
        retail_val = sum((p.retail_value for p in products), Decimal("0.00")).quantize(Decimal("0.01"))
        margin = (retail_val - cost_val).quantize(Decimal("0.01"))
        missing_cost = sum(1 for p in products if int(p.quantity or 0) > 0 and Decimal(p.purchase_price or 0) <= 0)
        if not products:
            answer = (
                f"आपका सक्रिय कैटलॉग खाली है, इसलिए वर्तमान इन्वेंटरी मूल्य {_fmt_money(0, currency)} है।"
                if lang == "hi"
                else "Your active catalog is empty, so current inventory valuation is " + _fmt_money(0, currency) + "."
            )
        else:
            if lang == "hi":
                note = (
                    f"\nनोट: {missing_cost} उत्पादों की खरीद कीमत 0.00 दर्ज है।"
                    if missing_cost > 0
                    else ""
                )
                answer = (
                    f"वर्तमान इन्वेंटरी मूल्य ({len(products)} सक्रिय उत्पाद, {total_units} कुल यूनिट):\n"
                    f"- खरीद लागत मूल्य: {_fmt_money(cost_val, currency)}\n"
                    f"- संभावित विक्रय मूल्य: {_fmt_money(retail_val, currency)}\n"
                    f"- वर्तमान स्टॉक पर अनुमानित मार्जिन: {_fmt_money(margin, currency)}{note}"
                )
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
        basis = (
            [
                {"label": "लागत मूल्य", "value": _fmt_money(cost_val, currency)},
                {"label": "विक्रय मूल्य", "value": _fmt_money(retail_val, currency)},
                {"label": "कुल यूनिट", "value": str(total_units)},
            ]
            if lang == "hi"
            else [
                {"label": "Cost Value", "value": _fmt_money(cost_val, currency)},
                {"label": "Retail Value", "value": _fmt_money(retail_val, currency)},
                {"label": "Units in Stock", "value": str(total_units)},
            ]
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
            "basis": basis,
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
            answer = (
                "इस व्यवसाय में अभी कोई ग्राहक दर्ज नहीं है।"
                if lang == "hi"
                else "No customers are registered in this workspace yet."
            )
        elif not with_due:
            answer = (
                f"सभी {len(customers)} पंजीकृत ग्राहकों का बकाया शून्य ({_fmt_money(0, currency)}) है।"
                if lang == "hi"
                else f"All {len(customers)} registered customer(s) have zero outstanding balance ({_fmt_money(0, currency)})."
            )
        else:
            if lang == "hi":
                lines = [f"ग्राहकों का बकाया / उधार ({len(with_due)} ग्राहक, कुल {_fmt_money(total_due, currency)}):"]
            else:
                lines = [f"Customer Outstanding Balances / Udhaar ({len(with_due)} customer(s), Total {_fmt_money(total_due, currency)}):"]
            for c in with_due[:8]:
                lines.append(f"- {c['name']} ({c['phone']}): {_fmt_money(c['due'], currency)}")
            answer = "\n".join(lines)

        basis = (
            [
                {"label": "कुल बकाया", "value": _fmt_money(total_due, currency)},
                {"label": "बकाया ग्राहक", "value": str(len(with_due))},
            ]
            if lang == "hi"
            else [
                {"label": "Total Receivable", "value": _fmt_money(total_due, currency)},
                {"label": "Customers w/ Due", "value": str(len(with_due))},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_customers": len(customers),
                "customers_with_due": len(with_due),
                "total_receivable": float(total_due),
                "top_due": [{"name": c["name"], "due": float(c["due"])} for c in with_due[:8]],
            },
            "basis": basis,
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
            answer = (
                "इस व्यवसाय में अभी कोई सप्लायर दर्ज नहीं है।"
                if lang == "hi"
                else "No suppliers are registered in this workspace yet."
            )
        elif not with_due:
            answer = (
                f"सभी {len(suppliers)} सप्लायर का भुगतान पूरा है ({_fmt_money(0, currency)} बकाया)।"
                if lang == "hi"
                else f"All {len(suppliers)} registered supplier(s) are settled ({_fmt_money(0, currency)} pending)."
            )
        else:
            if lang == "hi":
                lines = [f"सप्लायर को देय बकाया भुगतान ({len(with_due)} सप्लायर, कुल {_fmt_money(total_payable, currency)}):"]
            else:
                lines = [f"Pending Supplier Payments ({len(with_due)} supplier(s), Total {_fmt_money(total_payable, currency)}):"]
            for s in with_due[:8]:
                lines.append(f"- {s['name']} ({s['phone']}): {_fmt_money(s['due'], currency)}")
            answer = "\n".join(lines)

        basis = (
            [
                {"label": "कुल देय राशि", "value": _fmt_money(total_payable, currency)},
                {"label": "देय सप्लायर", "value": str(len(with_due))},
            ]
            if lang == "hi"
            else [
                {"label": "Total Payable", "value": _fmt_money(total_payable, currency)},
                {"label": "Suppliers w/ Due", "value": str(len(with_due))},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "total_suppliers": len(suppliers),
                "suppliers_with_due": len(with_due),
                "total_payable": float(total_payable),
                "top_payables": [{"name": s["name"], "due": float(s["due"])} for s in with_due[:8]],
            },
            "basis": basis,
        }

    if intent == "expense_summary":
        period = params.get("period", "monthly")
        exp = get_expense_summary(org_id, period=period)
        if exp["count"] == 0:
            answer = (
                f"{exp['period_label']} के लिए कोई खर्च दर्ज नहीं है ({_fmt_money(0, currency)})।"
                if lang == "hi"
                else f"No expenses recorded for {exp['period_label']} ({_fmt_money(0, currency)})."
            )
        else:
            cats = ", ".join(
                f"{c['name']}: {_fmt_money(c['total'], currency)}" for c in exp["by_category"][:5]
            )
            if lang == "hi":
                answer = (
                    f"{exp['period_label']}:\n"
                    f"- कुल खर्च: {_fmt_money(exp['total_amount'], currency)} ({exp['count']} प्रविष्टियाँ)\n"
                    f"- मुख्य श्रेणियाँ: {cats}"
                )
            else:
                answer = (
                    f"{exp['period_label']}:\n"
                    f"- Total Expenses: {_fmt_money(exp['total_amount'], currency)} across {exp['count']} entry/entries\n"
                    f"- Top Categories: {cats}"
                )
        basis = (
            [
                {"label": "अवधि", "value": exp["period_label"]},
                {"label": "कुल खर्च", "value": _fmt_money(exp["total_amount"], currency)},
                {"label": "प्रविष्टियाँ", "value": str(exp["count"])},
            ]
            if lang == "hi"
            else [
                {"label": "Period", "value": exp["period_label"]},
                {"label": "Total Expenses", "value": _fmt_money(exp["total_amount"], currency)},
                {"label": "Entries", "value": str(exp["count"])},
            ]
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
            "basis": basis,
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
        if lang == "hi":
            answer = (
                f"खरीद सारांश ({report['period_label']}):\n"
                f"- प्राप्त ऑर्डर (Received POs): {len(received)} | लंबित ऑर्डर: {len(ordered)}\n"
                f"- कुल प्राप्त खरीद लागत: {_fmt_money(report['total_purchases'], currency)}\n"
                f"- इस अवधि के प्राप्त POs पर बकाया राशि: {_fmt_money(unpaid_total, currency)}"
            )
            basis = [
                {"label": "प्राप्त PO", "value": str(len(received))},
                {"label": "लंबित PO", "value": str(len(ordered))},
                {"label": "शुद्ध खरीद", "value": _fmt_money(report["total_purchases"], currency)},
            ]
        else:
            answer = (
                f"Purchase Summary ({report['period_label']}):\n"
                f"- Received POs: {len(received)} | Pending Ordered POs: {len(ordered)}\n"
                f"- Net Received Purchase Cost: {_fmt_money(report['total_purchases'], currency)}\n"
                f"- Outstanding Due on Received POs in Period: {_fmt_money(unpaid_total, currency)}"
            )
            basis = [
                {"label": "Received POs", "value": str(len(received))},
                {"label": "Ordered POs", "value": str(len(ordered))},
                {"label": "Net Purchases", "value": _fmt_money(report["total_purchases"], currency)},
            ]
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "received_count": len(received),
                "ordered_count": len(ordered),
                "total_purchases": float(report["total_purchases"]),
                "unpaid_period_due": float(unpaid_total),
            },
            "basis": basis,
        }

    if intent == "demand_forecast":
        horizon = int(params.get("horizon") or 15)
        if horizon not in {7, 15, 30}:
            horizon = 15
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=horizon)
        fc_meta = bundle["selected_series"]["forecast_meta"]
        total_pred = bundle["predicted_total_units"]
        top_fc = [p for p in bundle["product_forecasts"] if p["forecast_selected"] > 0][:6]
        if bundle["total_active_products"] == 0:
            answer = (
                "मांग पूर्वानुमान के लिए आपके कैटलॉग में कोई सक्रिय उत्पाद नहीं है।"
                if lang == "hi"
                else "Your catalog currently has no active products for demand forecasting."
            )
        else:
            if lang == "hi":
                lines = [
                    f"AI मांग पूर्वानुमान (अगले {horizon} दिन):",
                    f"- कुल अनुमानित मांग: {total_pred:.1f} यूनिट ({bundle['total_active_products']} सक्रिय उत्पाद)",
                    f"- मॉडल और विश्वसनीयता: {fc_meta['method_label']} ({fc_meta['confidence']})",
                ]
                if top_fc:
                    lines.append("- शीर्ष अनुमानित उत्पाद:")
                    for item in top_fc[:5]:
                        lines.append(
                            f"  * {item['name']} ({item['sku']}): अनुमान {item['forecast_selected']:.1f} यूनिट | वर्तमान स्टॉक {item['current_stock']}"
                        )
                else:
                    lines.append("- ऐतिहासिक बिक्री अभी सीमित है, इसलिए उत्पाद-वार मांग शून्य या कम दिख रही है।")
                if not fc_meta.get("is_reliable"):
                    lines.append(f"नोट: {fc_meta['reliability_note']}")
            else:
                lines = [
                    f"AI Demand Forecast (Next {horizon} Days):",
                    f"- Total Predicted Demand: {total_pred:.1f} units across {bundle['total_active_products']} active product(s)",
                    f"- Model & Confidence: {fc_meta['method_label']} ({fc_meta['confidence']})",
                ]
                if top_fc:
                    lines.append("- Top Forecasted Products:")
                    for item in top_fc[:5]:
                        lines.append(
                            f"  * {item['name']} ({item['sku']}): predicted {item['forecast_selected']:.1f} units | current stock {item['current_stock']}"
                        )
                else:
                    lines.append("- Historical sales are still sparse, so product-level forecasts are near 0.")
                if not fc_meta.get("is_reliable"):
                    lines.append(f"Note: {fc_meta['reliability_note']}")
            answer = "\n".join(lines)

        basis = (
            [
                {"label": "अवधि", "value": f"{horizon} दिन"},
                {"label": "अनुमानित मांग", "value": f"{total_pred:.1f} यूनिट"},
                {"label": "विश्वसनीयता", "value": fc_meta["confidence"]},
            ]
            if lang == "hi"
            else [
                {"label": "Horizon", "value": f"{horizon} days"},
                {"label": "Predicted Units", "value": f"{total_pred:.1f}"},
                {"label": "Confidence", "value": fc_meta["confidence"]},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {
                "horizon_days": horizon,
                "predicted_total_units": total_pred,
                "confidence": fc_meta["confidence"],
                "method": fc_meta["method_label"],
                "top_forecasts": [
                    {"sku": p["sku"], "name": p["name"], "predicted": p["forecast_selected"], "stock": p["current_stock"]}
                    for p in top_fc[:6]
                ],
            },
            "basis": basis,
        }

    if intent == "reorder_suggestions":
        bundle = get_ai_intelligence_bundle(org_id, horizon_days=15)
        cands = bundle["reorder_candidates"]
        if bundle["total_active_products"] == 0:
            answer = (
                "रीऑर्डर जांचने के लिए आपके कैटलॉग में कोई सक्रिय उत्पाद नहीं है।"
                if lang == "hi"
                else "Your catalog has no active products to evaluate for reordering."
            )
        elif not cands:
            answer = (
                "वर्तमान स्टॉक, आने वाले ऑर्डर और सुरक्षा स्टॉक के आधार पर अभी किसी उत्पाद को तुरंत रीऑर्डर करने की आवश्यकता नहीं है।"
                if lang == "hi"
                else "No products currently need immediate replenishment based on current stock, incoming POs, lead times, and safety stock."
            )
        else:
            if lang == "hi":
                lines = [
                    f"स्मार्ट रीऑर्डर सुझाव ({len(cands)} उत्पाद चिह्नित; ऑर्डर करने से पहले समीक्षा आवश्यक):"
                ]
                for item in cands[:8]:
                    days_txt = f"{item['days_remaining']:.1f} दिन शेष" if item["days_remaining"] is not None else "0 स्टॉक"
                    rec_date = item["recommended_date"].strftime("%Y-%m-%d") if item["recommended_date"] else "अभी"
                    lines.append(
                        f"- [{item['risk_level']}] {item['name']} ({item['sku']}): स्टॉक {item['current_stock']} | "
                        f"औसत मांग {item['avg_daily_demand']:.2f}/दिन ({days_txt}) | सुझाव +{item['suggested_qty']} ({rec_date} तक)"
                    )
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
        basis = (
            [
                {"label": "रीऑर्डर उत्पाद", "value": str(len(cands))},
                {"label": "जोखिम वाले SKU", "value": str(bundle["health"]["at_risk_count"])},
                {"label": "स्वास्थ्य स्कोर", "value": f"{bundle['health']['score']}/100"},
            ]
            if lang == "hi"
            else [
                {"label": "Reorder Candidates", "value": str(len(cands))},
                {"label": "At-Risk SKUs", "value": str(bundle["health"]["at_risk_count"])},
                {"label": "Health Score", "value": f"{bundle['health']['score']}/100"},
            ]
        )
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
            "basis": basis,
        }

    if intent == "product_lookup":
        prod_id = params.get("product_id")
        prod = Product.query.filter_by(id=prod_id, organization_id=org_id).first()
        if not prod:
            return {
                "intent": "unsupported_query",
                "answer": (
                    "यह उत्पाद आपके संगठन के सक्रिय कैटलॉग में नहीं मिला।"
                    if lang == "hi"
                    else "I could not find that product in your organization's active catalog."
                ),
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
        if lang == "hi":
            answer = (
                f"उत्पाद विश्लेषण — {prod.name} ({prod.sku}):\n"
                f"- उपलब्ध स्टॉक: {prod.quantity} {prod.unit} (न्यूनतम स्तर: {prod.min_stock_level}, स्थिति: {prod.stock_status})\n"
                f"- खरीद / विक्रय मूल्य: {_fmt_money(prod.purchase_price, currency)} / {_fmt_money(prod.selling_price, currency)}\n"
                f"- पिछले 30 दिनों की बिक्री: {int(sold_30_units)} यूनिट ({_fmt_money(sold_30_rev or 0, currency)})\n"
                f"- अगले 15 दिनों की अनुमानित मांग: {fc_15:.1f} यूनिट"
            )
            basis = [
                {"label": "स्टॉक", "value": f"{prod.quantity} {prod.unit}"},
                {"label": "30 दिन बिक्री", "value": f"{int(sold_30_units)} यूनिट"},
                {"label": "15 दिन अनुमान", "value": f"{fc_15:.1f} यूनिट"},
            ]
        else:
            answer = (
                f"Product Analysis — {prod.name} ({prod.sku}):\n"
                f"- Stock on Hand: {prod.quantity} {prod.unit} (Min level: {prod.min_stock_level}, Status: {prod.stock_status})\n"
                f"- Purchase / Selling Price: {_fmt_money(prod.purchase_price, currency)} / {_fmt_money(prod.selling_price, currency)}\n"
                f"- Last 30 Days Sales: {int(sold_30_units)} units ({_fmt_money(sold_30_rev or 0, currency)} gross item sales)\n"
                f"- 15-Day Predicted Demand: {fc_15:.1f} units (Confidence: {pf['confidence'] if pf else 'Insufficient Data'})"
            )
            basis = [
                {"label": "Stock", "value": f"{prod.quantity} {prod.unit}"},
                {"label": "30d Sold", "value": f"{int(sold_30_units)} units"},
                {"label": "15d Forecast", "value": f"{fc_15:.1f} units"},
            ]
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
            "basis": basis,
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
                    "title": (
                        f"{len(bundle['reorder_candidates'])} जोखिम वाले उत्पादों को रीऑर्डर करें: {names}"
                        if lang == "hi"
                        else f"Reorder {len(bundle['reorder_candidates'])} at-risk SKU(s): {names}"
                    ),
                    "basis": top_r[0]["reason"],
                }
            )
        if insights["decreasing_demand"]:
            top_d = insights["decreasing_demand"][0]
            recs.append(
                {
                    "title": (
                        f"{top_d['name']} ({top_d['sku']}) की कीमत या प्रमोशन की समीक्षा करें"
                        if lang == "hi"
                        else f"Review pricing or promotions for {top_d['name']} ({top_d['sku']})"
                    ),
                    "basis": top_d["why"],
                }
            )
        if insights["excess_inventory"]:
            top_e = insights["excess_inventory"][0]
            recs.append(
                {
                    "title": (
                        f"{top_e['name']} ({top_e['sku']}) पर अतिरिक्त स्टॉक कम करें"
                        if lang == "hi"
                        else f"Reduce overstock on {top_e['name']} ({top_e['sku']})"
                    ),
                    "basis": top_e["why"],
                }
            )
        if insights["dead_stock"]:
            top_dead = insights["dead_stock"][0]
            recs.append(
                {
                    "title": (
                        f"{top_dead['name']} ({top_dead['sku']}) का डेड स्टॉक क्लियर करें"
                        if lang == "hi"
                        else f"Clear slow/dead stock on {top_dead['name']} ({top_dead['sku']})"
                    ),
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
                if lang == "hi":
                    dir_hi = "वृद्धि" if chg > 0 else "गिरावट"
                    recs.append(
                        {
                            "title": f"साप्ताहिक बिक्री में {chg:+.1f}% की {dir_hi} की जांच करें",
                            "basis": f"पिछले 7 दिन का राजस्व {_fmt_money(last7['total_revenue'], currency)} बनाम उससे पहले 7 दिन {_fmt_money(prev7['total_revenue'], currency)} था।",
                        }
                    )
                else:
                    direction = "surge" if chg > 0 else "drop"
                    recs.append(
                        {
                            "title": f"Investigate recent {chg:+.1f}% weekly sales {direction}",
                            "basis": f"Last 7 days revenue was {_fmt_money(last7['total_revenue'], currency)} vs {_fmt_money(prev7['total_revenue'], currency)} in the prior 7 days.",
                        }
                    )

        if not recs:
            answer = (
                "अभी कोई तत्काल इन्वेंटरी या बिक्री समस्या नहीं मिली है। बेहतर सुझावों के लिए दैनिक बिक्री, खरीद और खर्च दर्ज करते रहें।"
                if lang == "hi"
                else (
                    "No urgent inventory or sales anomalies were detected right now. "
                    "Continue recording daily sales, purchase costs, and operating expenses so SmartStock can surface actionable recommendations."
                )
            )
        else:
            header = "डेटा-आधारित व्यावसायिक सुझाव:" if lang == "hi" else "Data-Backed Business Recommendations:"
            basis_lbl = "आधार" if lang == "hi" else "Basis"
            lines = [header]
            for idx, r in enumerate(recs[:6], start=1):
                lines.append(f"{idx}. {r['title']}\n   {basis_lbl}: {r['basis']}")
            answer = "\n".join(lines)

        basis = (
            [
                {"label": "स्वास्थ्य स्कोर", "value": f"{bundle['health']['score']}/100"},
                {"label": "कुल सुझाव", "value": str(len(recs))},
            ]
            if lang == "hi"
            else [
                {"label": "Health Score", "value": f"{bundle['health']['score']}/100"},
                {"label": "Insights Generated", "value": str(len(recs))},
            ]
        )
        return {
            "intent": intent,
            "answer": answer,
            "facts": {"recommendations": recs[:6]},
            "basis": basis,
        }

    # Unsupported / out-of-scope / SQL probe
    if params.get("reason") == "sql_disallowed":
        answer = (
            "सुरक्षा के कारण SmartStock Assistant कभी भी कस्टम SQL क्वेरी स्वीकार या निष्पादित नहीं करता है। कृपया अपने व्यवसाय से जुड़ा सामान्य प्रश्न पूछें।"
            if lang == "hi"
            else (
                "For security, SmartStock Assistant never accepts or runs custom SQL queries. "
                "Ask a plain-English business question about your sales, profit, stock alerts, reorders, expenses, or balances."
            )
        )
    else:
        answer = (
            "मैं केवल आपके SmartStock व्यवसाय डेटा से जुड़े सवालों के उत्तर दे सकता हूँ—जैसे मासिक बिक्री, कम स्टॉक, रीऑर्डर सुझाव, सकल/शुद्ध लाभ, ग्राहक उधार और सप्लायर भुगतान।"
            if lang == "hi"
            else (
                "I can answer questions strictly from your organization's SmartStock business data—such as monthly sales, "
                "month-over-month comparisons, top-selling or low-demand products, stockouts, reorder suggestions, inventory valuation, "
                "gross/net profit, expenses, customer receivables, and pending supplier payments. Try one of the suggested questions below."
            )
        )
    return {"intent": "unsupported_query", "answer": answer, "facts": {}, "basis": []}


def _format_extra_language_result(result: dict, currency: str, lang: str) -> dict:
    """Translate structured business facts into any extra supported language cleanly."""
    labels = EXTRA_LANG_LABELS.get(lang)
    if not labels:
        return result
    intent = result.get("intent", "unsupported_query")
    facts = result.get("facts") or {}

    if intent == "sales_summary":
        orders = facts.get("total_orders", 0)
        rev = _fmt_money(facts.get("total_revenue", 0), currency)
        aov = _fmt_money(facts.get("avg_order_value", 0), currency)
        if orders == 0:
            answer = f"{labels['sales_header']} ({facts.get('period_label', '')}):\n- {labels['no_sales']} ({rev})."
        else:
            answer = (
                f"{labels['sales_header']} ({facts.get('period_label', '')}):\n"
                f"- {labels['revenue']}: {rev} ({orders} {labels['invoices']})\n"
                f"- {labels['avg_order']}: {aov}\n"
                f"- {labels['discounts']}: {_fmt_money(facts.get('discounts', 0), currency)} | {labels['tax']}: {_fmt_money(facts.get('tax', 0), currency)}"
            )
        basis = [
            {"label": labels["revenue"], "value": rev},
            {"label": labels["invoices"], "value": str(orders)},
            {"label": labels["avg_order"], "value": aov},
        ]
    elif intent == "compare_months":
        cur_m = facts.get("current_month", "")
        prev_m = facts.get("previous_month", "")
        cur_r = _fmt_money(facts.get("current_revenue", 0), currency)
        prev_r = _fmt_money(facts.get("previous_revenue", 0), currency)
        answer = (
            f"{labels['month_compare']} ({cur_m} vs {prev_m}):\n"
            f"- {labels['revenue']}: {cur_r} vs {prev_r}\n"
            f"- {labels['invoices']}: {facts.get('current_orders', 0)} vs {facts.get('previous_orders', 0)}\n"
            f"- {labels['gross_profit']}: {_fmt_money(facts.get('current_gross_profit', 0), currency)} vs {_fmt_money(facts.get('previous_gross_profit', 0), currency)}\n"
            f"- {labels['net_profit']}: {_fmt_money(facts.get('current_net_profit', 0), currency)} vs {_fmt_money(facts.get('previous_net_profit', 0), currency)}"
        )
        basis = [{"label": cur_m, "value": cur_r}, {"label": prev_m, "value": prev_r}]
    elif intent == "top_products":
        items = facts.get("top_products") or []
        if not items:
            answer = f"{labels['top_products']}: {labels['no_sales']}"
        else:
            lines = [f"{labels['top_products']} ({facts.get('period_label', '')}):"]
            for idx, r in enumerate(items[:7], start=1):
                lines.append(f"{idx}. {r['name']} ({r['sku']}): {r['units_sold']} {labels['units']} | {_fmt_money(r['revenue'], currency)}")
            answer = "\n".join(lines)
        basis = [{"label": labels["top_products"], "value": str(len(items))}]
    elif intent == "low_or_out_of_stock":
        out_list = facts.get("out_of_stock") or []
        low_list = facts.get("low_stock") or []
        lines = [
            f"{labels['stock_alerts']} ({facts.get('total_active', 0)} {labels['active_skus']}):",
            f"- {labels['out_of_stock']}: {len(out_list)} | {labels['low_stock']}: {len(low_list)}",
        ]
        for p in out_list[:5]:
            lines.append(f"  - {p['name']} ({p['sku']}): 0 (min {p['min']})")
        for p in low_list[:7]:
            lines.append(f"  - {p['name']} ({p['sku']}): {p['qty']} (min {p['min']})")
        answer = "\n".join(lines)
        basis = [
            {"label": labels["out_of_stock"], "value": str(len(out_list))},
            {"label": labels["low_stock"], "value": str(len(low_list))},
        ]
    elif intent == "gross_profit":
        rev = _fmt_money(facts.get("revenue", 0), currency)
        cogs = _fmt_money(facts.get("cogs", 0), currency)
        gross = _fmt_money(facts.get("gross_profit", 0), currency)
        exp = _fmt_money(facts.get("expenses", 0), currency)
        net = _fmt_money(facts.get("net_profit", 0), currency)
        answer = (
            f"{labels['profit_header']} ({facts.get('period_label', '')}):\n"
            f"- {labels['revenue']}: {rev}\n"
            f"- {labels['cogs']}: {cogs}\n"
            f"- {labels['gross_profit']}: {gross}\n"
            f"- {labels['expenses']}: {exp}\n"
            f"- {labels['net_profit']}: {net}"
        )
        basis = [
            {"label": labels["revenue"], "value": rev},
            {"label": labels["gross_profit"], "value": gross},
            {"label": labels["net_profit"], "value": net},
        ]
    elif intent == "low_demand_products":
        dead = facts.get("dead_stock") or []
        slow = facts.get("slow_moving") or []
        lines = [
            f"{labels['low_demand']}:",
            f"- {labels['dead_stock']}: {len(dead)} | {labels['slow_moving']}: {len(slow)}",
        ]
        for item in (dead + slow)[:6]:
            lines.append(f"  - {item['name']} ({item['sku']})")
        answer = "\n".join(lines)
        basis = [
            {"label": labels["dead_stock"], "value": str(len(dead))},
            {"label": labels["slow_moving"], "value": str(len(slow))},
        ]
    elif intent == "inventory_valuation":
        cost_v = _fmt_money(facts.get("cost_valuation", 0), currency)
        ret_v = _fmt_money(facts.get("retail_valuation", 0), currency)
        answer = (
            f"{labels['valuation_header']} ({facts.get('active_skus', 0)} {labels['active_skus']}, {facts.get('total_units', 0)} {labels['units']}):\n"
            f"- {labels['cost_value']}: {cost_v}\n"
            f"- {labels['retail_value']}: {ret_v}"
        )
        basis = [{"label": labels["cost_value"], "value": cost_v}, {"label": labels["retail_value"], "value": ret_v}]
    elif intent == "customer_balances":
        tot = _fmt_money(facts.get("total_receivable", 0), currency)
        lines = [f"{labels['customer_due']} ({facts.get('customers_with_due', 0)}): {tot}"]
        for c in (facts.get("top_due") or [])[:6]:
            lines.append(f"- {c['name']}: {_fmt_money(c['due'], currency)}")
        answer = "\n".join(lines)
        basis = [{"label": labels["customer_due"], "value": tot}]
    elif intent == "supplier_payables":
        tot = _fmt_money(facts.get("total_payable", 0), currency)
        lines = [f"{labels['supplier_due']} ({facts.get('suppliers_with_due', 0)}): {tot}"]
        for s in (facts.get("top_payables") or [])[:6]:
            lines.append(f"- {s['name']}: {_fmt_money(s['due'], currency)}")
        answer = "\n".join(lines)
        basis = [{"label": labels["supplier_due"], "value": tot}]
    elif intent == "expense_summary":
        tot = _fmt_money(facts.get("total_amount", 0), currency)
        answer = f"{labels['expense_header']} ({facts.get('period_label', '')}): {tot} ({facts.get('count', 0)})"
        basis = [{"label": labels["expenses"], "value": tot}]
    elif intent == "purchase_summary":
        tot = _fmt_money(facts.get("total_purchases", 0), currency)
        answer = f"{labels['purchase_header']}: {tot} (POs: {facts.get('received_count', 0)} / {facts.get('ordered_count', 0)})"
        basis = [{"label": labels["purchase_header"], "value": tot}]
    elif intent == "demand_forecast":
        lines = [
            f"{labels['forecast_header']} ({facts.get('horizon_days', 15)}d): {float(facts.get('predicted_total_units', 0)):.1f} {labels['units']} ({facts.get('confidence', '')})"
        ]
        for p in (facts.get("top_forecasts") or [])[:5]:
            lines.append(f"- {p['name']} ({p['sku']}): {float(p['predicted']):.1f} {labels['units']}")
        answer = "\n".join(lines)
        basis = [{"label": labels["forecast_header"], "value": f"{float(facts.get('predicted_total_units', 0)):.1f}"}]
    elif intent == "reorder_suggestions":
        items = facts.get("items") or []
        lines = [f"{labels['reorder_header']} ({len(items)}):"]
        for i in items[:6]:
            lines.append(f"- [{i['risk']}] {i['name']} ({i['sku']}): +{i['suggested_qty']}")
        answer = "\n".join(lines)
        basis = [{"label": labels["reorder_header"], "value": str(len(items))}]
    elif intent == "product_lookup":
        answer = (
            f"{labels['product_header']} — {facts.get('name', '')} ({facts.get('sku', '')}): "
            f"{facts.get('stock', 0)} {labels['units']} | 30d: {facts.get('sold_30d_units', 0)} | 15d: {float(facts.get('forecast_15d', 0)):.1f}"
        )
        basis = [{"label": labels["units"], "value": str(facts.get("stock", 0))}]
    elif intent == "recommendations":
        recs = facts.get("recommendations") or []
        lines = [f"{labels['rec_header']}:"]
        for idx, r in enumerate(recs[:5], start=1):
            lines.append(f"{idx}. {r['title']}")
        answer = "\n".join(lines)
        basis = [{"label": labels["rec_header"], "value": str(len(recs))}]
    else:
        answer = labels["unsupported"]
        basis = []

    return {"intent": intent, "answer": answer, "facts": facts, "basis": basis}


def _call_external_llm(
    provider_status: dict,
    question: str,
    structured_result: dict,
    history_messages: list[AssistantMessage],
    language: str = "en",
) -> tuple[str | None, str | None]:
    """
    Optional external LLM phrasing strictly grounded on backend-computed `structured_result`.
    Enforces strict single-language response rules across all supported languages.
    """
    if not provider_status.get("configured"):
        return None, None

    lang = normalize_language(language)
    provider = provider_status["provider"]
    model = provider_status["model"]
    base_url = provider_status["base_url"]
    timeout = float(provider_status["timeout_seconds"])

    target_lang_name = LANGUAGE_MAP.get(lang, LANGUAGE_MAP["en"])["llm_name"]
    language_rule = (
        f"LANGUAGE ENFORCEMENT: Respond STRICTLY in {target_lang_name} ONLY. "
        f"Even if the user asks in another language, reply ONLY in {target_lang_name}. "
        "Do NOT switch languages mid-reply. Business data, product names, SKUs, invoice numbers, and technical terms may keep their original names."
    )

    system_prompt = (
        f"You are SmartStock AI Business Assistant. {language_rule} "
        "Answer concisely and accurately using ONLY the verified JSON business data provided below. "
        "Never invent numbers, products, or profit figures. Explicitly state any data limitations mentioned in the verified summary."
    )
    grounded_context = json.dumps(
        {
            "response_language": lang,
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
                err_txt = (
                    "बाहरी AI प्रदाता से कोई उत्तर नहीं मिला। सत्यापित स्थानीय डेटा दिखाया जा रहा है।"
                    if lang == "hi"
                    else "External AI provider returned an empty response."
                )
                return None, err_txt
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
                err_txt = (
                    "Gemini प्रदाता से कोई उत्तर नहीं मिला। सत्यापित स्थानीय डेटा दिखाया जा रहा है।"
                    if lang == "hi"
                    else "Gemini provider returned an empty response."
                )
                return None, err_txt
            return text, None
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        err_txt = (
            f"बाहरी AI प्रदाता उपलब्ध नहीं है ({exc.__class__.__name__})। सत्यापित स्थानीय डेटा दिखाया जा रहा है।"
            if lang == "hi"
            else f"External AI provider unavailable ({exc.__class__.__name__}). Showing verified local analytics."
        )
        return None, err_txt
    except Exception as exc:
        err_txt = (
            f"बाहरी AI प्रदाता त्रुटि ({exc.__class__.__name__})। सत्यापित स्थानीय डेटा दिखाया जा रहा है।"
            if lang == "hi"
            else f"External AI provider error ({exc.__class__.__name__}). Showing verified local analytics."
        )
        return None, err_txt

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
        title="SmartStock AI Assistant",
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
    conv.title = "SmartStock AI Assistant"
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
    language: str | None = None,
) -> dict:
    """Validate input & language, enforce per-intent RBAC, run safe analytics, and persist turn."""
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Please enter a question for the AI Business Assistant.")
    if len(clean_prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(f"Question must be {MAX_PROMPT_LENGTH} characters or fewer.")

    if language is not None and str(language).strip():
        active_lang = set_user_assistant_language(user_id, str(language))
    else:
        active_lang = get_user_assistant_language(user_id)

    conv = get_or_create_conversation(org_id, user_id, conversation_id=conversation_id)
    store = get_store_settings(user_id=user_id, org_id=org_id)
    currency = (store.currency_symbol if store else None) or current_app.config.get("CURRENCY_SYMBOL", "$")

    intent, params = classify_intent(clean_prompt, org_id)
    required_perm = INTENT_REQUIRED_PERMISSION.get(intent, "assistant.use")
    provider_status = get_ai_provider_status(active_lang)

    prior_messages_desc = (
        AssistantMessage.query.filter_by(conversation_id=conv.id, organization_id=org_id)
        .order_by(AssistantMessage.created_at.desc(), AssistantMessage.id.desc())
        .limit(MAX_HISTORY_FOR_LLM)
        .all()
    )
    prior_messages = list(reversed(prior_messages_desc))

    if not has_permission(required_perm, role=role):
        authorized = False
        if active_lang in EXTRA_LANG_LABELS:
            reply_text = f"{EXTRA_LANG_LABELS[active_lang]['access_denied']} ({role} -> {required_perm})"
            basis = [{"label": "RBAC", "value": required_perm}]
        elif active_lang == "hi":
            reply_text = (
                f"अनुमति प्रतिबंधित: आपकी वर्तमान भूमिका ({role}) के पास '{intent.replace('_', ' ')}' डेटा देखने की अनुमति ('{required_perm}') नहीं है।"
            )
            basis = [{"label": "पहुँच नियंत्रण", "value": f"आवश्यक: {required_perm}"}]
        else:
            reply_text = (
                f"Access restricted: your current organization role ({role}) does not include the '{required_perm}' permission "
                f"required to inspect '{intent.replace('_', ' ')}' business data."
            )
            basis = [{"label": "Access Control", "value": f"Requires {required_perm}"}]
        provider_used = "rbac-guard"
        provider_notice = ""
    else:
        authorized = True
        core_lang = active_lang if active_lang in ("en", "hi") else "en"
        structured = _build_facts_and_reply(intent, params, org_id, currency, language=core_lang)
        if active_lang in EXTRA_LANG_LABELS:
            structured = _format_extra_language_result(structured, currency, active_lang)
        llm_text, llm_error = _call_external_llm(
            provider_status, clean_prompt, structured, prior_messages, language=active_lang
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
    if conv.title in {"Business Assistant", "New Business Chat", "SmartStock AI Assistant"}:
        conv.title = clean_prompt[:75] + ("..." if len(clean_prompt) > 75 else "")
    conv.updated_at = utc_now()
    db.session.add(user_msg)
    db.session.add(assistant_msg)
    db.session.commit()

    return {
        "success": True,
        "authorized": authorized,
        "language": active_lang,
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
