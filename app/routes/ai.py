from decimal import Decimal

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.ai_engine import get_ai_intelligence_bundle, sync_reorder_recommendations
from app.models import Category, ForecastSnapshot, Product, ReorderRecommendation, db, utc_now
from app.services import create_purchase_entry, log_audit_event
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

ai_bp = Blueprint("ai", __name__, url_prefix="/ai")


def _parse_horizon(raw_val) -> int:
    try:
        h = int(raw_val)
    except (TypeError, ValueError):
        return 15
    return h if h in {7, 15, 30} else 15


@ai_bp.route("/")
@login_required
@require_permission("ai.view")
def index():
    org_id = get_current_org_id()
    horizon = _parse_horizon(request.args.get("horizon", 15))
    product_id = request.args.get("product_id", type=int)
    category_id = request.args.get("category_id", type=int)
    risk_filter = (request.args.get("risk") or "").strip().upper()

    if product_id:
        get_org_owned_or_404(Product, product_id, org_id)
    if category_id:
        get_org_owned_or_404(Category, category_id, org_id)

    # Ensure initial recommendations/snapshot exist cleanly on first visit
    existing_snap = ForecastSnapshot.query.filter_by(organization_id=org_id).first()
    if not existing_snap:
        sync_reorder_recommendations(org_id, current_user.id, horizon_days=horizon)

    bundle = get_ai_intelligence_bundle(
        org_id,
        horizon_days=horizon,
        product_id=product_id,
        category_id=category_id,
    )

    rec_query = ReorderRecommendation.query.filter_by(organization_id=org_id, status="PENDING")
    if risk_filter in {"CRITICAL", "HIGH", "MEDIUM"}:
        rec_query = rec_query.filter(ReorderRecommendation.risk_level == risk_filter)
    pending_recs = rec_query.order_by(
        ReorderRecommendation.suggested_qty.desc(), ReorderRecommendation.id.asc()
    ).all()

    recent_snapshots = (
        ForecastSnapshot.query.filter_by(organization_id=org_id)
        .order_by(ForecastSnapshot.created_at.desc(), ForecastSnapshot.id.desc())
        .limit(8)
        .all()
    )
    products = Product.query.filter_by(organization_id=org_id, is_active=True).order_by(Product.name.asc()).all()
    categories = Category.query.filter_by(organization_id=org_id).order_by(Category.name.asc()).all()

    return render_template(
        "ai/index.html",
        bundle=bundle,
        pending_recs=pending_recs,
        recent_snapshots=recent_snapshots,
        products=products,
        categories=categories,
        horizon=horizon,
        selected_product_id=product_id,
        selected_category_id=category_id,
        risk_filter=risk_filter,
    )


@ai_bp.route("/api/forecast")
@login_required
@require_permission("ai.view")
def api_forecast():
    org_id = get_current_org_id()
    raw_horizon = request.args.get("horizon", "15")
    try:
        horizon = int(raw_horizon)
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Horizon must be 7, 15, or 30 days."}), 400
    if horizon not in {7, 15, 30}:
        return jsonify({"success": False, "error": "Horizon must be 7, 15, or 30 days."}), 400

    product_id = request.args.get("product_id", type=int)
    category_id = request.args.get("category_id", type=int)
    if product_id:
        get_org_owned_or_404(Product, product_id, org_id)
    if category_id:
        get_org_owned_or_404(Category, category_id, org_id)

    bundle = get_ai_intelligence_bundle(
        org_id,
        horizon_days=horizon,
        product_id=product_id,
        category_id=category_id,
    )
    return jsonify(
        {
            "success": True,
            "horizon_days": horizon,
            "series": bundle["selected_series"],
            "predicted_total_units": bundle["predicted_total_units"],
            "health": bundle["health"],
        }
    )


@ai_bp.route("/api/insights")
@login_required
@require_permission("ai.view")
def api_insights():
    org_id = get_current_org_id()
    horizon = _parse_horizon(request.args.get("horizon", 15))
    bundle = get_ai_intelligence_bundle(org_id, horizon_days=horizon)
    return jsonify(
        {
            "success": True,
            "horizon_days": horizon,
            "health": bundle["health"],
            "insights": bundle["insights"],
            "reorder_candidates_count": len(bundle["reorder_candidates"]),
        }
    )


