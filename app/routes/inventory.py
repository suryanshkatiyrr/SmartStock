from datetime import timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.forms import StockAdjustmentForm
from app.models import Product, ProductBatch, StockMovement, utc_now
from app.services import adjust_product_stock, get_store_settings
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

inventory_bp = Blueprint("inventory", __name__, url_prefix="/inventory")


@inventory_bp.route("/")
@login_required
@require_permission("inventory.view")
def index():
    org_id = get_current_org_id()
    movement_filter = request.args.get("type", "").strip().upper()
    product_filter = request.args.get("product_id", type=int)
    search = request.args.get("q", "").strip()

    settings = get_store_settings(current_user.id, org_id=org_id)
    products = (
        Product.query.filter_by(organization_id=org_id)
        .order_by(Product.quantity.asc(), Product.name.asc())
        .all()
    )
    low_stock = (
        [p for p in products if 0 < p.quantity <= p.min_stock_level]
        if settings.enable_low_stock_alerts
        else []
    )
    out_of_stock = (
        [p for p in products if p.quantity <= 0]
        if settings.enable_out_of_stock_alerts
        else []
    )
    in_stock = [p for p in products if p.quantity > p.min_stock_level]

    today = utc_now().date()
    soon_cutoff = today + timedelta(days=30)
    expiring_batches = (
        ProductBatch.query.filter(
            ProductBatch.organization_id == org_id,
            ProductBatch.quantity > 0,
            ProductBatch.expiry_date.isnot(None),
            ProductBatch.expiry_date <= soon_cutoff,
        )
        .order_by(ProductBatch.expiry_date.asc())
        .all()
    )

    form = StockAdjustmentForm()
    form.product_id.choices = [(p.id, f"{p.sku} - {p.name} (Stock: {p.quantity} {p.unit})") for p in products]

    mv_query = StockMovement.query.filter_by(organization_id=org_id)
    if movement_filter in {"PURCHASE", "PURCHASE_RETURN", "SALE", "RETURN", "IN", "OUT", "ADJUSTMENT", "INITIAL"}:
        mv_query = mv_query.filter(StockMovement.movement_type == movement_filter)
    if product_filter:
        owned_product = get_org_owned_or_404(Product, product_filter, org_id)
        form.product_id.data = owned_product.id
        mv_query = mv_query.filter(StockMovement.product_id == owned_product.id)
    if search:
        like_term = f"%{search}%"
        mv_query = mv_query.filter(
            or_(
                StockMovement.product_name.ilike(like_term),
                StockMovement.product_sku.ilike(like_term),
                StockMovement.reference.ilike(like_term),
                StockMovement.reason.ilike(like_term),
            )
        )

    movements = mv_query.order_by(StockMovement.created_at.desc(), StockMovement.id.desc()).limit(150).all()

    return render_template(
        "inventory/index.html",
        products=products,
        low_stock=low_stock,
        out_of_stock=out_of_stock,
        expiring_batches=expiring_batches,
        today_date=today,
        in_stock_count=len(in_stock),
        movements=movements,
        form=form,
        movement_filter=movement_filter,
        product_filter=product_filter,
        search=search,
        settings=settings,
    )


@inventory_bp.route("/adjust", methods=["POST"])
@login_required
@require_permission("inventory.write")
def adjust():
    org_id = get_current_org_id()
    products = Product.query.filter_by(organization_id=org_id).order_by(Product.name.asc()).all()
    form = StockAdjustmentForm()
    form.product_id.choices = [(p.id, f"{p.sku} - {p.name}") for p in products]

    if not form.validate_on_submit():
        raw_pid = request.form.get("product_id", type=int)
        if raw_pid:
            get_org_owned_or_404(Product, raw_pid, org_id)
        for field, errors in form.errors.items():
            for err in errors:
                flash(f"{field}: {err}", "danger")
        return redirect(url_for("inventory.index"))

    product = get_org_owned_or_404(Product, form.product_id.data, org_id)
    try:
        movement = adjust_product_stock(
            product=product,
            movement_type=form.movement_type.data,
            quantity=int(form.quantity.data),
            reason=form.reason.data,
            user_id=current_user.id,
            org_id=org_id,
            reference=form.reference.data or "",
        )
        flash(
            f"Stock updated for '{product.name}': {movement.previous_quantity} -> {movement.new_quantity} {product.unit}(s).",
            "success",
        )
    except ValueError as exc:
        flash(str(exc), "danger")

    return redirect(url_for("inventory.index"))
