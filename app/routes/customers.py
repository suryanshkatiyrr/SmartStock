import csv
import io
from decimal import Decimal

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app.forms import CustomerForm, LedgerPaymentForm
from app.models import Customer, CustomerPayment, Sale, db
from app.services import log_audit_event
from app.services_phase3 import get_customer_statement, record_customer_payment, safe_csv_cell
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

customers_bp = Blueprint("customers", __name__, url_prefix="/customers")


@customers_bp.route("/")
@login_required
@require_permission("customers.view")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    due_only = request.args.get("due", "").strip() == "1"

    query = Customer.query.filter_by(organization_id=org_id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Customer.name.ilike(like_term),
                Customer.phone.ilike(like_term),
                Customer.email.ilike(like_term),
            )
        )

    all_matching = query.order_by(Customer.name.asc()).all()
    if due_only:
        all_matching = [c for c in all_matching if c.outstanding_balance > Decimal("0.00")]

    page = max(1, request.args.get("page", 1, type=int))
    per_page = 25
    total = len(all_matching)
    start_idx = (page - 1) * per_page
    customers = all_matching[start_idx : start_idx + per_page]

    class _SimplePagination:
        def __init__(self, items, page_num, per_p, total_count):
            self.items = items
            self.page = page_num
            self.per_page = per_p
            self.total = total_count
            self.pages = max(1, (total_count + per_p - 1) // per_p)
            self.has_prev = page_num > 1
            self.has_next = page_num < self.pages
            self.prev_num = page_num - 1
            self.next_num = page_num + 1

        def iter_pages(self, left_edge=1, right_edge=1, left_current=1, right_current=2):
            last = 0
            for num in range(1, self.pages + 1):
                if (
                    num <= left_edge
                    or (self.page - left_current <= num <= self.page + right_current)
                    or num > self.pages - right_edge
                ):
                    if last + 1 != num:
                        yield None
                    yield num
                    last = num

    pagination = _SimplePagination(customers, page, per_page, total)
    cust_ids = [c.id for c in customers]
    customer_stats = {}
    if cust_ids:
        stats_rows = (
            db.session.query(
                Sale.customer_id,
                func.count(Sale.id),
                func.coalesce(func.sum(Sale.total_amount), Decimal("0.00")),
            )
            .filter(Sale.organization_id == org_id, Sale.customer_id.in_(cust_ids))
            .group_by(Sale.customer_id)
            .all()
        )
        stat_map = {cid: {"orders": int(cnt), "spent": total_amt} for cid, cnt, total_amt in stats_rows}
        for c in customers:
            base = stat_map.get(c.id, {"orders": 0, "spent": Decimal("0.00")})
            customer_stats[c.id] = {
                "orders": base["orders"],
                "spent": base["spent"],
                "due": c.outstanding_balance,
            }

    return render_template(
        "customers/index.html",
        customers=customers,
        customer_stats=customer_stats,
        pagination=pagination,
        search=search,
        due_only=due_only,
    )


@customers_bp.route("/create", methods=["GET", "POST"])
@login_required
@require_permission("customers.write")
def create():
    org_id = get_current_org_id()
    form = CustomerForm()
    if form.validate_on_submit():
        customer = Customer(
            organization_id=org_id,
            user_id=current_user.id,
            name=form.name.data.strip(),
            phone=form.phone.data.strip(),
            email=(form.email.data or "").strip().lower(),
            address=(form.address.data or "").strip(),
            opening_balance=form.opening_balance.data if form.opening_balance.data is not None else Decimal("0.00"),
            credit_limit=form.credit_limit.data,
            notes=(form.notes.data or "").strip(),
        )
        db.session.add(customer)
        db.session.flush()
        log_audit_event(
            action="customer.create",
            entity_type="customer",
            user_id=current_user.id,
            organization_id=org_id,
            entity_id=customer.id,
            details=f"Created customer '{customer.name}'",
        )
        db.session.commit()
        flash(f"Customer '{customer.name}' added successfully.", "success")
        return redirect(url_for("customers.index"))

    return render_template("customers/form.html", form=form, customer=None, title="Add Customer")


@customers_bp.route("/<int:customer_id>")
@login_required
@require_permission("customers.view")
def detail(customer_id: int):
    org_id = get_current_org_id()
    customer = get_org_owned_or_404(Customer, customer_id, org_id)
    payment_form = LedgerPaymentForm()
    due_sales = [s for s in customer.sales if Decimal(s.due_amount or 0) > Decimal("0.00")]
    return render_template(
        "customers/detail.html",
        customer=customer,
        payment_form=payment_form,
        due_sales=due_sales,
    )


@customers_bp.route("/<int:customer_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("customers.write")
def edit(customer_id: int):
    org_id = get_current_org_id()
    customer = get_org_owned_or_404(Customer, customer_id, org_id)
    form = CustomerForm(obj=customer)
    if form.validate_on_submit():
        customer.name = form.name.data.strip()
        customer.phone = form.phone.data.strip()
        customer.email = (form.email.data or "").strip().lower()
        customer.address = (form.address.data or "").strip()
        customer.opening_balance = (
            form.opening_balance.data if form.opening_balance.data is not None else Decimal("0.00")
        )
        customer.credit_limit = form.credit_limit.data
        customer.notes = (form.notes.data or "").strip()
        db.session.commit()
        flash(f"Customer '{customer.name}' updated.", "success")
        return redirect(url_for("customers.detail", customer_id=customer.id))

    return render_template("customers/form.html", form=form, customer=customer, title="Edit Customer")


@customers_bp.route("/<int:customer_id>/payments", methods=["POST"])
@login_required
@require_permission("customers.write")
def add_payment(customer_id: int):
    org_id = get_current_org_id()
    customer = get_org_owned_or_404(Customer, customer_id, org_id)
    form = LedgerPaymentForm()
    if form.validate_on_submit():
        raw_sale_id = request.form.get("sale_id", type=int)
        try:
            record_customer_payment(
                customer_id=customer.id,
                org_id=org_id,
                user_id=current_user.id,
                amount=form.amount.data,
                payment_method=form.payment_method.data,
                sale_id=raw_sale_id if raw_sale_id else None,
                reference=form.reference.data or "",
                notes=form.notes.data or "",
            )
            flash("Customer Udhaar payment recorded.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
    else:
        for errs in form.errors.values():
            for err in errs:
                flash(err, "danger")
    return redirect(url_for("customers.detail", customer_id=customer.id))


@customers_bp.route("/<int:customer_id>/statement")
@login_required
@require_permission("customers.view")
def statement(customer_id: int):
    org_id = get_current_org_id()
    get_org_owned_or_404(Customer, customer_id, org_id)
    stmt = get_customer_statement(customer_id, org_id=org_id)
    return render_template("customers/statement.html", stmt=stmt)


@customers_bp.route("/<int:customer_id>/statement/csv")
@login_required
@require_permission("customers.view")
def statement_csv(customer_id: int):
    org_id = get_current_org_id()
    get_org_owned_or_404(Customer, customer_id, org_id)
    stmt = get_customer_statement(customer_id, org_id=org_id)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Customer Statement", safe_csv_cell(stmt["customer"].name), safe_csv_cell(stmt["customer"].phone)])
    writer.writerow(["Outstanding Balance", f"{stmt['outstanding']:.2f}"])
    writer.writerow([])
    writer.writerow(["Date", "Type", "Reference", "Debit (+)", "Credit (-)", "Balance"])
    for row in stmt["entries"]:
        writer.writerow(
            [
                row["date"].strftime("%Y-%m-%d %H:%M"),
                safe_csv_cell(row["type"]),
                safe_csv_cell(row["reference"]),
                f"{row['debit']:.2f}",
                f"{row['credit']:.2f}",
                f"{row['balance']:.2f}",
            ]
        )
    return Response(
        out.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=customer_{customer_id}_statement.csv"},
    )


@customers_bp.route("/<int:customer_id>/delete", methods=["POST"])
@login_required
@require_permission("customers.delete")
def delete(customer_id: int):
    org_id = get_current_org_id()
    customer = get_org_owned_or_404(Customer, customer_id, org_id)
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
        organization_id=org_id,
        entity_id=cid,
        details=f"Deleted customer '{name}'",
    )
    db.session.commit()
    flash(f"Customer '{name}' deleted.", "info")
    return redirect(url_for("customers.index"))
