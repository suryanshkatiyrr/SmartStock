from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app.forms import LedgerPaymentForm, SupplierForm
from app.models import Purchase, Supplier, db
from app.services import log_audit_event
from app.services_phase3 import record_supplier_payment
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

suppliers_bp = Blueprint("suppliers", __name__, url_prefix="/suppliers")


@suppliers_bp.route("/")
@login_required
@require_permission("suppliers.view")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    query = Supplier.query.filter_by(organization_id=org_id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Supplier.name.ilike(like_term),
                Supplier.phone.ilike(like_term),
                Supplier.email.ilike(like_term),
                Supplier.tax_id.ilike(like_term),
            )
        )

    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Supplier.name.asc()).paginate(page=page, per_page=25, error_out=False)
    suppliers = pagination.items
    sup_ids = [s.id for s in suppliers]
    sup_stats = {}
    if sup_ids:
        rows = (
            db.session.query(
                Purchase.supplier_id,
                func.count(Purchase.id),
                func.coalesce(func.sum(Purchase.total_cost), Decimal("0.00")),
            )
            .filter(
                Purchase.organization_id == org_id,
                Purchase.status == "RECEIVED",
                Purchase.supplier_id.in_(sup_ids),
            )
            .group_by(Purchase.supplier_id)
            .all()
        )
        stat_map = {sid: {"orders": int(cnt), "total": total} for sid, cnt, total in rows}
        for s in suppliers:
            base = stat_map.get(s.id, {"orders": 0, "total": Decimal("0.00")})
            sup_stats[s.id] = {
                "orders": base["orders"],
                "total": base["total"],
                "due": s.outstanding_balance,
            }

    return render_template(
        "suppliers/index.html",
        suppliers=suppliers,
        sup_stats=sup_stats,
        pagination=pagination,
        search=search,
    )


@suppliers_bp.route("/create", methods=["GET", "POST"])
@login_required
@require_permission("suppliers.write")
def create():
    org_id = get_current_org_id()
    form = SupplierForm()
    if form.validate_on_submit():
        supplier = Supplier(
            organization_id=org_id,
            user_id=current_user.id,
            name=form.name.data.strip(),
            phone=form.phone.data.strip(),
            email=(form.email.data or "").strip().lower(),
            tax_id=(form.tax_id.data or "").strip(),
            lead_time_days=form.lead_time_days.data if form.lead_time_days.data is not None else 3,
            address=(form.address.data or "").strip(),
            opening_balance=form.opening_balance.data if form.opening_balance.data is not None else Decimal("0.00"),
            notes=(form.notes.data or "").strip(),
        )
        db.session.add(supplier)
        db.session.flush()
        log_audit_event(
            action="supplier.create",
            entity_type="supplier",
            user_id=current_user.id,
            organization_id=org_id,
            entity_id=supplier.id,
            details=f"Created supplier '{supplier.name}'",
        )
        db.session.commit()
        flash(f"Supplier '{supplier.name}' added successfully.", "success")
        return redirect(url_for("suppliers.index"))

    return render_template("suppliers/form.html", form=form, supplier=None, title="Add Supplier")


@suppliers_bp.route("/<int:supplier_id>")
@login_required
@require_permission("suppliers.view")
def detail(supplier_id: int):
    org_id = get_current_org_id()
    supplier = get_org_owned_or_404(Supplier, supplier_id, org_id)
    payment_form = LedgerPaymentForm()
    due_purchases = [
        p for p in supplier.purchases if p.status == "RECEIVED" and Decimal(p.due_amount or 0) > Decimal("0.00")
    ]
    return render_template(
        "suppliers/detail.html",
        supplier=supplier,
        payment_form=payment_form,
        due_purchases=due_purchases,
    )


@suppliers_bp.route("/<int:supplier_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("suppliers.write")
def edit(supplier_id: int):
    org_id = get_current_org_id()
    supplier = get_org_owned_or_404(Supplier, supplier_id, org_id)
    form = SupplierForm(obj=supplier)
    if form.validate_on_submit():
        supplier.name = form.name.data.strip()
        supplier.phone = form.phone.data.strip()
        supplier.email = (form.email.data or "").strip().lower()
        supplier.tax_id = (form.tax_id.data or "").strip()
        supplier.lead_time_days = form.lead_time_days.data if form.lead_time_days.data is not None else 3
        supplier.address = (form.address.data or "").strip()
        supplier.opening_balance = (
            form.opening_balance.data if form.opening_balance.data is not None else Decimal("0.00")
        )
        supplier.notes = (form.notes.data or "").strip()
        db.session.commit()
        flash(f"Supplier '{supplier.name}' updated.", "success")
        return redirect(url_for("suppliers.detail", supplier_id=supplier.id))

    return render_template("suppliers/form.html", form=form, supplier=supplier, title="Edit Supplier")


@suppliers_bp.route("/<int:supplier_id>/payments", methods=["POST"])
@login_required
@require_permission("suppliers.write")
def add_payment(supplier_id: int):
    org_id = get_current_org_id()
    supplier = get_org_owned_or_404(Supplier, supplier_id, org_id)
    form = LedgerPaymentForm()
    if form.validate_on_submit():
        raw_po_id = request.form.get("purchase_id", type=int)
        try:
            record_supplier_payment(
                supplier_id=supplier.id,
                org_id=org_id,
                user_id=current_user.id,
                amount=form.amount.data,
                payment_method=form.payment_method.data,
                purchase_id=raw_po_id if raw_po_id else None,
                reference=form.reference.data or "",
                notes=form.notes.data or "",
            )
            flash("Supplier payment recorded.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(err, "danger")
    return redirect(url_for("suppliers.detail", supplier_id=supplier.id))


@suppliers_bp.route("/<int:supplier_id>/delete", methods=["POST"])
@login_required
@require_permission("suppliers.delete")
def delete(supplier_id: int):
    org_id = get_current_org_id()
    supplier = get_org_owned_or_404(Supplier, supplier_id, org_id)
    if len(supplier.purchases) > 0:
        flash(
            f"Cannot delete '{supplier.name}' because {len(supplier.purchases)} purchase order(s) reference them.",
            "warning",
        )
        return redirect(url_for("suppliers.index"))

    sid = supplier.id
    name = supplier.name
    db.session.delete(supplier)
    log_audit_event(
        action="supplier.delete",
        entity_type="supplier",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=sid,
        details=f"Deleted supplier '{name}'",
    )
    db.session.commit()
    flash(f"Supplier '{name}' deleted.", "info")
    return redirect(url_for("suppliers.index"))
