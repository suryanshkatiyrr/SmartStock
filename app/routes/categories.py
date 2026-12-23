from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import func

from app.forms import CategoryForm
from app.models import Category, Product, db
from app.services import log_audit_event
from app.tenancy import get_current_org_id, get_org_owned_or_404, has_permission, require_permission

categories_bp = Blueprint("categories", __name__, url_prefix="/categories")


def _populate_parent_choices(form: CategoryForm, org_id: int, exclude_id: int | None = None) -> None:
    cats = Category.query.filter_by(organization_id=org_id).order_by(Category.name.asc()).all()
    choices = [(0, "— None (Top-Level Category) —")]
    for c in cats:
        if exclude_id and c.id == exclude_id:
            continue
        choices.append((c.id, c.name))
    form.parent_id.choices = choices


@categories_bp.route("/", methods=["GET", "POST"])
@login_required
@require_permission("inventory.view", "inventory.write")
def index():
    org_id = get_current_org_id()
    form = CategoryForm()
    _populate_parent_choices(form, org_id)

    if request.method == "POST":
        if not has_permission("inventory.write"):
            abort(403)
        if form.validate_on_submit():
            name = form.name.data.strip()
            parent_id = form.parent_id.data if form.parent_id.data else None
            if parent_id:
                parent = Category.query.filter_by(id=parent_id, organization_id=org_id).first()
                if not parent:
                    form.parent_id.errors.append("Invalid parent category selected.")
                    parent_id = None
            existing = Category.query.filter(
                Category.organization_id == org_id,
                Category.name.ilike(name),
            ).first()
            if existing:
                form.name.errors.append(f"Category '{name}' already exists.")
                flash(f"Category '{name}' already exists.", "warning")
            elif not form.errors:
                category = Category(
                    organization_id=org_id,
                    user_id=current_user.id,
                    parent_id=parent_id,
                    name=name,
                    description=(form.description.data or "").strip(),
                    color=form.color.data or "#2563eb",
                )
                db.session.add(category)
                db.session.flush()
                log_audit_event(
                    action="category.create",
                    entity_type="category",
                    user_id=current_user.id,
                    organization_id=org_id,
                    entity_id=category.id,
                    details=f"Created category '{category.name}'",
                )
                db.session.commit()
                flash(f"Category '{category.name}' added successfully.", "success")
                return redirect(url_for("categories.index"))

    categories = (
        Category.query.filter_by(organization_id=org_id)
        .order_by(Category.name.asc())
        .all()
    )
    product_counts = dict(
        db.session.query(Product.category_id, func.count(Product.id))
        .filter(Product.organization_id == org_id)
        .group_by(Product.category_id)
        .all()
    )
    return render_template(
        "categories/index.html",
        categories=categories,
        product_counts=product_counts,
        form=form,
    )


@categories_bp.route("/<int:category_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("inventory.write")
def edit(category_id: int):
    org_id = get_current_org_id()
    category = get_org_owned_or_404(Category, category_id, org_id)
    form = CategoryForm(obj=category)
    _populate_parent_choices(form, org_id, exclude_id=category.id)
    if request.method == "GET":
        form.parent_id.data = category.parent_id or 0

    if form.validate_on_submit():
        name = form.name.data.strip()
        parent_id = form.parent_id.data if form.parent_id.data else None
        if parent_id == category.id:
            form.parent_id.errors.append("A category cannot be its own parent.")
        elif parent_id and not Category.query.filter_by(id=parent_id, organization_id=org_id).first():
            form.parent_id.errors.append("Invalid parent category selected.")

        duplicate = Category.query.filter(
            Category.organization_id == org_id,
            Category.name.ilike(name),
            Category.id != category.id,
        ).first()
        if duplicate:
            form.name.errors.append("Another category with this name already exists.")

        if not form.errors:
            category.name = name
            category.parent_id = parent_id
            category.description = (form.description.data or "").strip()
            category.color = form.color.data or "#2563eb"
            db.session.commit()
            flash(f"Category '{category.name}' updated.", "success")
            return redirect(url_for("categories.index"))

    return render_template("categories/edit.html", form=form, category=category)


@categories_bp.route("/<int:category_id>/delete", methods=["POST"])
@login_required
@require_permission("inventory.delete")
def delete(category_id: int):
    org_id = get_current_org_id()
    category = get_org_owned_or_404(Category, category_id, org_id)
    prod_count = Product.query.filter_by(organization_id=org_id, category_id=category.id).count()
    sub_count = Category.query.filter_by(organization_id=org_id, parent_id=category.id).count()
    if prod_count > 0:
        flash(
            f"Cannot delete '{category.name}' because {prod_count} product(s) belong to it.",
            "danger",
        )
        return redirect(url_for("categories.index"))
    if sub_count > 0:
        flash(
            f"Cannot delete '{category.name}' because {sub_count} subcategory(s) belong to it.",
            "danger",
        )
        return redirect(url_for("categories.index"))

    cid = category.id
    name = category.name
    db.session.delete(category)
    log_audit_event(
        action="category.delete",
        entity_type="category",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=cid,
        details=f"Deleted category '{name}'",
    )
    db.session.commit()
    flash(f"Category '{name}' deleted.", "info")
    return redirect(url_for("categories.index"))
