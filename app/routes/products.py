from flask import (
    Blueprint,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.orm import joinedload
import io

from app.forms import ProductBatchForm, ProductForm
from app.models import Category, Product, ProductBatch, StockMovement, db
from app.services import get_store_settings, log_audit_event
from app.services_phase3 import (
    delete_product_image,
    export_products_csv,
    export_products_excel,
    get_product_upload_dir,
    import_products_from_file,
    save_product_image,
)
from app.tenancy import get_current_org_id, get_org_owned_or_404, require_permission

products_bp = Blueprint("products", __name__, url_prefix="/products")


def _populate_category_choices(form: ProductForm, org_id: int) -> None:
    categories = Category.query.filter_by(organization_id=org_id).order_by(Category.name.asc()).all()
    choices = []
    for c in categories:
        label = f"{c.parent.name} / {c.name}" if c.parent else c.name
        choices.append((c.id, label))
    form.category_id.choices = choices


@products_bp.route("/")
@login_required
@require_permission("inventory.view")
def index():
    org_id = get_current_org_id()
    search = request.args.get("q", "").strip()
    category_id = request.args.get("category_id", type=int)
    stock_filter = request.args.get("stock", "").strip()
    sort_by = request.args.get("sort", "name_asc")

    query = Product.query.options(joinedload(Product.category)).join(Category).filter(Product.organization_id == org_id)

    if search:
        like_term = f"%{search}%"
        query = query.filter(
            or_(
                Product.name.ilike(like_term),
                Product.sku.ilike(like_term),
                Product.barcode.ilike(like_term),
                Product.description.ilike(like_term),
            )
        )

    if category_id:
        child_ids = [
            c.id for c in Category.query.filter_by(organization_id=org_id, parent_id=category_id).all()
        ]
        query = query.filter(Product.category_id.in_([category_id, *child_ids]))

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
    categories = Category.query.filter_by(organization_id=org_id).order_by(Category.name.asc()).all()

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
@require_permission("inventory.write")
def create():
    org_id = get_current_org_id()
    categories = Category.query.filter_by(organization_id=org_id).order_by(Category.name.asc()).all()
    if not categories:
        flash("Please create at least one category before adding products.", "warning")
        return redirect(url_for("categories.index"))

    settings = get_store_settings(current_user.id, org_id=org_id)
    form = ProductForm(min_stock_level=settings.default_min_stock, unit="piece")
    _populate_category_choices(form, org_id)

    if form.validate_on_submit():
        sku = form.sku.data.strip().upper()
        barcode = (form.barcode.data or "").strip()
        category = Category.query.filter_by(id=form.category_id.data, organization_id=org_id).first()
        if not category:
            form.category_id.errors.append("Invalid category selected.")
        elif Product.query.filter_by(organization_id=org_id, sku=sku).first():
            form.sku.errors.append("A product with this SKU already exists in your catalog.")
        elif barcode and Product.query.filter_by(organization_id=org_id, barcode=barcode).first():
            form.barcode.errors.append("Another product already uses this barcode.")
        elif form.selling_price.data < 0 or form.purchase_price.data < 0:
            flash("Prices cannot be negative.", "danger")
        elif form.quantity.data < 0 or form.min_stock_level.data < 0:
            flash("Stock quantities cannot be negative.", "danger")
        else:
            stored_img = ""
            if form.image.data and getattr(form.image.data, "filename", ""):
                try:
                    stored_img = save_product_image(form.image.data)
                except ValueError as exc:
                    form.image.errors.append(str(exc))
                    return render_template("products/form.html", form=form, product=None, title="Add New Product")

            product = Product(
                organization_id=org_id,
                user_id=current_user.id,
                sku=sku,
                barcode=barcode,
                name=form.name.data.strip(),
                category_id=category.id,
                unit=form.unit.data or "piece",
                image_filename=stored_img,
                track_batches=bool(form.track_batches.data),
                purchase_price=form.purchase_price.data,
                selling_price=form.selling_price.data,
                quantity=form.quantity.data,
                min_stock_level=form.min_stock_level.data,
                lead_time_days=form.lead_time_days.data,
                safety_stock_days=form.safety_stock_days.data if form.safety_stock_days.data is not None else 3,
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
                        organization_id=org_id,
                        user_id=current_user.id,
                        movement_type="INITIAL",
                        quantity_change=product.quantity,
                        previous_quantity=0,
                        new_quantity=product.quantity,
                        reason="Initial stock on product creation",
                        reference="NEW-PRODUCT",
                    )
                )

            log_audit_event(
                action="product.create",
                entity_type="product",
                user_id=current_user.id,
                organization_id=org_id,
                entity_id=product.id,
                details=f"Created {product.sku} ({product.name})",
            )
            db.session.commit()
            flash(f"Product '{product.name}' ({product.sku}) created successfully.", "success")
            return redirect(url_for("products.index"))

    return render_template("products/form.html", form=form, product=None, title="Add New Product")


