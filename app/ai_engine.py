import math
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func

from app.models import (
    Category,
    ForecastSnapshot,
    Product,
    Purchase,
    PurchaseItem,
    ReorderRecommendation,
    Sale,
    SaleItem,
    SaleReturnItem,
    Supplier,
    db,
    utc_now,
)

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _load_org_sales_history(org_id: int, lookback_days: int = 120) -> dict:
    """
    Load net daily unit demand and revenue per product strictly for org_id.
    Subtracts returned quantities per SaleItem to avoid over-counting demand.
    """
    today = utc_now().date()
    start_dt = datetime.combine(today - timedelta(days=lookback_days - 1), datetime.min.time())

    ret_subq = (
        db.session.query(
            SaleReturnItem.sale_item_id.label("sale_item_id"),
            func.coalesce(func.sum(SaleReturnItem.quantity), 0).label("ret_qty"),
        )
        .group_by(SaleReturnItem.sale_item_id)
        .subquery()
    )

    rows = (
        db.session.query(
            SaleItem.product_id,
            Sale.sale_date,
            SaleItem.quantity,
            SaleItem.unit_price,
            func.coalesce(ret_subq.c.ret_qty, 0),
        )
        .join(Sale, SaleItem.sale_id == Sale.id)
        .outerjoin(ret_subq, SaleItem.id == ret_subq.c.sale_item_id)
        .filter(
            Sale.organization_id == org_id,
            Sale.sale_date >= start_dt,
            SaleItem.product_id.isnot(None),
        )
        .all()
    )

    per_product_daily: dict[int, dict[date, float]] = {}
    per_product_rev: dict[int, float] = {}
    org_daily_units: dict[date, float] = {}
    org_daily_rev: dict[date, float] = {}

    for pid, sale_dt, qty, unit_price, ret_qty in rows:
        net_qty = max(0, int(qty or 0) - int(ret_qty or 0))
        if net_qty <= 0:
            continue
        day = sale_dt.date()
        rev = float(Decimal(str(unit_price or 0)) * Decimal(net_qty))

        if pid not in per_product_daily:
            per_product_daily[pid] = {}
            per_product_rev[pid] = 0.0
        per_product_daily[pid][day] = per_product_daily[pid].get(day, 0.0) + float(net_qty)
        per_product_rev[pid] += rev

        org_daily_units[day] = org_daily_units.get(day, 0.0) + float(net_qty)
        org_daily_rev[day] = org_daily_rev.get(day, 0.0) + rev

    return {
        "today": today,
        "lookback_days": lookback_days,
        "per_product_daily": per_product_daily,
        "per_product_rev": per_product_rev,
        "org_daily_units": org_daily_units,
        "org_daily_rev": org_daily_rev,
    }


def _build_zero_filled_series(
    daily_map: dict[date, float],
    end_date: date,
    min_start: date,
    max_days: int = 90,
) -> tuple[list[date], list[float]]:
    """Build a contiguous daily demand series with zeros for dates without sales."""
    earliest_allowed = end_date - timedelta(days=max_days - 1)
    start_date = max(earliest_allowed, min_start)
    if daily_map:
        first_sale = min(daily_map.keys())
        start_date = max(earliest_allowed, min(start_date, first_sale))
    if start_date > end_date:
        start_date = end_date

    dates: list[date] = []
    values: list[float] = []
    cursor = start_date
    while cursor <= end_date:
        dates.append(cursor)
        values.append(float(daily_map.get(cursor, 0.0)))
        cursor += timedelta(days=1)
    return dates, values


