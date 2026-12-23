import csv
import io
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from flask import current_app
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import func
from werkzeug.utils import secure_filename

from app.models import (
    Category,
    Customer,
    CustomerPayment,
    Expense,
    ExpenseCategory,
    Product,
    ProductBatch,
    Purchase,
    PurchaseItem,
    PurchaseReturn,
    PurchaseReturnItem,
    Sale,
    SaleReturn,
    StockMovement,
    Supplier,
    SupplierPayment,
    db,
    utc_now,
)

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def safe_csv_cell(value) -> str:
    """Prevent CSV/Excel formula injection on user-supplied text fields."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def get_product_upload_dir() -> Path:
    upload_dir = Path(current_app.instance_path) / "uploads" / "products"
    upload_dir.mkdir(parents=True, exist_ok=True)
    return upload_dir


def save_product_image(file_storage) -> str:
    """Validate and save an uploaded product image with a random UUID filename."""
    if not file_storage or not getattr(file_storage, "filename", ""):
        return ""
    clean_name = secure_filename(file_storage.filename)
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError("Unsupported image format. Allowed: PNG, JPG, JPEG, WEBP.")

    header = file_storage.stream.read(16)
    file_storage.stream.seek(0)
    is_png = header.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpg = header.startswith(b"\xff\xd8\xff")
    is_webp = header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if not (is_png or is_jpg or is_webp):
        raise ValueError("Uploaded file content does not match a valid image.")

    stored_name = f"{uuid.uuid4().hex}{ext}"
    file_storage.save(get_product_upload_dir() / stored_name)
    return stored_name


def delete_product_image(filename: str | None) -> None:
    if not filename:
        return
    target = get_product_upload_dir() / Path(filename).name
    if target.is_file():
        target.unlink(missing_ok=True)


def deduct_product_batches_fefo(product: Product, qty: int) -> None:
    """Deduct stock from non-expired (or earliest-expiring) batches in FEFO order."""
    batches = (
        ProductBatch.query.filter(
            ProductBatch.product_id == product.id,
            ProductBatch.quantity > 0,
        )
        .order_by(
            ProductBatch.expiry_date.is_(None).asc(),
            ProductBatch.expiry_date.asc(),
            ProductBatch.id.asc(),
        )
        .all()
    )
    remaining = qty
    for batch in batches:
        if remaining <= 0:
            break
        take = min(int(batch.quantity), remaining)
        batch.quantity -= take
        remaining -= take


def export_products_csv(org_id: int) -> str:
    products = (
        Product.query.filter_by(organization_id=org_id)
        .order_by(Product.name.asc())
        .all()
    )
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "sku",
            "barcode",
            "name",
            "category",
            "unit",
            "purchase_price",
            "selling_price",
            "quantity",
            "min_stock_level",
            "track_batches",
            "is_active",
            "description",
        ]
    )
    for p in products:
        writer.writerow(
            [
                safe_csv_cell(p.sku),
                safe_csv_cell(p.barcode or ""),
                safe_csv_cell(p.name),
                safe_csv_cell(p.category.name if p.category else ""),
                safe_csv_cell(p.unit or "piece"),
                f"{Decimal(p.purchase_price or 0):.2f}",
                f"{Decimal(p.selling_price or 0):.2f}",
                int(p.quantity),
                int(p.min_stock_level),
                "1" if p.track_batches else "0",
                "1" if p.is_active else "0",
                safe_csv_cell(p.description or ""),
            ]
        )
    return out.getvalue()


def export_products_excel(org_id: int) -> bytes:
    products = (
        Product.query.filter_by(organization_id=org_id)
        .order_by(Product.name.asc())
        .all()
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Products"
    headers = [
        "SKU",
        "Barcode",
        "Name",
        "Category",
        "Unit",
        "Purchase Price",
        "Selling Price",
        "Quantity",
        "Min Stock Level",
        "Active",
        "Description",
    ]
    ws.append(headers)
    fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    font = Font(color="FFFFFF", bold=True)
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font

    for p in products:
        ws.append(
            [
                safe_csv_cell(p.sku),
                safe_csv_cell(p.barcode or ""),
                safe_csv_cell(p.name),
                safe_csv_cell(p.category.name if p.category else ""),
                p.unit or "piece",
                float(p.purchase_price or 0),
                float(p.selling_price or 0),
                int(p.quantity),
                int(p.min_stock_level),
                "Yes" if p.is_active else "No",
                safe_csv_cell(p.description or ""),
            ]
        )
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 12), 40)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def import_products_from_file(file_storage, *, org_id: int, user_id: int) -> dict:
    """
    Atomically import products from CSV or XLSX scoped to org_id.
    Creates missing categories and logs INITIAL stock movements + AuditLog.
    """
    if not file_storage or not getattr(file_storage, "filename", ""):
        raise ValueError("Please select a CSV or Excel (.xlsx) file to import.")

    ext = Path(file_storage.filename).suffix.lower()
    rows: list[dict[str, str]] = []

    if ext == ".csv":
        raw = file_storage.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(raw))
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row.")
        for raw_row in reader:
            rows.append({(k or "").strip().lower().replace(" ", "_"): (v or "").strip() for k, v in raw_row.items()})
    elif ext == ".xlsx":
        wb = load_workbook(filename=io.BytesIO(file_storage.read()), data_only=True)
        ws = wb.active
        iter_rows = list(ws.iter_rows(values_only=True))
        if not iter_rows:
            raise ValueError("Excel workbook is empty.")
        headers = [str(h or "").strip().lower().replace(" ", "_") for h in iter_rows[0]]
        for vals in iter_rows[1:]:
            if not any(v is not None and str(v).strip() for v in vals):
                continue
            rows.append(
                {
                    headers[idx]: str(vals[idx]).strip() if idx < len(vals) and vals[idx] is not None else ""
                    for idx in range(len(headers))
                }
            )
    else:
        raise ValueError("Unsupported file type. Please upload .csv or .xlsx.")

    if not rows:
        raise ValueError("No product rows found in the uploaded file.")

    allowed_units = {"piece", "kg", "gram", "litre", "packet", "box", "dozen"}
    created_count = 0
    updated_count = 0

    try:
        for line_no, r in enumerate(rows, start=2):
            sku = (r.get("sku") or "").strip().upper()
            name = (r.get("name") or "").strip()
            cat_name = (r.get("category") or "General").strip() or "General"
            if not sku or not name:
                raise ValueError(f"Row {line_no}: 'sku' and 'name' are required.")

            try:
                purchase_price = Decimal(str(r.get("purchase_price") or "0")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                selling_price = Decimal(str(r.get("selling_price") or "0")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                quantity = int(float(r.get("quantity") or "0"))
                min_stock = int(float(r.get("min_stock_level") or "5"))
            except (InvalidOperation, ValueError):
                raise ValueError(f"Row {line_no}: invalid numeric price or stock value for SKU {sku}.")

            if purchase_price < 0 or selling_price < 0 or quantity < 0 or min_stock < 0:
                raise ValueError(f"Row {line_no}: prices and quantities cannot be negative (SKU {sku}).")

            barcode = (r.get("barcode") or "").strip()
            unit = (r.get("unit") or "piece").strip().lower()
            if unit not in allowed_units:
                unit = "piece"
            description = (r.get("description") or "").strip()
            is_active = str(r.get("is_active") or "1").strip().lower() not in {"0", "false", "no"}

            cat = Category.query.filter(
                Category.organization_id == org_id,
                Category.name.ilike(cat_name),
            ).first()
            if not cat:
                cat = Category(organization_id=org_id, user_id=user_id, name=cat_name[:80], color="#2563eb")
                db.session.add(cat)
                db.session.flush()

            if barcode:
                dup_bc = Product.query.filter(
                    Product.organization_id == org_id,
                    Product.barcode == barcode,
                    Product.sku != sku,
                ).first()
                if dup_bc:
                    raise ValueError(f"Row {line_no}: barcode '{barcode}' already belongs to SKU {dup_bc.sku}.")

            existing = Product.query.filter_by(organization_id=org_id, sku=sku).first()
            if existing:
                old_qty = int(existing.quantity)
                existing.name = name[:150]
                existing.barcode = barcode[:64]
                existing.category_id = cat.id
                existing.unit = unit
                existing.purchase_price = purchase_price
                existing.selling_price = selling_price
                existing.quantity = quantity
                existing.min_stock_level = min_stock
                existing.description = description
                existing.is_active = is_active
                if quantity != old_qty:
                    db.session.add(
                        StockMovement(
                            product_id=existing.id,
                            product_sku=existing.sku,
                            product_name=existing.name,
                            organization_id=org_id,
                            user_id=user_id,
                            movement_type="ADJUSTMENT",
                            quantity_change=quantity - old_qty,
                            previous_quantity=old_qty,
                            new_quantity=quantity,
                            reason="Updated via bulk catalog import",
                            reference="BULK-IMPORT",
                        )
                    )
                updated_count += 1
            else:
                prod = Product(
                    organization_id=org_id,
                    user_id=user_id,
                    sku=sku[:50],
                    barcode=barcode[:64],
                    name=name[:150],
                    category_id=cat.id,
                    unit=unit,
                    purchase_price=purchase_price,
                    selling_price=selling_price,
                    quantity=quantity,
                    min_stock_level=min_stock,
                    description=description,
                    is_active=is_active,
                )
                db.session.add(prod)
                db.session.flush()
                if quantity > 0:
                    db.session.add(
                        StockMovement(
                            product_id=prod.id,
                            product_sku=prod.sku,
                            product_name=prod.name,
                            organization_id=org_id,
                            user_id=user_id,
                            movement_type="INITIAL",
                            quantity_change=quantity,
                            previous_quantity=0,
                            new_quantity=quantity,
                            reason="Imported via bulk catalog import",
                            reference="BULK-IMPORT",
                        )
                    )
                created_count += 1

        from app.services import log_audit_event

        log_audit_event(
            action="product.import",
            entity_type="product",
            user_id=user_id,
            organization_id=org_id,
            details=f"Imported catalog: created={created_count}, updated={updated_count}",
        )
        db.session.commit()
        return {"created": created_count, "updated": updated_count}
    except Exception:
        db.session.rollback()
        raise


def receive_purchase_order(purchase_id: int, *, org_id: int, user_id: int) -> Purchase:
    """Transition a DRAFT/ORDERED Purchase Order to RECEIVED and atomically increment inventory."""
    from app.services import log_audit_event

    purchase = Purchase.query.filter_by(id=purchase_id, organization_id=org_id).first()
    if not purchase:
        raise ValueError("Purchase order not found in your organization.")
    if purchase.status == "RECEIVED":
        raise ValueError("Purchase order has already been received.")
    if purchase.status == "CANCELLED":
        raise ValueError("Cancelled purchase orders cannot be received.")

    try:
        ref_label = (
            f"{purchase.purchase_number} ({purchase.supplier_invoice})"
            if purchase.supplier_invoice
            else purchase.purchase_number
        )
        for item in purchase.items:
            if not item.product_id:
                continue
            product = Product.query.filter_by(id=item.product_id, organization_id=org_id).first()
            if not product:
                raise ValueError(f"Product {item.product_sku} no longer exists in catalog.")
            prev_qty = int(product.quantity)
            updated = (
                db.session.query(Product)
                .filter(Product.id == product.id, Product.organization_id == org_id)
                .update({Product.quantity: Product.quantity + int(item.quantity)}, synchronize_session="fetch")
            )
            if updated != 1:
                raise ValueError(f"Unable to update stock for '{product.name}'.")

            if item.batch_number:
                db.session.add(
                    ProductBatch(
                        organization_id=org_id,
                        user_id=user_id,
                        product_id=product.id,
                        batch_number=item.batch_number[:64],
                        expiry_date=item.expiry_date,
                        quantity=int(item.quantity),
                        cost_price=item.unit_cost,
                    )
                )

            db.session.add(
                StockMovement(
                    product_id=product.id,
                    product_sku=product.sku,
                    product_name=product.name,
                    organization_id=org_id,
                    user_id=user_id,
                    purchase_id=purchase.id,
                    movement_type="PURCHASE",
                    quantity_change=int(item.quantity),
                    previous_quantity=prev_qty,
                    new_quantity=prev_qty + int(item.quantity),
                    reason=f"Received PO from {purchase.supplier_name}",
                    reference=ref_label[:80],
                )
            )

        purchase.status = "RECEIVED"
        purchase.purchase_date = utc_now()
        log_audit_event(
            action="purchase.receive",
            entity_type="purchase",
            user_id=user_id,
            organization_id=org_id,
            entity_id=purchase.id,
            details=f"Received PO {purchase.purchase_number} ({purchase.item_count} units)",
        )
        db.session.commit()
        return purchase
    except Exception:
        db.session.rollback()
        raise


def process_purchase_return(
    *,
    purchase_id: int,
    items_payload: list[dict],
    org_id: int,
    user_id: int,
    reason: str,
) -> PurchaseReturn:
    """Process a partial or full purchase return, atomically deducting stock and adjusting supplier due."""
    from app.services import _next_daily_sequence, log_audit_event

    purchase = Purchase.query.filter_by(id=purchase_id, organization_id=org_id).first()
    if not purchase:
        raise ValueError("Purchase not found in your organization.")
    if purchase.status != "RECEIVED":
        raise ValueError("Only received purchases can be returned.")

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 2:
        raise ValueError("Please provide a reason for the purchase return.")
    if not items_payload or not isinstance(items_payload, list):
        raise ValueError("Select at least one item to return to the supplier.")

    aggregated: dict[int, int] = {}
    for entry in items_payload:
        if not isinstance(entry, dict):
            raise ValueError("Invalid return item payload.")
        raw_pi = entry.get("purchase_item_id")
        raw_qty = entry.get("quantity")
        if isinstance(raw_pi, bool) or isinstance(raw_qty, bool) or isinstance(raw_qty, float):
            raise ValueError("Invalid return item quantity.")
        try:
            pi_id = int(raw_pi)
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise ValueError("Invalid return item quantity.")
        if pi_id <= 0 or qty <= 0:
            raise ValueError("Return quantity must be at least 1.")
        aggregated[pi_id] = aggregated.get(pi_id, 0) + qty

    item_map = {item.id: item for item in purchase.items}
    prepared: list[tuple[PurchaseItem, int, Decimal]] = []
    total_credit = Decimal("0.00")

    for pi_id, qty in aggregated.items():
        p_item = item_map.get(pi_id)
        if not p_item:
            raise ValueError("Selected line item does not belong to this purchase.")
        if qty > p_item.returnable_quantity:
            raise ValueError(
                f"Cannot return {qty} of '{p_item.product_name}' (Remaining returnable: {p_item.returnable_quantity})."
            )
        line_credit = (Decimal(p_item.unit_cost) * Decimal(qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total_credit += line_credit
        prepared.append((p_item, qty, line_credit))

    try:
        return_number = _next_daily_sequence(PurchaseReturn, PurchaseReturn.return_number, user_id, "PRET", org_id=org_id)
        po_return = PurchaseReturn(
            return_number=return_number,
            purchase_id=purchase.id,
            organization_id=org_id,
            user_id=user_id,
            reason=cleaned_reason[:255],
            total_credit=total_credit,
            return_date=utc_now(),
        )
        db.session.add(po_return)
        db.session.flush()

        for p_item, qty, line_credit in prepared:
            db.session.add(
                PurchaseReturnItem(
                    purchase_return_id=po_return.id,
                    purchase_item_id=p_item.id,
                    product_id=p_item.product_id,
                    product_sku=p_item.product_sku,
                    product_name=p_item.product_name,
                    quantity=qty,
                    unit_cost=p_item.unit_cost,
                    line_credit=line_credit,
                )
            )
            if p_item.product_id:
                product = Product.query.filter_by(id=p_item.product_id, organization_id=org_id).first()
                if not product:
                    raise ValueError(f"Product '{p_item.product_name}' not found.")
                prev_qty = int(product.quantity)
                updated = (
                    db.session.query(Product)
                    .filter(
                        Product.id == product.id,
                        Product.organization_id == org_id,
                        Product.quantity >= qty,
                    )
                    .update({Product.quantity: Product.quantity - qty}, synchronize_session="fetch")
                )
                if updated != 1:
                    raise ValueError(
                        f"Insufficient current stock for '{product.name}' to process supplier return (Available: {prev_qty})."
                    )
                deduct_product_batches_fefo(product, qty)
                db.session.add(
                    StockMovement(
                        product_id=product.id,
                        product_sku=product.sku,
                        product_name=product.name,
                        organization_id=org_id,
                        user_id=user_id,
                        purchase_id=purchase.id,
                        movement_type="PURCHASE_RETURN",
                        quantity_change=-qty,
                        previous_quantity=prev_qty,
                        new_quantity=prev_qty - qty,
                        reason=f"Purchase return ({return_number}): {cleaned_reason}"[:255],
                        reference=f"{purchase.purchase_number} / {return_number}"[:80],
                    )
                )

        # Reduce unpaid payable first if applicable
        if Decimal(purchase.due_amount or 0) > Decimal("0.00"):
            reduction = min(Decimal(purchase.due_amount), total_credit)
            purchase.due_amount = (Decimal(purchase.due_amount) - reduction).quantize(Decimal("0.01"))
            if purchase.due_amount == Decimal("0.00"):
                purchase.payment_status = "Returned" if po_return.item_count >= purchase.item_count else "Paid"

        log_audit_event(
            action="purchase.return",
            entity_type="purchase_return",
            user_id=user_id,
            organization_id=org_id,
            entity_id=po_return.id,
            details=f"{return_number} on {purchase.purchase_number} credit={total_credit}",
        )
        db.session.commit()
        return po_return
    except Exception:
        db.session.rollback()
        raise


def record_customer_payment(
    *,
    customer_id: int,
    org_id: int,
    user_id: int,
    amount: Decimal,
    payment_method: str = "Cash",
    sale_id: int | None = None,
    reference: str = "",
    notes: str = "",
) -> CustomerPayment:
    """Record a customer Udhaar payment and allocate it against due invoices in FIFO order."""
    from app.services import log_audit_event

    customer = Customer.query.filter_by(id=customer_id, organization_id=org_id).first()
    if not customer:
        raise ValueError("Customer not found in your organization.")

    pay_amt = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if pay_amt <= Decimal("0.00"):
        raise ValueError("Payment amount must be greater than zero.")
    outstanding = customer.outstanding_balance
    if pay_amt > outstanding:
        raise ValueError(f"Payment ({pay_amt}) exceeds customer's outstanding balance ({outstanding}).")

    allowed = {"Cash", "UPI", "Card", "Bank Transfer"}
    if payment_method not in allowed:
        raise ValueError("Unsupported payment method.")

    try:
        remaining = pay_amt
        target_sales: list[Sale] = []
        if sale_id:
            s = Sale.query.filter_by(id=sale_id, organization_id=org_id, customer_id=customer.id).first()
            if not s:
                raise ValueError("Selected invoice does not belong to this customer.")
            target_sales.append(s)
        else:
            target_sales = (
                Sale.query.filter(
                    Sale.organization_id == org_id,
                    Sale.customer_id == customer.id,
                    Sale.due_amount > 0,
                )
                .order_by(Sale.sale_date.asc(), Sale.id.asc())
                .all()
            )

        for sale in target_sales:
            if remaining <= Decimal("0.00"):
                break
            due = Decimal(sale.due_amount or 0)
            if due <= Decimal("0.00"):
                continue
            applied = min(due, remaining)
            sale.paid_amount = (Decimal(sale.paid_amount or 0) + applied).quantize(Decimal("0.01"))
            sale.due_amount = (due - applied).quantize(Decimal("0.01"))
            sale.payment_status = "Paid" if sale.due_amount == Decimal("0.00") else "Partial"
            remaining = (remaining - applied).quantize(Decimal("0.01"))

        payment = CustomerPayment(
            organization_id=org_id,
            user_id=user_id,
            customer_id=customer.id,
            sale_id=sale_id,
            amount=pay_amt,
            unallocated_amount=remaining,
            payment_method=payment_method,
            reference=(reference or "").strip()[:80],
            notes=(notes or "").strip()[:255],
            payment_date=utc_now(),
        )
        db.session.add(payment)
        db.session.flush()
        log_audit_event(
            action="customer.payment",
            entity_type="customer_payment",
            user_id=user_id,
            organization_id=org_id,
            entity_id=payment.id,
            details=f"Customer '{customer.name}' paid {pay_amt} via {payment_method}",
        )
        db.session.commit()
        return payment
    except Exception:
        db.session.rollback()
        raise


def record_supplier_payment(
    *,
    supplier_id: int,
    org_id: int,
    user_id: int,
    amount: Decimal,
    payment_method: str = "Bank Transfer",
    purchase_id: int | None = None,
    reference: str = "",
    notes: str = "",
) -> SupplierPayment:
    """Record a payment to a supplier and allocate it against pending purchase payables."""
    from app.services import log_audit_event

    supplier = Supplier.query.filter_by(id=supplier_id, organization_id=org_id).first()
    if not supplier:
        raise ValueError("Supplier not found in your organization.")

    pay_amt = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if pay_amt <= Decimal("0.00"):
        raise ValueError("Payment amount must be greater than zero.")
    outstanding = supplier.outstanding_balance
    if pay_amt > outstanding:
        raise ValueError(f"Payment ({pay_amt}) exceeds pending supplier payable ({outstanding}).")

    allowed = {"Cash", "UPI", "Card", "Bank Transfer"}
    if payment_method not in allowed:
        raise ValueError("Unsupported payment method.")

    try:
        remaining = pay_amt
        target_purchases: list[Purchase] = []
        if purchase_id:
            po = Purchase.query.filter_by(id=purchase_id, organization_id=org_id, supplier_id=supplier.id).first()
            if not po:
                raise ValueError("Selected purchase does not belong to this supplier.")
            target_purchases.append(po)
        else:
            target_purchases = (
                Purchase.query.filter(
                    Purchase.organization_id == org_id,
                    Purchase.supplier_id == supplier.id,
                    Purchase.status == "RECEIVED",
                    Purchase.due_amount > 0,
                )
                .order_by(Purchase.purchase_date.asc(), Purchase.id.asc())
                .all()
            )

        for po in target_purchases:
            if remaining <= Decimal("0.00"):
                break
            due = Decimal(po.due_amount or 0)
            if due <= Decimal("0.00"):
                continue
            applied = min(due, remaining)
            po.paid_amount = (Decimal(po.paid_amount or 0) + applied).quantize(Decimal("0.01"))
            po.due_amount = (due - applied).quantize(Decimal("0.01"))
            po.payment_status = "Paid" if po.due_amount == Decimal("0.00") else "Partial"
            remaining = (remaining - applied).quantize(Decimal("0.01"))

        payment = SupplierPayment(
            organization_id=org_id,
            user_id=user_id,
            supplier_id=supplier.id,
            purchase_id=purchase_id,
            amount=pay_amt,
            unallocated_amount=remaining,
            payment_method=payment_method,
            reference=(reference or "").strip()[:80],
            notes=(notes or "").strip()[:255],
            payment_date=utc_now(),
        )
        db.session.add(payment)
        db.session.flush()
        log_audit_event(
            action="supplier.payment",
            entity_type="supplier_payment",
            user_id=user_id,
            organization_id=org_id,
            entity_id=payment.id,
            details=f"Paid supplier '{supplier.name}' {pay_amt} via {payment_method}",
        )
        db.session.commit()
        return payment
    except Exception:
        db.session.rollback()
        raise


def get_customer_statement(customer_id: int, *, org_id: int) -> dict:
    """Build chronological Udhaar statement (opening balance, invoices, returns, payments, running balance)."""
    customer = Customer.query.filter_by(id=customer_id, organization_id=org_id).first()
    if not customer:
        raise ValueError("Customer not found.")

    entries: list[dict] = []
    running = Decimal(customer.opening_balance or 0).quantize(Decimal("0.01"))
    if running > Decimal("0.00"):
        entries.append(
            {
                "date": customer.created_at,
                "type": "Opening Balance",
                "reference": "OPENING",
                "debit": running,
                "credit": Decimal("0.00"),
                "balance": running,
            }
        )

    events: list[tuple[datetime, int, dict]] = []
    for sale in customer.sales:
        events.append(
            (
                sale.sale_date,
                1,
                {
                    "date": sale.sale_date,
                    "type": f"Invoice ({sale.payment_method})",
                    "reference": sale.invoice_number,
                    "debit": Decimal(sale.total_amount or 0),
                    "credit": Decimal("0.00"),
                    "sale_id": sale.id,
                },
            )
        )
        # Immediate checkout payment
        # Note: subsequent CustomerPayments increment sale.paid_amount, so checkout paid = total - due - allocated CustomerPayments?
        # Even cleaner: Sum SalePayment records when present; fallback for legacy Paid invoices without SalePayment rows!
        if sale.payments:
            checkout_paid = sum((Decimal(sp.amount or 0) for sp in sale.payments), Decimal("0.00"))
        else:
            # Legacy paid sale without SalePayment rows; deduct any allocated CustomerPayment amounts? No legacy sale had CustomerPayments.
            checkout_paid = Decimal(sale.total_amount or 0) if sale.payment_status == "Paid" and Decimal(sale.due_amount or 0) == 0 else Decimal("0.00")
        if checkout_paid > Decimal("0.00"):
            events.append(
                (
                    sale.sale_date,
                    2,
                    {
                        "date": sale.sale_date,
                        "type": f"Checkout Payment ({sale.payment_method})",
                        "reference": sale.invoice_number,
                        "debit": Decimal("0.00"),
                        "credit": checkout_paid,
                    },
                )
            )
        for ret in sale.returns:
            events.append(
                (
                    ret.return_date,
                    3,
                    {
                        "date": ret.return_date,
                        "type": "Sale Return",
                        "reference": ret.return_number,
                        "debit": Decimal("0.00"),
                        "credit": Decimal(ret.total_refund or 0),
                    },
                )
            )

    for pay in customer.payments:
        events.append(
            (
                pay.payment_date,
                4,
                {
                    "date": pay.payment_date,
                    "type": f"Udhaar Payment ({pay.payment_method})",
                    "reference": pay.reference or f"PAY-{pay.id}",
                    "debit": Decimal("0.00"),
                    "credit": Decimal(pay.amount or 0),
                },
            )
        )

    events.sort(key=lambda item: (item[0], item[1]))
    for _dt, _order, row in events:
        running = (running + row["debit"] - row["credit"]).quantize(Decimal("0.01"))
        row["balance"] = max(Decimal("0.00"), running)
        entries.append(row)

    return {
        "customer": customer,
        "entries": entries,
        "outstanding": customer.outstanding_balance,
    }


def get_expense_summary(
    org_id: int,
    *,
    period: str = "monthly",
    start_date: date | None = None,
    end_date: date | None = None,
    category_id: int | None = None,
) -> dict:
    """Summarize daily/weekly/monthly expenses strictly within org_id."""
    today = utc_now().date()
    if period == "daily":
        r_start, r_end = today, today
        label = f"Daily Expenses ({today.strftime('%b %d, %Y')})"
    elif period == "weekly":
        r_start, r_end = today - timedelta(days=6), today
        label = f"Weekly Expenses ({r_start.strftime('%b %d')} - {today.strftime('%b %d, %Y')})"
    elif period == "custom" and start_date and end_date:
        r_start, r_end = (min(start_date, end_date), max(start_date, end_date))
        label = f"Custom Expenses ({r_start.strftime('%b %d, %Y')} - {r_end.strftime('%b %d, %Y')})"
    elif period == "all":
        r_start, r_end = date(2000, 1, 1), today
        label = "All-Time Expenses"
    else:
        r_start, r_end = today.replace(day=1), today
        label = f"Monthly Expenses ({today.strftime('%B %Y')})"

    query = Expense.query.filter(
        Expense.organization_id == org_id,
        Expense.expense_date >= r_start,
        Expense.expense_date <= r_end,
    )
    if category_id:
        query = query.filter(Expense.expense_category_id == category_id)

    expenses = query.order_by(Expense.expense_date.desc(), Expense.id.desc()).all()
    total_amount = sum((Decimal(e.amount or 0) for e in expenses), Decimal("0.00")).quantize(Decimal("0.01"))

    by_category: dict[str, dict] = {}
    for exp in expenses:
        cname = exp.category.name if exp.category else "Other"
        ccolor = exp.category.color if exp.category else "#dc2626"
        if cname not in by_category:
            by_category[cname] = {"name": cname, "color": ccolor, "total": Decimal("0.00"), "count": 0}
        by_category[cname]["total"] += Decimal(exp.amount or 0)
        by_category[cname]["count"] += 1

    return {
        "period": period,
        "period_label": label,
        "range_start": r_start,
        "range_end": r_end,
        "total_amount": total_amount,
        "count": len(expenses),
        "by_category": sorted(by_category.values(), key=lambda x: x["total"], reverse=True),
    }