@ai_bp.route("/recommendations/refresh", methods=["POST"])
@login_required
@require_permission("ai.review")
def refresh_recommendations():
    org_id = get_current_org_id()
    horizon = _parse_horizon(request.form.get("horizon") or request.args.get("horizon") or 15)
    bundle = sync_reorder_recommendations(org_id, current_user.id, horizon_days=horizon)
    if request.is_json:
        return jsonify(
            {
                "success": True,
                "recommendations_count": len(bundle["reorder_candidates"]),
                "backtest": bundle["org_backtest"],
            }
        )
    flash("AI forecasts and reorder recommendations refreshed from latest data.", "success")
    return redirect(url_for("ai.index", horizon=horizon))


@ai_bp.route("/recommendations/<int:rec_id>/create-po", methods=["POST"])
@login_required
@require_permission("ai.review", "purchases.write")
def create_draft_po(rec_id: int):
    """
    Create a DRAFT Purchase Order from an AI recommendation for explicit user approval.
    Never auto-submits, auto-receives, or processes payments.
    """
    org_id = get_current_org_id()
    rec = get_org_owned_or_404(ReorderRecommendation, rec_id, org_id)
    if rec.status != "PENDING":
        flash("This reorder recommendation has already been reviewed.", "info")
        return redirect(url_for("ai.index"))
    if rec.suggested_qty <= 0:
        flash("Suggested quantity must be positive to create a draft PO.", "warning")
        return redirect(url_for("ai.index"))

    product = get_org_owned_or_404(Product, rec.product_id, org_id)
    supplier_name = rec.supplier.name if rec.supplier else "Preferred Supplier (Review Needed)"

    po = create_purchase_entry(
        items_payload=[
            {
                "product_id": product.id,
                "quantity": int(rec.suggested_qty),
                "unit_cost": str(product.purchase_price or "0.00"),
            }
        ],
        user_id=current_user.id,
        org_id=org_id,
        supplier_id=rec.supplier_id,
        supplier_name=supplier_name,
        status="DRAFT",
        paid_amount=Decimal("0.00"),
        notes=f"Created from AI Reorder Recommendation #{rec.id}: {rec.reason}",
    )

    rec.status = "APPROVED_PO"
    rec.linked_purchase_id = po.id
    rec.reviewed_by_id = current_user.id
    rec.reviewed_at = utc_now()
    log_audit_event(
        action="ai.recommendation.create_po",
        entity_type="reorder_recommendation",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=rec.id,
        details=f"Created DRAFT PO {po.purchase_number} for {product.sku} x{rec.suggested_qty}",
    )
    db.session.commit()

    if request.is_json:
        return jsonify(
            {
                "success": True,
                "purchase_id": po.id,
                "purchase_number": po.purchase_number,
                "redirect_url": url_for("purchases.detail", purchase_id=po.id),
            }
        )
    flash(
        f"Draft Purchase Order {po.purchase_number} created for {product.name} ({rec.suggested_qty} {product.unit}). Review and confirm when ready.",
        "success",
    )
    return redirect(url_for("purchases.detail", purchase_id=po.id))


@ai_bp.route("/recommendations/<int:rec_id>/dismiss", methods=["POST"])
@login_required
@require_permission("ai.review")
def dismiss_recommendation(rec_id: int):
    org_id = get_current_org_id()
    rec = get_org_owned_or_404(ReorderRecommendation, rec_id, org_id)
    if rec.status == "PENDING":
        rec.status = "DISMISSED"
        rec.reviewed_by_id = current_user.id
        rec.reviewed_at = utc_now()
        log_audit_event(
            action="ai.recommendation.dismiss",
            entity_type="reorder_recommendation",
            user_id=current_user.id,
            organization_id=org_id,
            entity_id=rec.id,
            details=f"Dismissed reorder suggestion for product ID {rec.product_id}",
        )
        db.session.commit()
        flash("Reorder recommendation dismissed.", "info")
    return redirect(url_for("ai.index"))
