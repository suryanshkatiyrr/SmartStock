import csv
import io
from datetime import datetime

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.forms import ExpenseCategoryForm, ExpenseForm
from app.models import Expense, ExpenseCategory, db, utc_now
from app.services import log_audit_event
from app.services_phase3 import get_expense_summary, safe_csv_cell
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

expenses_bp = Blueprint("expenses", __name__, url_prefix="/expenses")


def _ensure_default_expense_categories(org_id: int, user_id: int) -> list[ExpenseCategory]:
    cats = ExpenseCategory.query.filter_by(organization_id=org_id).order_by(ExpenseCategory.name.asc()).all()
    if not cats:
        for name, color in [
            ("Rent & Utilities", "#2563eb"),
            ("Salaries & Wages", "#7c3aed"),
            ("Transport & Delivery", "#0ea5e9"),
            ("Packaging & Supplies", "#d97706"),
            ("Miscellaneous", "#64748b"),
        ]:
            db.session.add(ExpenseCategory(organization_id=org_id, user_id=user_id, name=name, color=color))
        db.session.commit()
        cats = ExpenseCategory.query.filter_by(organization_id=org_id).order_by(ExpenseCategory.name.asc()).all()
    return cats


def _parse_expense_period():
    period = request.args.get("period", "monthly").strip().lower()
    if period not in {"daily", "weekly", "monthly", "all", "custom"}:
        period = "monthly"
    start_str = request.args.get("start_date", "").strip()
    end_str = request.args.get("end_date", "").strip()
    start_dt = end_dt = None
    if period == "custom":
        if start_str and end_str:
            try:
                start_dt = datetime.strptime(start_str, "%Y-%m-%d").date()
                end_dt = datetime.strptime(end_str, "%Y-%m-%d").date()
            except ValueError:
                period = "monthly"
        else:
            period = "monthly"
    return period, start_dt, end_dt, start_str, end_str


@expenses_bp.route("/")
@login_required
@require_permission("expenses.view")
def index():
    org_id = get_current_org_id()
    categories = _ensure_default_expense_categories(org_id, current_user.id)
    period, start_dt, end_dt, start_str, end_str = _parse_expense_period()
    category_id = request.args.get("category_id", type=int)
    search = request.args.get("q", "").strip()

    summary = get_expense_summary(
        org_id, period=period, start_date=start_dt, end_date=end_dt, category_id=category_id
    )
    query = Expense.query.filter(
        Expense.organization_id == org_id,
        Expense.expense_date >= summary["range_start"],
        Expense.expense_date <= summary["range_end"],
    )
    if category_id:
        query = query.filter(Expense.expense_category_id == category_id)
    if search:
        like_term = f"%{search}%"
        query = query.filter(or_(Expense.title.ilike(like_term), Expense.reference.ilike(like_term)))

    page = max(1, request.args.get("page", 1, type=int))
    pagination = (
        query.order_by(Expense.expense_date.desc(), Expense.id.desc())
        .paginate(page=page, per_page=25, error_out=False)
    )

    cat_form = ExpenseCategoryForm()
    return render_template(
        "expenses/index.html",
        expenses=pagination.items,
        pagination=pagination,
        categories=categories,
        cat_form=cat_form,
        summary=summary,
        selected_category=category_id,
        search=search,
        start_date=start_str,
        end_date=end_str,
    )


@expenses_bp.route("/create", methods=["GET", "POST"])
@login_required
@require_permission("expenses.write")
def create():
    org_id = get_current_org_id()
    categories = _ensure_default_expense_categories(org_id, current_user.id)
    form = ExpenseForm(expense_date=utc_now().date())
    form.expense_category_id.choices = [(c.id, c.name) for c in categories]

    if form.validate_on_submit():
        cat = ExpenseCategory.query.filter_by(id=form.expense_category_id.data, organization_id=org_id).first()
        if not cat:
            form.expense_category_id.errors.append("Invalid expense category.")
        else:
            exp = Expense(
                organization_id=org_id,
                user_id=current_user.id,
                expense_category_id=cat.id,
                title=form.title.data.strip(),
                amount=form.amount.data,
                payment_method=form.payment_method.data,
                expense_date=form.expense_date.data,
                reference=(form.reference.data or "").strip(),
                notes=(form.notes.data or "").strip(),
            )
            db.session.add(exp)
            db.session.flush()
            log_audit_event(
                action="expense.create",
                entity_type="expense",
                user_id=current_user.id,
                organization_id=org_id,
                entity_id=exp.id,
                details=f"Recorded expense '{exp.title}' {exp.amount}",
            )
            db.session.commit()
            flash(f"Expense '{exp.title}' recorded.", "success")
            return redirect(url_for("expenses.index"))

    return render_template("expenses/form.html", form=form, expense=None, title="Record Expense")


