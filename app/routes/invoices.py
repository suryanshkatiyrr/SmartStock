import io

from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Sale
from app.services import generate_invoice_pdf, get_store_settings, process_sale_return
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

invoices_bp = Blueprint("invoices", __name__, url_prefix="/invoices")


@invoices_bp.route("/")
@login_required
@require_permission("invoices.view", "pos.sell")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    query = Sale.query.filter_by(organization_id=org_id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Sale.invoice_number.ilike(like_term),
                Sale.customer_name_snapshot.ilike(like_term),
            )
        )
    page = max(1, request.args.get("page", 1, type=int))
    pagination = (
        query.options(selectinload(Sale.items))
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
        .paginate(page=page, per_page=25, error_out=False)
    )
    return render_template(
        "invoices/index.html",
        invoices=pagination.items,
        pagination=pagination,
        search=search,
    )


@invoices_bp.route("/<int:sale_id>")
@login_required
@require_permission("invoices.view", "pos.sell")
def detail(sale_id: int):
    org_id = get_current_org_id()
    sale = get_org_owned_or_404(Sale, sale_id, org_id)
    settings = get_store_settings(current_user.id, org_id=org_id)
    return render_template("invoices/detail.html", sale=sale, settings=settings)


@invoices_bp.route("/<int:sale_id>/print")
@login_required
@require_permission("invoices.view", "pos.sell")
def print_view(sale_id: int):
    org_id = get_current_org_id()
    sale = get_org_owned_or_404(Sale, sale_id, org_id)
    settings = get_store_settings(current_user.id, org_id=org_id)
    return render_template("invoices/print.html", sale=sale, settings=settings)


@invoices_bp.route("/<int:sale_id>/pdf")
@login_required
@require_permission("invoices.view", "pos.sell")
def download_pdf(sale_id: int):
    org_id = get_current_org_id()
    sale = get_org_owned_or_404(Sale, sale_id, org_id)
    settings = get_store_settings(current_user.id, org_id=org_id)
    pdf_bytes = generate_invoice_pdf(sale, settings)
    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{sale.invoice_number}.pdf",
    )


@invoices_bp.route("/<int:sale_id>/return", methods=["GET", "POST"])
@login_required
@require_permission("invoices.return")
def process_return(sale_id: int):
    org_id = get_current_org_id()
    sale = get_org_owned_or_404(Sale, sale_id, org_id)
    settings = get_store_settings(current_user.id, org_id=org_id)

    if request.method == "POST":
        if request.is_json:
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify({"success": False, "error": "Invalid JSON request body."}), 400
            items_payload = payload.get("items") or []
            reason = payload.get("reason") or ""
            refund_method = payload.get("refund_method") or "Cash"
        else:
            item_ids = request.form.getlist("sale_item_id[]") or request.form.getlist("sale_item_id")
            quantities = request.form.getlist("quantity[]") or request.form.getlist("quantity")
            items_payload = []
            for sid, qty in zip(item_ids, quantities):
                if str(sid).strip() and str(qty).strip() and int(qty) > 0:
                    items_payload.append({"sale_item_id": sid, "quantity": qty})
            reason = request.form.get("reason") or ""
            refund_method = request.form.get("refund_method") or "Cash"

        try:
            sale_return = process_sale_return(
                sale_id=sale.id,
                items_payload=items_payload,
                user_id=current_user.id,
                org_id=org_id,
                reason=reason,
                refund_method=refund_method,
            )
        except ValueError as exc:
            if request.is_json:
                return jsonify({"success": False, "error": str(exc)}), 400
            flash(str(exc), "danger")
            return redirect(url_for("invoices.process_return", sale_id=sale.id))

        if request.is_json:
            return jsonify(
                {
                    "success": True,
                    "return_id": sale_return.id,
                    "return_number": sale_return.return_number,
                    "total_refund": float(sale_return.total_refund),
                    "redirect_url": url_for("invoices.detail", sale_id=sale.id),
                }
            )

        flash(
            f"Sale return {sale_return.return_number} processed and stock restored.",
            "success",
        )
        return redirect(url_for("invoices.detail", sale_id=sale.id))

    return render_template("invoices/return.html", sale=sale, settings=settings)
