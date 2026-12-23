from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Customer, Product, Sale
from app.services import create_sale_transaction, get_owned_or_404, get_store_settings

sales_bp = Blueprint("sales", __name__, url_prefix="/sales")


@sales_bp.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()
    payment_method = request.args.get("payment_method", "").strip()

    query = Sale.query.filter_by(user_id=current_user.id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Sale.invoice_number.ilike(like_term),
                Sale.customer_name_snapshot.ilike(like_term),
            )
        )
    if payment_method:
        query = query.filter(Sale.payment_method == payment_method)

    page = max(1, request.args.get("page", 1, type=int))
    pagination = (
        query.options(selectinload(Sale.items))
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
        .paginate(page=page, per_page=25, error_out=False)
    )
    return render_template(
        "sales/index.html",
        sales=pagination.items,
        pagination=pagination,
        search=search,
        payment_method=payment_method,
    )


@sales_bp.route("/new", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify({"success": False, "error": "Invalid JSON request body."}), 400
            items_payload = payload.get("items") or []
            customer_id = payload.get("customer_id") or None
            discount_type = payload.get("discount_type") or "fixed"
            discount_raw = payload.get("discount_value")
            if discount_raw is None or discount_raw == "":
                discount_raw = "0"
            payment_method = payload.get("payment_method") or "Cash"
            notes = payload.get("notes") or ""
        else:
            product_ids = request.form.getlist("product_id[]") or request.form.getlist("product_id")
            quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
            items_payload = [
                {"product_id": pid, "quantity": qty}
                for pid, qty in zip(product_ids, quantities)
                if str(pid).strip() and str(qty).strip()
            ]
            customer_id = request.form.get("customer_id") or None
            discount_type = request.form.get("discount_type") or "fixed"
            discount_raw = request.form.get("discount_value") or "0"
            payment_method = request.form.get("payment_method") or "Cash"
            notes = request.form.get("notes") or ""

        try:
            if isinstance(discount_raw, bool):
                raise InvalidOperation("Boolean discount")
            discount_val = Decimal(str(discount_raw))
        except (InvalidOperation, ValueError):
            msg = "Invalid discount value entered."
            if request.is_json:
                return jsonify({"success": False, "error": msg}), 400
            flash(msg, "danger")
            return redirect(url_for("sales.new"))

        try:
            if isinstance(customer_id, bool):
                raise ValueError("Invalid customer selection.")
            parsed_customer_id = int(customer_id) if customer_id is not None else None
            sale = create_sale_transaction(
                items_payload=items_payload,
                user_id=current_user.id,
                customer_id=parsed_customer_id,
                discount_type=discount_type,
                discount_value=discount_val,
                payment_method=payment_method,
                notes=notes,
            )
        except ValueError as exc:
            if request.is_json:
                return jsonify({"success": False, "error": str(exc)}), 400
            flash(str(exc), "danger")
            return redirect(url_for("sales.new"))

        if request.is_json:
            return jsonify(
                {
                    "success": True,
                    "sale_id": sale.id,
                    "invoice_number": sale.invoice_number,
                    "redirect_url": url_for("invoices.detail", sale_id=sale.id),
                }
            )

        flash(f"Sale completed! Invoice {sale.invoice_number} generated.", "success")
        return redirect(url_for("invoices.detail", sale_id=sale.id))

    products = (
        Product.query.filter(Product.user_id == current_user.id, Product.is_active.is_(True))
        .order_by(Product.name.asc())
        .all()
    )
    customers = Customer.query.filter_by(user_id=current_user.id).order_by(Customer.name.asc()).all()
    settings = get_store_settings(current_user.id)
    return render_template(
        "sales/new.html",
        products=products,
        customers=customers,
        settings=settings,
    )


@sales_bp.route("/<int:sale_id>")
@login_required
def detail(sale_id: int):
    sale = get_owned_or_404(Sale, sale_id, current_user.id)
    return redirect(url_for("invoices.detail", sale_id=sale.id))