def _detect_weekday_seasonality(dates: list[date], values: list[float]) -> tuple[bool, dict[int, float], str | None]:
    """Detect day-of-week demand seasonality when >= 28 days and >= 7 active days exist."""
    active_days = sum(1 for v in values if v > 0)
    if len(values) < 28 or active_days < 7:
        return False, {i: 1.0 for i in range(7)}, None

    overall_mean = sum(values) / len(values)
    if overall_mean <= 0:
        return False, {i: 1.0 for i in range(7)}, None

    buckets: dict[int, list[float]] = {i: [] for i in range(7)}
    for dt, val in zip(dates, values):
        buckets[dt.weekday()].append(val)

    factors: dict[int, float] = {}
    for wd in range(7):
        if buckets[wd]:
            raw = (sum(buckets[wd]) / len(buckets[wd])) / overall_mean
            factors[wd] = max(0.5, min(1.8, raw))
        else:
            factors[wd] = 1.0

    # Re-normalize average factor to 1.0 so seasonality preserves total volume
    avg_factor = sum(factors.values()) / 7.0
    if avg_factor > 0:
        factors = {wd: f / avg_factor for wd, f in factors.items()}

    min_f = min(factors.values())
    max_f = max(factors.values())
    peak_wd = max(factors, key=factors.get)
    seasonal = min_f > 0 and (max_f / min_f) >= 1.25
    return seasonal, factors, WEEKDAY_NAMES[peak_wd] if seasonal else None