@products_bp.route("/<int:product_id>/edit", methods=["GET", "POST"])
@login_required
@require_permission("inventory.write")
def edit(product_id: int):
    org_id = get_current_org_id()
    product = get_org_owned_or_404(Product, product_id, org_id)
    form = ProductForm(obj=product)
    _populate_category_choices(form, org_id)

    if form.validate_on_submit():
        sku = form.sku.data.strip().upper()
        barcode = (form.barcode.data or "").strip()
        category = Category.query.filter_by(id=form.category_id.data, organization_id=org_id).first()
        duplicate = Product.query.filter(
            Product.organization_id == org_id,
            Product.sku == sku,
            Product.id != product.id,
        ).first()
        dup_barcode = (
            Product.query.filter(
                Product.organization_id == org_id,
                Product.barcode == barcode,
                Product.id != product.id,
            ).first()
            if barcode
            else None
        )
        if not category:
            form.category_id.errors.append("Invalid category selected.")
        elif duplicate:
            form.sku.errors.append("Another product in your catalog already uses this SKU.")
        elif dup_barcode:
            form.barcode.errors.append("Another product in your catalog already uses this barcode.")
        elif form.selling_price.data < 0 or form.purchase_price.data < 0:
            flash("Prices cannot be negative.", "danger")
        elif form.quantity.data < 0 or form.min_stock_level.data < 0:
            flash("Stock quantities cannot be negative.", "danger")
        else:
            if form.image.data and getattr(form.image.data, "filename", ""):
                try:
                    new_img = save_product_image(form.image.data)
                    delete_product_image(product.image_filename)
                    product.image_filename = new_img
                except ValueError as exc:
                    form.image.errors.append(str(exc))
                    return render_template("products/form.html", form=form, product=product, title="Edit Product")
            elif form.remove_image.data and product.image_filename:
                delete_product_image(product.image_filename)
                product.image_filename = ""

            old_qty = product.quantity
            new_qty = form.quantity.data

            product.sku = sku
            product.barcode = barcode
            product.name = form.name.data.strip()
            product.category_id = category.id
            product.unit = form.unit.data or "piece"
            product.track_batches = bool(form.track_batches.data)
            product.purchase_price = form.purchase_price.data
            product.selling_price = form.selling_price.data
            product.quantity = new_qty
            product.min_stock_level = form.min_stock_level.data
            product.lead_time_days = form.lead_time_days.data
            product.safety_stock_days = (
                form.safety_stock_days.data if form.safety_stock_days.data is not None else 3
            )
            product.description = (form.description.data or "").strip()
            product.is_active = form.is_active.data

            if new_qty != old_qty:
                db.session.add(
                    StockMovement(
                        product_id=product.id,
                        product_sku=product.sku,
                        product_name=product.name,
                        organization_id=org_id,
                        user_id=current_user.id,
                        movement_type="ADJUSTMENT",
                        quantity_change=new_qty - old_qty,
                        previous_quantity=old_qty,
                        new_quantity=new_qty,
                        reason="Quantity updated from product edit form",
                        reference="PRODUCT-EDIT",
                    )
                )

            log_audit_event(
                action="product.update",
                entity_type="product",
                user_id=current_user.id,
                organization_id=org_id,
                entity_id=product.id,
                details=f"Updated {product.sku} ({product.name})",
            )
            db.session.commit()
            flash(f"Product '{product.name}' updated successfully.", "success")
            return redirect(url_for("products.index"))

    return render_template("products/form.html", form=form, product=product, title="Edit Product")


@products_bp.route("/<int:product_id>/delete", methods=["POST"])
@login_required
@require_permission("inventory.delete")
def delete(product_id: int):
    org_id = get_current_org_id()
    product = get_org_owned_or_404(Product, product_id, org_id)
    pid = product.id
    sku = product.sku
    name = product.name
    img = product.image_filename
    db.session.delete(product)
    log_audit_event(
        action="product.delete",
        entity_type="product",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=pid,
        details=f"Deleted product {sku} ({name})",
    )
    db.session.commit()
    delete_product_image(img)
    flash(f"Product '{name}' deleted from catalog.", "info")
    return redirect(url_for("products.index"))


