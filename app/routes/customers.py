from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.forms import CustomerForm
from app.models import Customer, db
from app.services import get_owned_or_404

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
    customers = query.order_by(Customer.name.asc()).all()
    return render_template("customers/index.html", customers=customers, search=search)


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

    name = customer.name
    db.session.delete(customer)
    db.session.commit()
    flash(f"Customer '{name}' deleted.", "info")
    return redirect(url_for("customers.index"))
