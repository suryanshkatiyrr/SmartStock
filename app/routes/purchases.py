from datetime import datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Product, Purchase, Supplier
from app.services import create_purchase_entry, get_store_settings
from app.services_phase3 import process_purchase_return, receive_purchase_order
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

purchases_bp = Blueprint("purchases", __name__, url_prefix="/purchases")


@purchases_bp.route("/")
@login_required
@require_permission("purchases.view")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    status_filter = request.args.get("status", "").strip().upper()
    query = Purchase.query.filter_by(organization_id=org_id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Purchase.purchase_number.ilike(like_term),
                Purchase.supplier_name.ilike(like_term),
                Purchase.supplier_invoice.ilike(like_term),
            )
        )
    if status_filter in {"DRAFT", "ORDERED", "RECEIVED", "CANCELLED"}:
        query = query.filter(Purchase.status == status_filter)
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
        status_filter=status_filter,
    )


@purchases_bp.route("/new", methods=["GET", "POST"])
@login_required
@require_permission("purchases.write")
def new():
    org_id = get_current_org_id()
    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify({"success": False, "error": "Invalid JSON request body."}), 400
            items_payload = payload.get("items") or []
            supplier_id = payload.get("supplier_id") or None
            supplier_name = payload.get("supplier_name") or ""
            supplier_invoice = payload.get("supplier_invoice") or ""
            status = (payload.get("status") or "RECEIVED").upper()
            paid_raw = payload.get("paid_amount")
            expected_raw = payload.get("expected_date") or ""
            notes = payload.get("notes") or ""
            update_cost_price = bool(payload.get("update_cost_price", False))
        else:
            product_ids = request.form.getlist("product_id[]") or request.form.getlist("product_id")
            quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
            unit_costs = request.form.getlist("unit_cost[]") or request.form.getlist("unit_cost")
            batch_nos = request.form.getlist("batch_number[]") or request.form.getlist("batch_number")
            exp_dates = request.form.getlist("expiry_date[]") or request.form.getlist("expiry_date")
            items_payload = []
            for idx, (pid, qty) in enumerate(zip(product_ids, quantities)):
                if str(pid).strip() and str(qty).strip():
                    cost_val = unit_costs[idx] if idx < len(unit_costs) else "0"
                    b_val = batch_nos[idx] if idx < len(batch_nos) else ""
                    e_val = exp_dates[idx] if idx < len(exp_dates) else ""
                    items_payload.append(
                        {
                            "product_id": pid,
                            "quantity": qty,
                            "unit_cost": cost_val,
                            "batch_number": b_val,
                            "expiry_date": e_val or None,
                        }
                    )
            supplier_id = request.form.get("supplier_id") or None
            supplier_name = request.form.get("supplier_name") or ""
            supplier_invoice = request.form.get("supplier_invoice") or ""
            status = (request.form.get("status") or "RECEIVED").upper()
            paid_raw = request.form.get("paid_amount")
            expected_raw = request.form.get("expected_date") or ""
            notes = request.form.get("notes") or ""
            update_cost_price = request.form.get("update_cost_price") in {"on", "true", "1", "y"}

        paid_amount = None
        if paid_raw is not None and str(paid_raw).strip() != "":
            try:
                paid_amount = Decimal(str(paid_raw))
            except (InvalidOperation, ValueError):
                msg = "Invalid paid amount."
                if request.is_json:
                    return jsonify({"success": False, "error": msg}), 400
                flash(msg, "danger")
                return redirect(url_for("purchases.new"))

        expected_date = None
        if expected_raw and str(expected_raw).strip():
            try:
                expected_date = datetime.strptime(str(expected_raw).strip(), "%Y-%m-%d").date()
            except ValueError:
                msg = "Expected date must use YYYY-MM-DD format."
                if request.is_json:
                    return jsonify({"success": False, "error": msg}), 400
                flash(msg, "danger")
                return redirect(url_for("purchases.new"))

        try:
            parsed_sup_id = int(supplier_id) if supplier_id else None
            purchase = create_purchase_entry(
                items_payload=items_payload,
                user_id=current_user.id,
                org_id=org_id,
                supplier_id=parsed_sup_id,
                supplier_name=supplier_name,
                supplier_invoice=supplier_invoice,
                status=status,
                paid_amount=paid_amount,
                expected_date=expected_date,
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

        msg = (
            f"Purchase entry {purchase.purchase_number} saved and stock updated."
            if purchase.status == "RECEIVED"
            else f"Purchase order {purchase.purchase_number} created ({purchase.status})."
        )
        flash(msg, "success")
        return redirect(url_for("purchases.detail", purchase_id=purchase.id))

    products = Product.query.filter_by(organization_id=org_id).order_by(Product.name.asc()).all()
    suppliers = Supplier.query.filter_by(organization_id=org_id).order_by(Supplier.name.asc()).all()
    settings = get_store_settings(current_user.id, org_id=org_id)
    preselect_id = request.args.get("product_id", type=int)
    preselect_sup_id = request.args.get("supplier_id", type=int)
    return render_template(
        "purchases/new.html",
        products=products,
        suppliers=suppliers,
        settings=settings,
        preselect_id=preselect_id,
        preselect_sup_id=preselect_sup_id,
    )


@purchases_bp.route("/<int:purchase_id>")
@login_required
@require_permission("purchases.view")
def detail(purchase_id: int):
    org_id = get_current_org_id()
    purchase = get_org_owned_or_404(Purchase, purchase_id, org_id)
    return render_template("purchases/detail.html", purchase=purchase)


@purchases_bp.route("/<int:purchase_id>/receive", methods=["POST"])
@login_required
@require_permission("purchases.write")
def receive(purchase_id: int):
    org_id = get_current_org_id()
    get_org_owned_or_404(Purchase, purchase_id, org_id)
    try:
        po = receive_purchase_order(purchase_id, org_id=org_id, user_id=current_user.id)
        flash(f"Purchase order {po.purchase_number} received and inventory updated.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("purchases.detail", purchase_id=purchase_id))


@purchases_bp.route("/<int:purchase_id>/return", methods=["GET", "POST"])
@login_required
@require_permission("purchases.return")
def process_return(purchase_id: int):
    org_id = get_current_org_id()
    purchase = get_org_owned_or_404(Purchase, purchase_id, org_id)

    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True) or {}
            items_payload = payload.get("items") or []
            reason = payload.get("reason") or ""
        else:
            item_ids = request.form.getlist("purchase_item_id[]") or request.form.getlist("purchase_item_id")
            quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
            items_payload = [
                {"purchase_item_id": pi_id, "quantity": qty}
                for pi_id, qty in zip(item_ids, quantities)
                if str(pi_id).strip() and str(qty).strip() and int(qty) > 0
            ]
            reason = request.form.get("reason") or ""

        try:
            po_ret = process_purchase_return(
                purchase_id=purchase.id,
                items_payload=items_payload,
                org_id=org_id,
                user_id=current_user.id,
                reason=reason,
            )
            if request.is_json:
                return jsonify(
                    {
                        "success": True,
                        "return_id": po_ret.id,
                        "return_number": po_ret.return_number,
                        "total_credit": float(po_ret.total_credit),
                    }
                )
            flash(f"Purchase return {po_ret.return_number} processed and stock deducted.", "success")
            return redirect(url_for("purchases.detail", purchase_id=purchase.id))
        except ValueError as exc:
            if request.is_json:
                return jsonify({"success": False, "error": str(exc)}), 400
            flash(str(exc), "danger")
            return redirect(url_for("purchases.process_return", purchase_id=purchase.id))

    return render_template("purchases/return.html", purchase=purchase)
