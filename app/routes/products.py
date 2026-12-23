from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from app.forms import ProductForm
from app.models import Category, Product, StockMovement, db
from app.services import get_owned_or_404, get_store_settings, log_audit_event

products_bp = Blueprint("products", __name__, url_prefix="/products")


def _populate_category_choices(form: ProductForm, user_id: int) -> None:
    categories = Category.query.filter_by(user_id=user_id).order_by(Category.name.asc()).all()
    form.category_id.choices = [(c.id, c.name) for c in categories]


@products_bp.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()
    category_id = request.args.get("category_id", type=int)
    stock_filter = request.args.get("stock", "").strip()
    sort_by = request.args.get("sort", "name_asc")

    query = Product.query.options(joinedload(Product.category)).join(Category).filter(Product.user_id == current_user.id)

    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Product.name.ilike(like_term),
                Product.sku.ilike(like_term),
                Product.description.ilike(like_term),
            )
        )

    if category_id:
        query = query.filter(Product.category_id == category_id)

    if stock_filter == "low":
        query = query.filter(Product.quantity > 0, Product.quantity <= Product.min_stock_level)
    elif stock_filter == "out":
        query = query.filter(Product.quantity <= 0)
    elif stock_filter == "in":
        query = query.filter(Product.quantity > Product.min_stock_level)

    sort_options = {
        "name_asc": Product.name.asc(),
        "name_desc": Product.name.desc(),
        "price_asc": Product.selling_price.asc(),
        "price_desc": Product.selling_price.desc(),
        "qty_asc": Product.quantity.asc(),
        "qty_desc": Product.quantity.desc(),
        "newest": Product.created_at.desc(),
    }
    query = query.order_by(sort_options.get(sort_by, Product.name.asc()))

    page = max(1, request.args.get("page", 1, type=int))
    pagination = query.paginate(page=page, per_page=25, error_out=False)
    products = pagination.items
    categories = Category.query.filter_by(user_id=current_user.id).order_by(Category.name.asc()).all()

    return render_template(
        "products/index.html",
        products=products,
        pagination=pagination,
        categories=categories,
        search=search,
        selected_category=category_id,
        stock_filter=stock_filter,
        sort_by=sort_by,
    )


@products_bp.route("/create", methods=["GET", "POST"])
@login_required
def create():
    categories = Category.query.filter_by(user_id=current_user.id).order_by(Category.name.asc()).all()
    if not categories:
        flash("Please create at least one category before adding products.", "warning")
        return redirect(url_for("categories.index"))

    settings = get_store_settings(current_user.id)
    form = ProductForm(min_stock_level=settings.default_min_stock)
    _populate_category_choices(form, current_user.id)

    if form.validate_on_submit():
        sku = form.sku.data.strip().upper()
        category = Category.query.filter_by(id=form.category_id.data, user_id=current_user.id).first()
        if not category:
            form.category_id.errors.append("Invalid category selected.")
        elif Product.query.filter_by(user_id=current_user.id, sku=sku).first():
            form.sku.errors.append("A product with this SKU already exists in your catalog.")
        elif form.selling_price.data < 0 or form.purchase_price.data < 0:
            flash("Prices cannot be negative.", "danger")
        elif form.quantity.data < 0 or form.min_stock_level.data < 0:
            flash("Stock quantities cannot be negative.", "danger")
        else:
            product = Product(
                user_id=current_user.id,
                sku=sku,
                name=form.name.data.strip(),
                category_id=category.id,
                purchase_price=form.purchase_price.data,
                selling_price=form.selling_price.data,
                quantity=form.quantity.data,
                min_stock_level=form.min_stock_level.data,
                description=(form.description.data or "").strip(),
                is_active=form.is_active.data,
            )
            db.session.add(product)
            db.session.flush()

            if product.quantity > 0:
                db.session.add(
                    StockMovement(
                        product_id=product.id,
                        product_sku=product.sku,
                        product_name=product.name,
                        user_id=current_user.id,
                        movement_type="INITIAL",
                        quantity_change=product.quantity,
                        previous_quantity=0,
                        new_quantity=product.quantity,
                        reason="Initial stock on product creation",
                        reference="NEW-PRODUCT",
                    )
                )

            db.session.commit()
            flash(f"Product '{product.name}' ({product.sku}) created successfully.", "success")
            return redirect(url_for("products.index"))

    return render_template("products/form.html", form=form, product=None, title="Add New Product")


