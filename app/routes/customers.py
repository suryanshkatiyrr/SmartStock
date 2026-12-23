from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app.forms import CustomerForm
from app.models import Customer, Sale, db
from app.services import get_owned_or_404, log_audit_event

customers_bp = Blueprint("customers", __name__, url_prefix="/customers")


@customers_bp.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()
    query = Customer.query.filter_by(user_id=current_user.id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Customer.name.ilike(like_term),
                Customer.phone.ilike(like_term),
                Customer.email.ilike(like_term),
            )
        )
    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.order_by(Customer.name.asc()).paginate(page=page, per_page=25, error_out=False)
    customers = pagination.items
    cust_ids = [c.id for c in customers]
    customer_stats = {}
    if cust_ids:
        stats_rows = (
            db.session.query(
                Sale.customer_id,
                func.count(Sale.id),
                func.coalesce(func.sum(Sale.total_amount), Decimal("0.00")),
            )
            .filter(Sale.user_id == current_user.id, Sale.customer_id.in_(cust_ids))
            .group_by(Sale.customer_id)
            .all()
        )
        customer_stats = {
            cid: {"orders": int(cnt), "spent": total}
            for cid, cnt, total in stats_rows
        }
    return render_template(
        "customers/index.html",
        customers=customers,
        customer_stats=customer_stats,
        pagination=pagination,
        search=search,
    )


@customers_bp.route("/create", methods=["GET", "POST"])
@login_required
def create():
    form = CustomerForm()
    if form.validate_on_submit():
        customer = Customer(
            user_id=current_user.id,
            name=form.name.data.strip(),
            phone=form.phone.data.strip(),
            email=(form.email.data or "").strip().lower(),
            address=(form.address.data or "").strip(),
            notes=(form.notes.data or "").strip(),
        )
        db.session.add(customer)
        db.session.commit()
        flash(f"Customer '{customer.name}' added successfully.", "success")
        return redirect(url_for("customers.index"))

    return render_template("customers/form.html", form=form, customer=None, title="Add Customer")


@customers_bp.route("/<int:customer_id>")
@login_required
def detail(customer_id: int):
    customer = get_owned_or_404(Customer, customer_id, current_user.id)
    return render_template("customers/detail.html", customer=customer)


@customers_bp.route("/<int:customer_id>/edit", methods=["GET", "POST"])
@login_required
def edit(customer_id: int):
    customer = get_owned_or_404(Customer, customer_id, current_user.id)
    form = CustomerForm(obj=customer)
    if form.validate_on_submit():
        customer.name = form.name.data.strip()
        customer.phone = form.phone.data.strip()
        customer.email = (form.email.data or "").strip().lower()
        customer.address = (form.address.data or "").strip()
        customer.notes = (form.notes.data or "").strip()
        db.session.commit()
        flash(f"Customer '{customer.name}' updated.", "success")
        return redirect(url_for("customers.detail", customer_id=customer.id))

    return render_template("customers/form.html", form=form, customer=customer, title="Edit Customer")


@customers_bp.route("/<int:customer_id>/delete", methods=["POST"])
@login_required
def delete(customer_id: int):
    customer = get_owned_or_404(Customer, customer_id, current_user.id)
    if customer.orders_count > 0:
        flash(
            f"Cannot delete '{customer.name}' because they have {customer.orders_count} recorded purchase(s).",
            "warning",
        )
        return redirect(url_for("customers.index"))

    cid = customer.id
    name = customer.name
    db.session.delete(customer)
    log_audit_event(
        action="customer.delete",
        entity_type="customer",
        user_id=current_user.id,
        entity_id=cid,
        details=f"Deleted customer '{name}'",
    )
    db.session.commit()
    flash(f"Customer '{name}' deleted.", "info")
    return redirect(url_for("customers.index"))