@expenses_bp.route("/<int:expense_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("expenses.write")
def edit(expense_id: int):
    org_id = get_current_org_id()
    exp = get_org_owned_or_404(Expense, expense_id, org_id)
    categories = _ensure_default_expense_categories(org_id, current_user.id)
    form = ExpenseForm(obj=exp)
    form.expense_category_id.choices = [(c.id, c.name) for c in categories]

    if form.validate_on_submit():
        cat = ExpenseCategory.query.filter_by(id=form.expense_category_id.data, organization_id=org_id).first()
        if not cat:
            form.expense_category_id.errors.append("Invalid expense category.")
        else:
            exp.expense_category_id = cat.id
            exp.title = form.title.data.strip()
            exp.amount = form.amount.data
            exp.payment_method = form.payment_method.data
            exp.expense_date = form.expense_date.data
            exp.reference = (form.reference.data or "").strip()
            exp.notes = (form.notes.data or "").strip()
            db.session.commit()
            flash(f"Expense '{exp.title}' updated.", "success")
            return redirect(url_for("expenses.index"))

    return render_template("expenses/form.html", form=form, expense=exp, title="Edit Expense")


@expenses_bp.route("/<int:expense_id>/delete", methods=["POST"])
@login_required
@require_permission("expenses.delete")
def delete(expense_id: int):
    org_id = get_current_org_id()
    exp = get_org_owned_or_404(Expense, expense_id, org_id)
    eid = exp.id
    title = exp.title
    db.session.delete(exp)
    log_audit_event(
        action="expense.delete",
        entity_type="expense",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=eid,
        details=f"Deleted expense '{title}'",
    )
    db.session.commit()
    flash(f"Expense '{title}' deleted.", "info")
    return redirect(url_for("expenses.index"))


@expenses_bp.route("/categories", methods=["POST"])
@login_required
@require_permission("expenses.write")
def add_category():
    org_id = get_current_org_id()
    form = ExpenseCategoryForm()
    if form.validate_on_submit():
        name = form.name.data.strip()
        dup = ExpenseCategory.query.filter(
            ExpenseCategory.organization_id == org_id,
            ExpenseCategory.name.ilike(name),
        ).first()
        if dup:
            flash(f"Expense category '{name}' already exists.", "warning")
        else:
            db.session.add(
                ExpenseCategory(
                    organization_id=org_id,
                    user_id=current_user.id,
                    name=name,
                    color=form.color.data or "#dc2626",
                )
            )
            db.session.commit()
            flash(f"Expense category '{name}' added.", "success")
    return redirect(url_for("expenses.index"))


@expenses_bp.route("/export/csv")
@login_required
@require_permission("expenses.view")
def export_csv():
    org_id = get_current_org_id()
    period, start_dt, end_dt, _, _ = _parse_expense_period()
    category_id = request.args.get("category_id", type=int)
    summary = get_expense_summary(
        org_id, period=period, start_date=start_dt, end_date=end_dt, category_id=category_id
    )
    rows = Expense.query.filter(
        Expense.organization_id == org_id,
        Expense.expense_date >= summary["range_start"],
        Expense.expense_date <= summary["range_end"],
    )
    if category_id:
        rows = rows.filter(Expense.expense_category_id == category_id)
    expenses = rows.order_by(Expense.expense_date.desc()).all()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["SmartStock Expense Report", summary["period_label"]])
    writer.writerow(["Total Expenses", f"{summary['total_amount']:.2f}"])
    writer.writerow([])
    writer.writerow(["Date", "Title", "Category", "Payment Method", "Reference", "Amount", "Notes"])
    for e in expenses:
        writer.writerow(
            [
                e.expense_date.strftime("%Y-%m-%d"),
                safe_csv_cell(e.title),
                safe_csv_cell(e.category.name if e.category else ""),
                safe_csv_cell(e.payment_method),
                safe_csv_cell(e.reference or ""),
                f"{e.amount:.2f}",
                safe_csv_cell(e.notes or ""),
            ]
        )
    return Response(
        out.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=smartstock_{period}_expenses.csv"},
    )