@products_bp.route("/<int:product_id>/edit", methods=["GET", "POST"])
@login_required
def edit(product_id: int):
    product = get_owned_or_404(Product, product_id, current_user.id)
    form = ProductForm(obj=product)
    _populate_category_choices(form, current_user.id)

    if form.validate_on_submit():
        sku = form.sku.data.strip().upper()
        category = Category.query.filter_by(id=form.category_id.data, user_id=current_user.id).first()
        duplicate = Product.query.filter(
            Product.user_id == current_user.id,
            Product.sku == sku,
            Product.id != product.id,
        ).first()
        if not category:
            form.category_id.errors.append("Invalid category selected.")
        elif duplicate:
            form.sku.errors.append("Another product in your catalog already uses this SKU.")
        elif form.selling_price.data < 0 or form.purchase_price.data < 0:
            flash("Prices cannot be negative.", "danger")
        elif form.quantity.data < 0 or form.min_stock_level.data < 0:
            flash("Stock quantities cannot be negative.", "danger")
        else:
            old_qty = product.quantity
            new_qty = form.quantity.data

            product.sku = sku
            product.name = form.name.data.strip()
            product.category_id = category.id
            product.purchase_price = form.purchase_price.data
            product.selling_price = form.selling_price.data
            product.quantity = new_qty
            product.min_stock_level = form.min_stock_level.data
            product.description = (form.description.data or "").strip()
            product.is_active = form.is_active.data

            if new_qty != old_qty:
                db.session.add(
                    StockMovement(
                        product_id=product.id,
                        product_sku=product.sku,
                        product_name=product.name,
                        user_id=current_user.id,
                        movement_type="ADJUSTMENT",
                        quantity_change=new_qty - old_qty,
                        previous_quantity=old_qty,
                        new_quantity=new_qty,
                        reason="Quantity updated from product edit form",
                        reference="PRODUCT-EDIT",
                    )
                )

            db.session.commit()
            flash(f"Product '{product.name}' updated successfully.", "success")
            return redirect(url_for("products.index"))

    return render_template("products/form.html", form=form, product=product, title="Edit Product")


@products_bp.route("/<int:product_id>/delete", methods=["POST"])
@login_required
def delete(product_id: int):
    product = get_owned_or_404(Product, product_id, current_user.id)
    pid = product.id
    sku = product.sku
    name = product.name
    db.session.delete(product)
    log_audit_event(
        action="product.delete",
        entity_type="product",
        user_id=current_user.id,
        entity_id=pid,
        details=f"Deleted product {sku} ({name})",
    )
    db.session.commit()
    flash(f"Product '{name}' deleted from catalog.", "info")
    return redirect(url_for("products.index"))


@products_bp.route("/api/search")
@login_required
def api_search():
    q = request.args.get("q", "").strip()
    query = Product.query.filter(Product.user_id == current_user.id, Product.is_active.is_(True))
    if q:
        like_term = f"%{q}%"
        query = query.filter(or_(Product.name.ilike(like_term), Product.sku.ilike(like_term)))
    products = query.order_by(Product.name.asc()).limit(25).all()
    return jsonify(
        [
            {
                "id": p.id,
                "sku": p.sku,
                "name": p.name,
                "price": float(p.selling_price),
                "quantity": p.quantity,
                "category": p.category.name if p.category else "",
            }
            for p in products
        ]
    )
