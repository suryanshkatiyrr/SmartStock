from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Customer, Product, Sale
from app.services import create_sale_transaction, get_store_settings
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

sales_bp = Blueprint("sales", __name__, url_prefix="/sales")


@sales_bp.route("/")
@login_required
@require_permission("invoices.view", "pos.sell")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    payment_method = request.args.get("payment_method", "").strip()

    query = Sale.query.filter_by(organization_id=org_id)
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
@require_permission("pos.sell")
def new():
    org_id = get_current_org_id()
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
            tax_raw = payload.get("tax_rate")
            payment_method = payload.get("payment_method") or "Cash"
            payments_payload = payload.get("payments")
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
            tax_raw = request.form.get("tax_rate")
            payment_method = request.form.get("payment_method") or "Cash"
            payments_payload = None
            notes = request.form.get("notes") or ""

        try:
            if isinstance(discount_raw, bool):
                raise InvalidOperation("Boolean discount")
            discount_val = Decimal(str(discount_raw))
            parsed_tax = None
            if tax_raw is not None and str(tax_raw).strip() != "":
                if isinstance(tax_raw, bool):
                    raise InvalidOperation("Boolean tax")
                parsed_tax = Decimal(str(tax_raw))
        except (InvalidOperation, ValueError):
            msg = "Invalid discount or tax value entered."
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
                org_id=org_id,
                customer_id=parsed_customer_id,
                discount_type=discount_type,
                discount_value=discount_val,
                tax_rate=parsed_tax,
                payment_method=payment_method,
                payments_payload=payments_payload,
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
        Product.query.filter(Product.organization_id == org_id, Product.is_active.is_(True))
        .order_by(Product.name.asc())
        .all()
    )
    customers = Customer.query.filter_by(organization_id=org_id).order_by(Customer.name.asc()).all()
    settings = get_store_settings(current_user.id, org_id=org_id)
    return render_template(
        "sales/new.html",
        products=products,
        customers=customers,
        settings=settings,
    )


@sales_bp.route("/<int:sale_id>")
@login_required
@require_permission("invoices.view", "pos.sell")
def detail(sale_id: int):
    org_id = get_current_org_id()
    sale = get_org_owned_or_404(Sale, sale_id, org_id)
    return redirect(url_for("invoices.detail", sale_id=sale.id))
