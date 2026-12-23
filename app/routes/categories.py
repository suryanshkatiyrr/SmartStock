from flask import Blueprint, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from app.forms import CategoryForm
from app.models import Category, db
from app.services import get_owned_or_404

categories_bp = Blueprint("categories", __name__, url_prefix="/categories")


@categories_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    form = CategoryForm()
    if form.validate_on_submit():
        name = form.name.data.strip()
        existing = Category.query.filter(
            Category.user_id == current_user.id,
            Category.name.ilike(name),
        ).first()
        if existing:
            form.name.errors.append(f"Category '{name}' already exists.")
            flash(f"Category '{name}' already exists.", "warning")
        else:
            category = Category(
                user_id=current_user.id,
                name=name,
                description=(form.description.data or "").strip(),
                color=form.color.data or "#2563eb",
            )
            db.session.add(category)
            db.session.commit()
            flash(f"Category '{category.name}' added successfully.", "success")
            return redirect(url_for("categories.index"))

    categories = (
        Category.query.filter_by(user_id=current_user.id)
        .order_by(Category.name.asc())
        .all()
    )
    return render_template("categories/index.html", categories=categories, form=form)


@categories_bp.route("/<int:category_id>/edit", methods=["GET", "POST"])
@login_required
def edit(category_id: int):
    category = get_owned_or_404(Category, category_id, current_user.id)
    form = CategoryForm(obj=category)
    if form.validate_on_submit():
        name = form.name.data.strip()
        duplicate = Category.query.filter(
            Category.user_id == current_user.id,
            Category.name.ilike(name),
            Category.id != category.id,
        ).first()
        if duplicate:
            form.name.errors.append("Another category with this name already exists.")
        else:
            category.name = name
            category.description = (form.description.data or "").strip()
            category.color = form.color.data or "#2563eb"
            db.session.commit()
            flash(f"Category '{category.name}' updated.", "success")
            return redirect(url_for("categories.index"))

    return render_template("categories/edit.html", form=form, category=category)


@categories_bp.route("/<int:category_id>/delete", methods=["POST"])
@login_required
def delete(category_id: int):
    category = get_owned_or_404(Category, category_id, current_user.id)
    if category.products.count() > 0:
        flash(
            f"Cannot delete '{category.name}' because {category.products.count()} product(s) belong to it.",
            "danger",
        )
        return redirect(url_for("categories.index"))

    name = category.name
    db.session.delete(category)
    db.session.commit()
    flash(f"Category '{name}' deleted.", "info")
    return redirect(url_for("categories.index"))