def _fit_forecast(
    dates: list[date],
    values: list[float],
    horizon_days: int,
) -> dict:
    """
    Generate honest, leakage-free demand forecasts:
    - 0 active sales days -> Insufficient Data (0 forecast)
    - 1-2 active sales days -> Moving Average (Low confidence, unreliable notice)
    - >= 3 active sales days -> Trend-Damped Holt Exponential Smoothing (+ Weekday Seasonality if >= 28d)
    """
    n = len(values)
    active_days = sum(1 for v in values if v > 0)
    total_units = sum(values)
    last_date = dates[-1] if dates else utc_now().date()
    future_dates = [last_date + timedelta(days=step) for step in range(1, horizon_days + 1)]

    if active_days == 0 or total_units <= 0:
        return {
            "future_dates": future_dates,
            "forecast_values": [0.0] * horizon_days,
            "lower_band": [0.0] * horizon_days,
            "upper_band": [0.0] * horizon_days,
            "predicted_total": 0.0,
            "avg_daily_forecast": 0.0,
            "method": "insufficient_data",
            "method_label": "Insufficient Data",
            "confidence": "Insufficient Data",
            "is_reliable": False,
            "reliability_note": "No historical sales recorded in the lookback window.",
            "seasonal_detected": False,
            "peak_weekday": None,
            "trend_direction": "Flat",
            "trend_pct": 0.0,
        }

    # Trend comparison using trailing vs previous half-window (min 7 days each when available)
    trend_direction = "Stable"
    trend_pct = 0.0
    if n >= 14 and active_days >= 3:
        split_win = min(14, n // 2)
        recent_avg = sum(values[-split_win:]) / split_win
        prev_avg = sum(values[-2 * split_win : -split_win]) / split_win
        if prev_avg > 0:
            trend_pct = ((recent_avg - prev_avg) / prev_avg) * 100.0
            if trend_pct >= 15.0:
                trend_direction = "Increasing"
            elif trend_pct <= -15.0:
                trend_direction = "Decreasing"
        elif recent_avg > 0:
            trend_pct = 100.0
            trend_direction = "Increasing"

    if active_days < 3 or n < 5:
        win = min(14, n)
        ma = sum(values[-win:]) / win
        residuals = [v - ma for v in values[-win:]]
        sigma = math.sqrt(sum(r * r for r in residuals) / max(1, len(residuals)))
        preds = [round(max(0.0, ma), 2) for _ in range(horizon_days)]
        lower = [round(max(0.0, ma - 1.28 * sigma * math.sqrt(h)), 2) for h in range(1, horizon_days + 1)]
        upper = [round(max(0.0, ma + 1.28 * sigma * math.sqrt(h)), 2) for h in range(1, horizon_days + 1)]
        return {
            "future_dates": future_dates,
            "forecast_values": preds,
            "lower_band": lower,
            "upper_band": upper,
            "predicted_total": round(sum(preds), 2),
            "avg_daily_forecast": round(ma, 3),
            "method": "moving_average",
            "method_label": "Moving Average (Sparse Data)",
            "confidence": "Low",
            "is_reliable": False,
            "reliability_note": f"Only {active_days} active sales day(s); gather at least 5+ active days for higher reliability.",
            "seasonal_detected": False,
            "peak_weekday": None,
            "trend_direction": trend_direction,
            "trend_pct": round(trend_pct, 1),
        }

    # Deseasonalize when weekly pattern is statistically significant
    seasonal, dow_factors, peak_wd = _detect_weekday_seasonality(dates, values)
    work_series = [v / dow_factors[dt.weekday()] if seasonal else v for dt, v in zip(dates, values)]

    # Trend-damped Holt Exponential Smoothing
    alpha = 0.35
    beta = 0.12
    phi = 0.85  # damping factor prevents runaway slopes over 30 days
    init_win = min(7, len(work_series))
    level = sum(work_series[:init_win]) / init_win
    if len(work_series) >= 14:
        half = len(work_series) // 2
        trend = ((sum(work_series[half:]) / (len(work_series) - half)) - (sum(work_series[:half]) / half)) / max(
            1, half
        )
    else:
        trend = 0.0

    residuals: list[float] = []
    for dt, actual in zip(dates, values):
        one_step_deseas = max(0.0, level + phi * trend)
        one_step = one_step_deseas * (dow_factors[dt.weekday()] if seasonal else 1.0)
        residuals.append(actual - one_step)

        obs_deseas = actual / (dow_factors[dt.weekday()] if seasonal else 1.0)
        prev_level = level
        level = alpha * obs_deseas + (1.0 - alpha) * (prev_level + phi * trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * (phi * trend)

    sigma = math.sqrt(sum(r * r for r in residuals) / max(1, len(residuals)))

    preds: list[float] = []
    lower: list[float] = []
    upper: list[float] = []
    phi_cum = 0.0
    for h, f_date in enumerate(future_dates, start=1):
        phi_cum += phi**h
        base = max(0.0, level + phi_cum * trend)
        if seasonal:
            base *= dow_factors[f_date.weekday()]
        band = 1.28 * sigma * math.sqrt(h)
        preds.append(round(base, 2))
        lower.append(round(max(0.0, base - band), 2))
        upper.append(round(max(0.0, base + band), 2))

    predicted_total = round(sum(preds), 2)
    avg_daily_fc = predicted_total / max(1, horizon_days)
    method = "damped_holt_seasonal" if seasonal else "damped_holt"
    method_label = "Damped Holt + Weekday Seasonality" if seasonal else "Damped Exponential Smoothing"

    return {
        "future_dates": future_dates,
        "forecast_values": preds,
        "lower_band": lower,
        "upper_band": upper,
        "predicted_total": predicted_total,
        "avg_daily_forecast": round(avg_daily_fc, 3),
        "method": method,
        "method_label": method_label,
        "confidence": "High" if active_days >= 10 else "Medium",
        "is_reliable": active_days >= 5,
        "reliability_note": (
            f"Based on {active_days} active sales days across {n}-day history."
            + (f" Peak demand detected on {peak_wd}s." if peak_wd else "")
        ),
        "seasonal_detected": seasonal,
        "peak_weekday": peak_wd,
        "trend_direction": trend_direction,
        "trend_pct": round(trend_pct, 1),
    }


def evaluate_forecast_backtest(dates: list[date], values: list[float]) -> dict:
    """
    Leakage-free rolling-origin backtest: trains strictly on dates[:cutoff] and evaluates on dates[cutoff:].
    Returns MAE, WMAPE%, realized vs predicted units, and calibrated confidence level.
    """
    n = len(values)
    active_days = sum(1 for v in values if v > 0)
    if n < 14 or active_days < 4:
        return {
            "evaluated": False,
            "test_days": 0,
            "actual_units": round(sum(values), 2),
            "predicted_units": None,
            "mae": None,
            "wmape": None,
            "accuracy_pct": None,
            "confidence": "Insufficient Data" if active_days < 3 else "Low",
            "note": "Need at least 14 days span and 4+ active sales days for out-of-sample backtesting.",
        }

    test_days = min(14, max(5, n // 4))
    cutoff = n - test_days
    train_active = sum(1 for v in values[:cutoff] if v > 0)
    if train_active < 2:
        return {
            "evaluated": False,
            "test_days": 0,
            "actual_units": round(sum(values), 2),
            "predicted_units": None,
            "mae": None,
            "wmape": None,
            "accuracy_pct": None,
            "confidence": "Low",
            "note": "Most sales occurred in the most recent window; out-of-sample validation pending more history.",
        }

    fit = _fit_forecast(dates[:cutoff], values[:cutoff], test_days)
    actual_slice = values[cutoff:]
    pred_slice = fit["forecast_values"]

    abs_errors = [abs(a - p) for a, p in zip(actual_slice, pred_slice)]
    mae = sum(abs_errors) / len(actual_slice)
    sum_actual = sum(actual_slice)
    sum_pred = sum(pred_slice)

    if sum_actual > 0:
        wmape = (sum(abs_errors) / sum_actual) * 100.0
        accuracy_pct = max(0.0, 100.0 - wmape)
    elif sum_pred == 0:
        wmape = 0.0
        accuracy_pct = 100.0
    else:
        wmape = 100.0
        accuracy_pct = 0.0

    if active_days >= 10 and wmape <= 35.0:
        conf = "High"
    elif active_days >= 5 and wmape <= 65.0:
        conf = "Medium"
    else:
        conf = "Low"

    return {
        "evaluated": True,
        "test_days": test_days,
        "window_start": dates[cutoff],
        "window_end": dates[-1],
        "actual_units": round(sum_actual, 2),
        "predicted_units": round(sum_pred, 2),
        "mae": round(mae, 3),
        "wmape": round(wmape, 1),
        "accuracy_pct": round(accuracy_pct, 1),
        "confidence": conf,
        "note": f"Out-of-sample {test_days}-day holdout backtest (WMAPE {wmape:.1f}%, MAE {mae:.2f} units/day).",
    }


def _load_incoming_and_suppliers(org_id: int) -> tuple[dict[int, int], dict[int, Supplier]]:
    """Return incoming ORDERED PO quantities per product and preferred Supplier per product."""
    incoming_rows = (
        db.session.query(
            PurchaseItem.product_id,
            func.coalesce(func.sum(PurchaseItem.quantity), 0),
        )
        .join(Purchase, PurchaseItem.purchase_id == Purchase.id)
        .filter(
            Purchase.organization_id == org_id,
            Purchase.status == "ORDERED",
            PurchaseItem.product_id.isnot(None),
        )
        .group_by(PurchaseItem.product_id)
        .all()
    )
    incoming_map = {pid: int(qty or 0) for pid, qty in incoming_rows}

    # Find most recent supplier used per product
    sup_rows = (
        db.session.query(PurchaseItem.product_id, Purchase.supplier_id)
        .join(Purchase, PurchaseItem.purchase_id == Purchase.id)
        .filter(
            Purchase.organization_id == org_id,
            Purchase.supplier_id.isnot(None),
            PurchaseItem.product_id.isnot(None),
        )
        .order_by(Purchase.purchase_date.desc(), Purchase.id.desc())
        .all()
    )
    sup_id_by_prod: dict[int, int] = {}
    for pid, sid in sup_rows:
        if pid not in sup_id_by_prod:
            sup_id_by_prod[pid] = sid

    sup_objs = {
        s.id: s for s in Supplier.query.filter_by(organization_id=org_id).all()
    }
    preferred_supplier: dict[int, Supplier] = {}
    for pid, sid in sup_id_by_prod.items():
        if sid in sup_objs:
            preferred_supplier[pid] = sup_objs[sid]

    return incoming_map, preferred_supplier


def get_ai_intelligence_bundle(
    org_id: int,
    *,
    horizon_days: int = 15,
    product_id: int | None = None,
    category_id: int | None = None,
) -> dict:
    """
    Compute complete Phase 4 AI analytics bundle strictly inside org_id:
    - Aggregate & product-level forecasts (7, 15, 30 days)
    - Leakage-free rolling backtest evaluation
    - Lead-time & safety-stock-aware reorder plan
    - Explainable inventory insights (fast, slow, dead stock, rising, falling, risk, excess)
    """
    if horizon_days not in {7, 15, 30}:
        horizon_days = 15

    history = _load_org_sales_history(org_id, lookback_days=120)
    today: date = history["today"]
    incoming_map, preferred_supplier = _load_incoming_and_suppliers(org_id)

    products_query = Product.query.filter_by(organization_id=org_id, is_active=True)
    if category_id:
        child_ids = [c.id for c in Category.query.filter_by(organization_id=org_id, parent_id=category_id).all()]
        products_query = products_query.filter(Product.category_id.in_([category_id, *child_ids]))
    products = products_query.order_by(Product.name.asc()).all()

    product_forecasts: list[dict] = []
    reorder_candidates: list[dict] = []
    insights = {
        "fast_moving": [],
        "slow_moving": [],
        "dead_stock": [],
        "increasing_demand": [],
        "decreasing_demand": [],
        "stockout_risk": [],
        "excess_inventory": [],
    }

    selected_series = None

    for prod in products:
        prod_daily_map = history["per_product_daily"].get(prod.id, {})
        prod_created = prod.created_at.date() if prod.created_at else (today - timedelta(days=30))
        dates, values = _build_zero_filled_series(prod_daily_map, today, prod_created, max_days=90)

        fc_7 = _fit_forecast(dates, values, 7)
        fc_15 = _fit_forecast(dates, values, 15)
        fc_30 = _fit_forecast(dates, values, 30)
        active_fc = fc_7 if horizon_days == 7 else (fc_30 if horizon_days == 30 else fc_15)
        backtest = evaluate_forecast_backtest(dates, values)

        sold_7d = round(sum(values[-7:]), 2) if len(values) >= 7 else round(sum(values), 2)
        sold_30d = round(sum(values[-30:]), 2) if len(values) >= 30 else round(sum(values), 2)
        sold_60d = round(sum(values[-60:]), 2) if len(values) >= 60 else round(sum(values), 2)
        active_days = sum(1 for v in values if v > 0)
        avg_daily = active_fc["avg_daily_forecast"]
        if avg_daily <= 0 and sold_30d > 0:
            avg_daily = sold_30d / max(1, min(30, len(values)))

        # Reorder calculation
        supplier = preferred_supplier.get(prod.id)
        lead_time_days = (
            int(prod.lead_time_days)
            if prod.lead_time_days is not None
            else (int(supplier.lead_time_days) if supplier and supplier.lead_time_days is not None else 3)
        )
        safety_days = int(prod.safety_stock_days or 0)
        safety_stock = max(int(prod.min_stock_level), math.ceil(avg_daily * safety_days))
        incoming_stock = incoming_map.get(prod.id, 0)
        current_stock = int(prod.quantity)
        net_position = current_stock + incoming_stock

        days_remaining = round(current_stock / avg_daily, 1) if avg_daily > 0 else None
        reorder_point = math.ceil(avg_daily * lead_time_days) + safety_stock

        if current_stock <= 0:
            risk_level = "CRITICAL"
        elif days_remaining is not None and days_remaining <= lead_time_days:
            risk_level = "CRITICAL"
        elif net_position <= reorder_point or (
            days_remaining is not None and days_remaining <= (lead_time_days + safety_days)
        ):
            risk_level = "HIGH"
        elif current_stock <= int(prod.min_stock_level):
            risk_level = "MEDIUM"
        else:
            risk_level = "OK"

        suggested_qty = 0
        recommended_date = None
        if risk_level in {"CRITICAL", "HIGH", "MEDIUM"}:
            target_level = max(math.ceil(fc_30["predicted_total"]) + safety_stock, int(prod.min_stock_level) * 2)
            if target_level <= 0 and risk_level == "CRITICAL":
                target_level = max(5, int(prod.min_stock_level))
            suggested_qty = max(0, target_level - net_position)
            if suggested_qty > 0:
                if current_stock <= reorder_point or current_stock <= 0:
                    recommended_date = today
                elif days_remaining is not None:
                    buffer_days = max(0, math.floor(days_remaining - lead_time_days - safety_days))
                    recommended_date = today + timedelta(days=buffer_days)
                else:
                    recommended_date = today

                reorder_reason = (
                    f"Stock={current_stock} {prod.unit}, incoming PO={incoming_stock}, "
                    f"forecast demand={avg_daily:.2f}/day over {lead_time_days}d lead time + {safety_stock} safety stock."
                )
                reorder_candidates.append(
                    {
                        "product_id": prod.id,
                        "sku": prod.sku,
                        "name": prod.name,
                        "unit": prod.unit,
                        "supplier_id": supplier.id if supplier else None,
                        "supplier_name": supplier.name if supplier else "Any Supplier",
                        "current_stock": current_stock,
                        "incoming_stock": incoming_stock,
                        "avg_daily_demand": round(avg_daily, 3),
                        "days_remaining": days_remaining,
                        "lead_time_days": lead_time_days,
                        "safety_stock": safety_stock,
                        "reorder_point": reorder_point,
                        "suggested_qty": suggested_qty,
                        "recommended_date": recommended_date,
                        "risk_level": risk_level,
                        "reason": reorder_reason,
                    }
                )

        # Insights classification with explainable numeric reasoning
        item_summary = {
            "product_id": prod.id,
            "sku": prod.sku,
            "name": prod.name,
            "unit": prod.unit,
            "category": prod.category.name if prod.category else "",
            "current_stock": current_stock,
            "incoming_stock": incoming_stock,
            "sold_7d": sold_7d,
            "sold_30d": sold_30d,
            "forecast_7d": fc_7["predicted_total"],
            "forecast_15d": fc_15["predicted_total"],
            "forecast_30d": fc_30["predicted_total"],
            "forecast_selected": active_fc["predicted_total"],
            "avg_daily": round(avg_daily, 2),
            "days_remaining": days_remaining,
            "trend_direction": active_fc["trend_direction"],
            "trend_pct": active_fc["trend_pct"],
            "seasonal_detected": active_fc["seasonal_detected"],
            "peak_weekday": active_fc["peak_weekday"],
            "confidence": backtest["confidence"] if backtest["evaluated"] else active_fc["confidence"],
            "wmape": backtest["wmape"],
            "method_label": active_fc["method_label"],
            "reliability_note": active_fc["reliability_note"],
            "risk_level": risk_level,
            "stock_value": float(prod.stock_value),
        }
        product_forecasts.append(item_summary)

        if product_id and prod.id == product_id:
            selected_series = {
                "title": f"{prod.name} ({prod.sku})",
                "product_id": prod.id,
                "historical_dates": [d.strftime("%Y-%m-%d") for d in dates[-30:]],
                "historical_units": values[-30:],
                "forecast_dates": [d.strftime("%Y-%m-%d") for d in active_fc["future_dates"]],
                "forecast_units": active_fc["forecast_values"],
                "lower_band": active_fc["lower_band"],
                "upper_band": active_fc["upper_band"],
                "forecast_meta": active_fc,
                "backtest": backtest,
            }

        # Fast vs Slow vs Dead Stock insights
        age_days = (today - prod_created).days
        if sold_30d >= 10 or avg_daily >= 0.5:
            insights["fast_moving"].append(
                {
                    **item_summary,
                    "why": f"Sold {sold_30d:.0f} {prod.unit}(s) in 30d ({avg_daily:.2f}/day); forecasted {active_fc['predicted_total']:.1f} over next {horizon_days}d.",
                }
            )
        elif sold_60d == 0 and current_stock > 0 and age_days >= 14:
            insights["dead_stock"].append(
                {
                    **item_summary,
                    "why": f"0 units sold over the last {min(age_days, 60)} days while holding {current_stock} {prod.unit}(s) (cost value {float(prod.stock_value):.2f}).",
                }
            )
        elif 0 < sold_30d <= 2 and current_stock > 0:
            insights["slow_moving"].append(
                {
                    **item_summary,
                    "why": f"Only {sold_30d:.0f} {prod.unit}(s) sold in 30d with {current_stock} {prod.unit}(s) on hand.",
                }
            )

        if active_fc["trend_direction"] == "Increasing":
            insights["increasing_demand"].append(
                {
                    **item_summary,
                    "why": f"Recent sales velocity grew {active_fc['trend_pct']:+.1f}% compared to the prior period.",
                }
            )
        elif active_fc["trend_direction"] == "Decreasing":
            insights["decreasing_demand"].append(
                {
                    **item_summary,
                    "why": f"Recent sales velocity declined {active_fc['trend_pct']:.1f}% compared to the prior period.",
                }
            )

        if risk_level in {"CRITICAL", "HIGH"}:
            days_txt = f"~{days_remaining:.1f} days left" if days_remaining is not None else "0 units in stock"
            insights["stockout_risk"].append(
                {
                    **item_summary,
                    "why": f"{risk_level} risk: {days_txt} vs {lead_time_days}d supplier lead time (incoming PO: {incoming_stock}).",
                }
            )

        if days_remaining is not None and days_remaining > 90 and current_stock > max(10, int(prod.min_stock_level) * 3):
            insights["excess_inventory"].append(
                {
                    **item_summary,
                    "why": f"Current stock covers ~{days_remaining:.0f} days of demand (>90d threshold), tying up {float(prod.stock_value):.2f} in capital.",
                }
            )

    # Sort insights meaningfully
    insights["fast_moving"].sort(key=lambda x: x["sold_30d"], reverse=True)
    insights["slow_moving"].sort(key=lambda x: x["sold_30d"])
    insights["dead_stock"].sort(key=lambda x: x["stock_value"], reverse=True)
    insights["stockout_risk"].sort(key=lambda x: (0 if x["risk_level"] == "CRITICAL" else 1, x["days_remaining"] or 0))
    insights["excess_inventory"].sort(key=lambda x: x["stock_value"], reverse=True)
    reorder_candidates.sort(key=lambda x: ({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}.get(x["risk_level"], 3), x["days_remaining"] or 0))

    # Organization-wide aggregate forecast & backtest
    org_min_start = today - timedelta(days=89)
    if products:
        earliest_prod = min((p.created_at.date() for p in products if p.created_at), default=org_min_start)
        org_min_start = max(org_min_start, earliest_prod)
    org_dates, org_values = _build_zero_filled_series(history["org_daily_units"], today, org_min_start, max_days=90)
    org_fc = _fit_forecast(org_dates, org_values, horizon_days)
    org_backtest = evaluate_forecast_backtest(org_dates, org_values)

    if selected_series is None:
        selected_series = {
            "title": "All Active Products (Aggregate Demand)",
            "product_id": None,
            "historical_dates": [d.strftime("%Y-%m-%d") for d in org_dates[-30:]],
            "historical_units": org_values[-30:],
            "forecast_dates": [d.strftime("%Y-%m-%d") for d in org_fc["future_dates"]],
            "forecast_units": org_fc["forecast_values"],
            "lower_band": org_fc["lower_band"],
            "upper_band": org_fc["upper_band"],
            "forecast_meta": org_fc,
            "backtest": org_backtest,
        }

    # Inventory health score (0-100 based on healthy SKUs ratio & dead-stock ratio)
    total_active = len(products)
    at_risk_count = sum(1 for p in product_forecasts if p["risk_level"] in {"CRITICAL", "HIGH"})
    dead_count = len(insights["dead_stock"])
    health_score = (
        max(0, round(100 - ((at_risk_count * 60 + dead_count * 30) / max(1, total_active))))
        if total_active > 0
        else 100
    )

    return {
        "horizon_days": horizon_days,
        "total_active_products": total_active,
        "predicted_total_units": round(sum(p["forecast_selected"] for p in product_forecasts), 2),
        "org_aggregate_forecast": org_fc,
        "org_backtest": org_backtest,
        "selected_series": selected_series,
        "product_forecasts": sorted(product_forecasts, key=lambda x: x["forecast_selected"], reverse=True),
        "reorder_candidates": reorder_candidates,
        "insights": insights,
        "health": {
            "score": health_score,
            "at_risk_count": at_risk_count,
            "dead_stock_count": dead_count,
            "excess_count": len(insights["excess_inventory"]),
            "fast_count": len(insights["fast_moving"]),
            "slow_count": len(insights["slow_moving"]),
        },
    }


def sync_reorder_recommendations(org_id: int, user_id: int, *, horizon_days: int = 15) -> dict:
    """
    Persist updated PENDING reorder recommendations and an out-of-sample ForecastSnapshot
    inside a single transaction. Preserves already-reviewed APPROVED_PO / DISMISSED records.
    """
    from app.services import log_audit_event

    bundle = get_ai_intelligence_bundle(org_id, horizon_days=horizon_days)
    candidates = bundle["reorder_candidates"]
    candidate_by_pid = {c["product_id"]: c for c in candidates}

    existing_pending = ReorderRecommendation.query.filter_by(
        organization_id=org_id, status="PENDING"
    ).all()
    pending_by_pid = {r.product_id: r for r in existing_pending}

    # Remove stale PENDING rows for products no longer at risk
    for pid, rec in pending_by_pid.items():
        if pid not in candidate_by_pid:
            db.session.delete(rec)

    for pid, cand in candidate_by_pid.items():
        rec = pending_by_pid.get(pid)
        if not rec:
            rec = ReorderRecommendation(organization_id=org_id, product_id=pid, status="PENDING")
            db.session.add(rec)
        rec.supplier_id = cand["supplier_id"]
        rec.current_stock = cand["current_stock"]
        rec.incoming_stock = cand["incoming_stock"]
        rec.avg_daily_demand = Decimal(str(cand["avg_daily_demand"])).quantize(Decimal("0.001"))
        rec.days_remaining = (
            Decimal(str(cand["days_remaining"])).quantize(Decimal("0.1"))
            if cand["days_remaining"] is not None
            else None
        )
        rec.lead_time_days = cand["lead_time_days"]
        rec.safety_stock = cand["safety_stock"]
        rec.suggested_qty = cand["suggested_qty"]
        rec.recommended_date = cand["recommended_date"]
        rec.risk_level = cand["risk_level"]
        rec.reason = cand["reason"]

    bt = bundle["org_backtest"]
    org_fc = bundle["org_aggregate_forecast"]
    snap = ForecastSnapshot(
        organization_id=org_id,
        product_id=None,
        horizon_days=horizon_days,
        window_start=bt.get("window_start") or utc_now().date(),
        window_end=bt.get("window_end") or utc_now().date(),
        actual_units=Decimal(str(bt.get("actual_units") or 0)).quantize(Decimal("0.01")),
        predicted_units=Decimal(str(bt.get("predicted_units") if bt.get("predicted_units") is not None else org_fc["predicted_total"])).quantize(Decimal("0.01")),
        mae=Decimal(str(bt["mae"])).quantize(Decimal("0.0001")) if bt.get("mae") is not None else None,
        wmape=Decimal(str(bt["wmape"])).quantize(Decimal("0.01")) if bt.get("wmape") is not None else None,
        confidence_level=bt["confidence"] if bt["evaluated"] else org_fc["confidence"],
        method_used=org_fc["method"],
    )
    db.session.add(snap)

    log_audit_event(
        action="ai.recommendations.refresh",
        entity_type="reorder_recommendation",
        user_id=user_id,
        organization_id=org_id,
        details=f"Synced {len(candidates)} reorder suggestion(s); confidence={snap.confidence_level}",
    )
    db.session.commit()
    return bundle