@products_bp.route("/<int:product_id>/batches", methods=["GET", "POST"])
@login_required
@require_permission("inventory.view", "inventory.write")
def batches(product_id: int):
    org_id = get_current_org_id()
    product = get_org_owned_or_404(Product, product_id, org_id)
    form = ProductBatchForm(cost_price=product.purchase_price)

    if request.method == "POST":
        from app.tenancy import has_permission

        if not has_permission("inventory.write"):
            from flask import abort

            abort(403)
        if form.validate_on_submit():
            qty = int(form.quantity.data)
            batch = ProductBatch(
                organization_id=org_id,
                user_id=current_user.id,
                product_id=product.id,
                batch_number=form.batch_number.data.strip()[:64],
                expiry_date=form.expiry_date.data,
                quantity=qty,
                cost_price=form.cost_price.data if form.cost_price.data is not None else product.purchase_price,
            )
            product.track_batches = True
            prev_qty = int(product.quantity)
            product.quantity = prev_qty + qty
            db.session.add(batch)
            db.session.add(
                StockMovement(
                    product_id=product.id,
                    product_sku=product.sku,
                    product_name=product.name,
                    organization_id=org_id,
                    user_id=current_user.id,
                    movement_type="IN",
                    quantity_change=qty,
                    previous_quantity=prev_qty,
                    new_quantity=prev_qty + qty,
                    reason=f"Added batch {batch.batch_number}",
                    reference=f"BATCH-{batch.batch_number}"[:80],
                )
            )
            db.session.commit()
            flash(f"Batch '{batch.batch_number}' (+{qty} {product.unit}) added.", "success")
            return redirect(url_for("products.batches", product_id=product.id))

    batch_rows = (
        ProductBatch.query.filter_by(organization_id=org_id, product_id=product.id)
        .order_by(ProductBatch.expiry_date.is_(None).asc(), ProductBatch.expiry_date.asc(), ProductBatch.id.desc())
        .all()
    )
    return render_template("products/batches.html", product=product, batches=batch_rows, form=form)


@products_bp.route("/import", methods=["GET", "POST"])
@login_required
@require_permission("inventory.write")
def import_catalog():
    org_id = get_current_org_id()
    if request.method == "POST":
        upload = request.files.get("file")
        try:
            summary = import_products_from_file(upload, org_id=org_id, user_id=current_user.id)
            flash(
                f"Catalog import complete: {summary['created']} created, {summary['updated']} updated.",
                "success",
            )
            return redirect(url_for("products.index"))
        except ValueError as exc:
            flash(str(exc), "danger")
    return render_template("products/import.html")


@products_bp.route("/export/csv")
@login_required
@require_permission("inventory.view")
def export_csv():
    org_id = get_current_org_id()
    csv_data = export_products_csv(org_id)
    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=smartstock_products.csv"},
    )


@products_bp.route("/export/excel")
@login_required
@require_permission("inventory.view")
def export_excel():
    org_id = get_current_org_id()
    xlsx = export_products_excel(org_id)
    return send_file(
        io.BytesIO(xlsx),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="smartstock_products.xlsx",
    )


@products_bp.route("/image/<path:filename>")
@login_required
def image(filename: str):
    return send_from_directory(get_product_upload_dir(), filename)


@products_bp.route("/api/search")
@login_required
@require_permission("inventory.view", "pos.sell")
def api_search():
    org_id = get_current_org_id()
    q = request.args.get("q", "").strip()
    query = Product.query.filter(Product.organization_id == org_id, Product.is_active.is_(True))
    if q:
        like_term = f"%{q}%"
        query = query.filter(
            or_(Product.name.ilike(like_term), Product.sku.ilike(like_term), Product.barcode.ilike(like_term))
        )
    products = query.order_by(Product.name.asc()).limit(25).all()
    return jsonify(
        [
            {
                "id": p.id,
                "sku": p.sku,
                "barcode": p.barcode or "",
                "name": p.name,
                "unit": p.unit or "piece",
                "price": float(p.selling_price),
                "quantity": p.quantity,
                "category": p.category.name if p.category else "",
                "image_url": url_for("products.image", filename=p.image_filename) if p.image_filename else "",
            }
            for p in products
        ]
    )


@products_bp.route("/api/barcode")
@login_required
@require_permission("inventory.view", "pos.sell")
def api_barcode():
    org_id = get_current_org_id()
    code = request.args.get("code", "").strip()
    if not code:
        return jsonify({"found": False, "error": "Barcode or SKU is required."}), 400
    product = Product.query.filter(
        Product.organization_id == org_id,
        Product.is_active.is_(True),
        or_(Product.barcode == code, Product.sku == code.upper()),
    ).first()
    if not product:
        return jsonify({"found": False, "error": f"No active product matches '{code}'."}), 404
    return jsonify(
        {
            "found": True,
            "product": {
                "id": product.id,
                "sku": product.sku,
                "barcode": product.barcode or "",
                "name": product.name,
                "unit": product.unit or "piece",
                "price": float(product.selling_price),
                "quantity": product.quantity,
            },
        }
    )
