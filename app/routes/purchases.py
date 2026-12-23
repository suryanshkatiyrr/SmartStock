from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Product, Purchase
from app.services import create_purchase_entry, get_owned_or_404, get_store_settings

purchases_bp = Blueprint("purchases", __name__, url_prefix="/purchases")


@purchases_bp.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()
    query = Purchase.query.filter_by(user_id=current_user.id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Purchase.purchase_number.ilike(like_term),
                Purchase.supplier_name.ilike(like_term),
                Purchase.supplier_invoice.ilike(like_term),
            )
        )
    page = max(1, request.args.get("page", 1, type=int))
    pagination = (
        query.options(selectinload(Purchase.items))
        .order_by(Purchase.purchase_date.desc(), Purchase.id.desc())
        .paginate(page=page, per_page=25, error_out=False)
    )
    return render_template(
        "purchases/index.html",
        purchases=pagination.items,
        pagination=pagination,
        search=search,
    )


@purchases_bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify({"success": False, "error": "Invalid JSON request body."}), 400
            items_payload = payload.get("items") or []
            supplier_name = payload.get("supplier_name") or ""
            supplier_invoice = payload.get("supplier_invoice") or ""
            notes = payload.get("notes") or ""
            update_cost_price = bool(payload.get("update_cost_price", False))
        else:
            product_ids = request.form.getlist("product_id[]") or request.form.getlist("product_id")
            quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
            unit_costs = request.form.getlist("unit_cost[]") or request.form.getlist("unit_cost")
            items_payload = []
            for idx, (pid, qty) in enumerate(zip(product_ids, quantities)):
                if str(pid).strip() and str(qty).strip():
                    cost_val = unit_costs[idx] if idx < len(unit_costs) else "0"
                    items_payload.append({"product_id": pid, "quantity": qty, "unit_cost": cost_val})
            supplier_name = request.form.get("supplier_name") or ""
            supplier_invoice = request.form.get("supplier_invoice") or ""
            notes = request.form.get("notes") or ""
            update_cost_price = request.form.get("update_cost_price") in {"on", "true", "1", "y"}

        try:
            purchase = create_purchase_entry(
                items_payload=items_payload,
                user_id=current_user.id,
                supplier_name=supplier_name,
                supplier_invoice=supplier_invoice,
                notes=notes,
                update_cost_price=update_cost_price,
            )
        except ValueError as exc:
            if request.is_json:
                return jsonify({"success": False, "error": str(exc)}), 400
            flash(str(exc), "danger")
            return redirect(url_for("purchases.new"))

        if request.is_json:
            return jsonify(
                {
                    "success": True,
                    "purchase_id": purchase.id,
                    "purchase_number": purchase.purchase_number,
                    "redirect_url": url_for("purchases.detail", purchase_id=purchase.id),
                }
            )

        flash(f"Purchase entry {purchase.purchase_number} saved and stock updated.", "success")
        return redirect(url_for("purchases.detail", purchase_id=purchase.id))

    products = Product.query.filter_by(user_id=current_user.id).order_by(Product.name.asc()).all()
    settings = get_store_settings(current_user.id)
    preselect_id = request.args.get("product_id", type=int)
    return render_template(
        "purchases/new.html",
        products=products,
        settings=settings,
        preselect_id=preselect_id,
    )


@purchases_bp.route("/<int:purchase_id>")
@login_required
def detail(purchase_id: int):
    purchase = get_owned_or_404(Purchase, purchase_id, current_user.id)
    settings = get_store_settings(current_user.id)
    return render_template("purchases/detail.html", purchase=purchase, settings=settings)
