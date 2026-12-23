import csv
import io
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from flask import abort, has_request_context, request
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func

from app.models import (
    AuditLog,
    Category,
    Customer,
    Product,
    Purchase,
    PurchaseItem,
    Sale,
    SaleItem,
    SaleReturn,
    SaleReturnItem,
    StockMovement,
    StoreSetting,
    User,
    db,
    utc_now,
)


def get_owned_or_404(model, record_id: int, user_id: int):
    """Fetch a record by primary key and verify it belongs to user_id (403 otherwise)."""
    obj = db.get_or_404(model, record_id)
    if getattr(obj, "user_id", None) != user_id:
        abort(403)
    return obj


def log_audit_event(
    *,
    action: str,
    entity_type: str,
    user_id: int | None = None,
    entity_id: int | None = None,
    details: str = "",
    commit: bool = False,
) -> AuditLog:
    """Append an audit log record for security-sensitive or business-critical actions."""
    ip_address = ""
    if has_request_context():
        ip_address = (request.remote_addr or "")[:64]

    entry = AuditLog(
        user_id=user_id,
        action=action[:64],
        entity_type=entity_type[:64],
        entity_id=entity_id,
        details=details[:2000] if details else "",
        ip_address=ip_address,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry


def get_store_settings(user_id: int) -> StoreSetting:
    """Fetch the store settings record for a specific shop owner, creating defaults if missing."""
    settings = StoreSetting.query.filter_by(user_id=user_id).first()
    if not settings:
        user = db.session.get(User, user_id)
        default_name = f"{user.full_name}'s Store" if user else "My Store"
        default_email = user.email if user else ""
        settings = StoreSetting(
            user_id=user_id,
            business_name=default_name,
            business_email=default_email,
        )
        db.session.add(settings)
        db.session.commit()
    return settings


def _next_daily_sequence(model, field, user_id: int, code: str) -> str:
    """Generate a per-user unique daily sequential reference like INV-20261223-0001."""
    today_prefix = utc_now().strftime("%Y%m%d")
    prefix = f"{code}-{today_prefix}-"
    existing_nums = (
        db.session.query(field)
        .filter(model.user_id == user_id, field.like(f"{prefix}%"))
        .all()
    )
    max_seq = 0
    for (num_val,) in existing_nums:
        tail = num_val.replace(prefix, "", 1)
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    next_seq = max_seq + 1
    candidate = f"{prefix}{next_seq:04d}"
    while db.session.query(model.id).filter(model.user_id == user_id, field == candidate).first() is not None:
        candidate = f"{prefix}{uuid.uuid4().hex[:6].upper()}"
    return candidate


def generate_invoice_number(user_id: int) -> str:
    return _next_daily_sequence(Sale, Sale.invoice_number, user_id, "INV")


def generate_purchase_number(user_id: int) -> str:
    return _next_daily_sequence(Purchase, Purchase.purchase_number, user_id, "PO")


def generate_return_number(user_id: int) -> str:
    return _next_daily_sequence(SaleReturn, SaleReturn.return_number, user_id, "RET")


def adjust_product_stock(
    *,
    product: Product,
    movement_type: str,
    quantity: int,
    reason: str,
    user_id: int,
    reference: str = "",
) -> StockMovement:
    """Atomically adjust a user's product stock and log a StockMovement record."""
    if product.user_id != user_id:
        raise ValueError("You do not have permission to adjust this product's stock.")

    if movement_type not in {"IN", "OUT", "ADJUSTMENT"}:
        raise ValueError("Invalid stock movement type.")

    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 0:
        raise ValueError("Quantity must be a non-negative integer.")

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 2:
        raise ValueError("A valid reason is required for stock adjustments.")

    try:
        previous_qty = int(product.quantity)

        if movement_type == "IN":
            if quantity <= 0:
                raise ValueError("Stock addition quantity must be greater than zero.")
            updated = (
                db.session.query(Product)
                .filter(Product.id == product.id, Product.user_id == user_id)
                .update({Product.quantity: Product.quantity + quantity}, synchronize_session="fetch")
            )
            if updated != 1:
                raise ValueError("Product not found.")
            new_qty = previous_qty + quantity
            delta = quantity
        elif movement_type == "OUT":
            if quantity <= 0:
                raise ValueError("Stock reduction quantity must be greater than zero.")
            updated = (
                db.session.query(Product)
                .filter(
                    Product.id == product.id,
                    Product.user_id == user_id,
                    Product.quantity >= quantity,
                )
                .update({Product.quantity: Product.quantity - quantity}, synchronize_session="fetch")
            )
            if updated != 1:
                raise ValueError(
                    f"Cannot reduce {quantity} units from {product.name}; only {previous_qty} available."
                )
            new_qty = previous_qty - quantity
            delta = -quantity
        else:  # ADJUSTMENT (exact count)
            updated = (
                db.session.query(Product)
                .filter(Product.id == product.id, Product.user_id == user_id)
                .update({Product.quantity: quantity}, synchronize_session="fetch")
            )
            if updated != 1:
                raise ValueError("Product not found.")
            new_qty = quantity
            delta = new_qty - previous_qty

        db.session.refresh(product)
        movement = StockMovement(
            product_id=product.id,
            product_sku=product.sku,
            product_name=product.name,
            user_id=user_id,
            movement_type=movement_type,
            quantity_change=delta,
            previous_quantity=previous_qty,
            new_quantity=new_qty,
            reason=cleaned_reason,
            reference=reference.strip() if reference else "",
        )
        db.session.add(movement)
        log_audit_event(
            action="stock.adjust",
            entity_type="product",
            user_id=user_id,
            entity_id=product.id,
            details=f"{movement_type} {delta:+d} ({previous_qty}->{new_qty}): {cleaned_reason}",
        )
        db.session.commit()
        return movement
    except Exception:
        db.session.rollback()
        raise


def create_purchase_entry(
    *,
    items_payload: list[dict],
    user_id: int,
    supplier_name: str,
    supplier_invoice: str = "",
    notes: str = "",
    update_cost_price: bool = False,
) -> Purchase:
    """
    Record a supplier purchase entry and atomically increase stock + log StockMovements.
    """
    cleaned_supplier = (supplier_name or "").strip()
    if len(cleaned_supplier) < 2:
        raise ValueError("Supplier name is required (at least 2 characters).")

    if not items_payload or not isinstance(items_payload, list):
        raise ValueError("Please add at least one product to the purchase entry.")

    aggregated: dict[int, dict] = {}
    for entry in items_payload:
        if not isinstance(entry, dict):
            raise ValueError("Invalid item format in purchase entry.")
        raw_pid = entry.get("product_id")
        raw_qty = entry.get("quantity")
        raw_cost = entry.get("unit_cost")
        if isinstance(raw_pid, bool) or isinstance(raw_qty, bool) or isinstance(raw_qty, float) or isinstance(raw_cost, bool):
            raise ValueError("Invalid product, quantity, or unit cost in purchase entry.")
        try:
            pid = int(raw_pid)
            qty = int(raw_qty)
            cost = Decimal(str(raw_cost if raw_cost is not None and raw_cost != "" else "0")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        except (TypeError, ValueError, InvalidOperation):
            raise ValueError("Invalid product, quantity, or unit cost in purchase entry.")
        if pid <= 0 or qty <= 0:
            raise ValueError("Purchase item quantity must be at least 1.")
        if cost < Decimal("0.00"):
            raise ValueError("Purchase unit cost cannot be negative.")

        if pid in aggregated:
            aggregated[pid]["quantity"] += qty
            aggregated[pid]["unit_cost"] = cost
        else:
            aggregated[pid] = {"quantity": qty, "unit_cost": cost}

    try:
        total_cost = Decimal("0.00")
        prepared: list[tuple[Product, int, Decimal, Decimal]] = []

        for pid, info in aggregated.items():
            product = Product.query.filter_by(id=pid, user_id=user_id).first()
            if not product:
                raise ValueError(f"Product ID {pid} was not found in your catalog.")
            qty = info["quantity"]
            unit_cost = info["unit_cost"]
            line_total = (unit_cost * Decimal(qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            total_cost += line_total
            prepared.append((product, qty, unit_cost, line_total))

        purchase_number = generate_purchase_number(user_id)
        cleaned_sup_inv = (supplier_invoice or "").strip()
        ref_label = f"{purchase_number} ({cleaned_sup_inv})" if cleaned_sup_inv else purchase_number

        purchase = Purchase(
            purchase_number=purchase_number,
            user_id=user_id,
            supplier_name=cleaned_supplier,
            supplier_invoice=cleaned_sup_inv,
            notes=(notes or "").strip(),
            total_cost=total_cost,
            purchase_date=utc_now(),
        )
        db.session.add(purchase)
        db.session.flush()

        for product, qty, unit_cost, line_total in prepared:
            db.session.add(
                PurchaseItem(
                    purchase_id=purchase.id,
                    product_id=product.id,
                    product_sku=product.sku,
                    product_name=product.name,
                    quantity=qty,
                    unit_cost=unit_cost,
                    line_total=line_total,
                )
            )

            prev_qty = int(product.quantity)
            update_fields = {Product.quantity: Product.quantity + qty}
            if update_cost_price:
                update_fields[Product.purchase_price] = unit_cost

            updated_rows = (
                db.session.query(Product)
                .filter(Product.id == product.id, Product.user_id == user_id)
                .update(update_fields, synchronize_session="fetch")
            )
            if updated_rows != 1:
                raise ValueError(f"Unable to update stock for '{product.name}'.")

            db.session.add(
                StockMovement(
                    product_id=product.id,
                    product_sku=product.sku,
                    product_name=product.name,
                    user_id=user_id,
                    purchase_id=purchase.id,
                    movement_type="PURCHASE",
                    quantity_change=qty,
                    previous_quantity=prev_qty,
                    new_quantity=prev_qty + qty,
                    reason=f"Stock received from {cleaned_supplier}",
                    reference=ref_label[:80],
                )
            )

        log_audit_event(
            action="purchase.create",
            entity_type="purchase",
            user_id=user_id,
            entity_id=purchase.id,
            details=f"{purchase.purchase_number} supplier={cleaned_supplier} total={purchase.total_cost}",
        )
        db.session.commit()
        return purchase
    except Exception:
        db.session.rollback()
        raise


def create_sale_transaction(
    *,
    items_payload: list[dict],
    user_id: int,
    customer_id: int | None = None,
    discount_type: str = "fixed",
    discount_value: Decimal = Decimal("0.00"),
    payment_method: str = "Cash",
    notes: str = "",
    tax_rate: Decimal | None = None,
) -> Sale:
    """
    Create a Sale, its SaleItems, deduct inventory, and log StockMovements atomically
    strictly within the authenticated shop owner's inventory and customer scope.
    """
    if not items_payload or not isinstance(items_payload, list):
        raise ValueError("Please add at least one product to the sale.")

    aggregated: dict[int, int] = {}
    for entry in items_payload:
        if not isinstance(entry, dict):
            raise ValueError("Invalid item format in cart.")
        raw_pid = entry.get("product_id")
        raw_qty = entry.get("quantity")
        if isinstance(raw_pid, bool) or isinstance(raw_qty, bool) or isinstance(raw_qty, float):
            raise ValueError("Invalid product or quantity in cart.")
        try:
            pid = int(raw_pid)
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise ValueError("Invalid product or quantity in cart.")
        if pid <= 0 or qty <= 0:
            raise ValueError("Item quantity must be at least 1.")
        aggregated[pid] = aggregated.get(pid, 0) + qty

    allowed_methods = {"Cash", "Card", "Bank Transfer", "Mobile Pay"}
    if payment_method not in allowed_methods:
        raise ValueError("Unsupported payment method selected.")

    if discount_type not in {"fixed", "percent"}:
        raise ValueError("Invalid discount type.")

    discount_val = Decimal(str(discount_value or "0.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if discount_val < Decimal("0.00"):
        raise ValueError("Discount cannot be negative.")

    customer = None
    customer_name = "Walk-in Customer"
    if customer_id:
        customer = Customer.query.filter_by(id=int(customer_id), user_id=user_id).first()
        if not customer:
            raise ValueError("Selected customer was not found in your account.")
        customer_name = customer.name

    settings = get_store_settings(user_id)
    effective_tax_rate = (
        Decimal(str(tax_rate)) if tax_rate is not None else Decimal(str(settings.default_tax_rate or "0.00"))
    )

    try:
        subtotal = Decimal("0.00")
        prepared_items: list[tuple[Product, int, Decimal, Decimal]] = []

        for pid, qty in aggregated.items():
            product = Product.query.filter_by(id=pid, user_id=user_id).first()
            if not product:
                raise ValueError(f"Product ID {pid} was not found in your catalog.")
            if not product.is_active:
                raise ValueError(f"Product '{product.name}' is inactive and cannot be sold.")
            if product.quantity < qty:
                raise ValueError(
                    f"Insufficient stock for '{product.name}' (Requested: {qty}, Available: {product.quantity})."
                )
            unit_price = Decimal(str(product.selling_price)).quantize(Decimal("0.01"))
            line_total = (unit_price * Decimal(qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            subtotal += line_total
            prepared_items.append((product, qty, unit_price, line_total))

        if discount_type == "percent":
            if discount_val > Decimal("100.00"):
                raise ValueError("Percentage discount cannot exceed 100%.")
            discount_amount = (subtotal * (discount_val / Decimal("100"))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            if discount_val > subtotal:
                raise ValueError("Discount amount cannot exceed the subtotal.")
            discount_amount = discount_val

        taxable_amount = max(Decimal("0.00"), subtotal - discount_amount)
        tax_amount = (taxable_amount * (effective_tax_rate / Decimal("100"))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        total_amount = (taxable_amount + tax_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        invoice_number = generate_invoice_number(user_id)
        sale = Sale(
            invoice_number=invoice_number,
            customer_id=customer.id if customer else None,
            customer_name_snapshot=customer_name,
            user_id=user_id,
            subtotal=subtotal,
            discount_type=discount_type,
            discount_value=discount_val,
            discount_amount=discount_amount,
            tax_amount=tax_amount,
            total_amount=total_amount,
            payment_method=payment_method,
            payment_status="Paid",
            notes=(notes or "").strip(),
            sale_date=utc_now(),
        )
        db.session.add(sale)
        db.session.flush()

        for product, qty, unit_price, line_total in prepared_items:
            sale_item = SaleItem(
                sale_id=sale.id,
                product_id=product.id,
                product_sku=product.sku,
                product_name=product.name,
                quantity=qty,
                unit_price=unit_price,
                purchase_price_snapshot=Decimal(str(product.purchase_price or "0.00")),
                line_total=line_total,
            )
            db.session.add(sale_item)

            prev_qty = int(product.quantity)
            updated_rows = (
                db.session.query(Product)
                .filter(
                    Product.id == product.id,
                    Product.user_id == user_id,
                    Product.quantity >= qty,
                )
                .update({Product.quantity: Product.quantity - qty}, synchronize_session="fetch")
            )
            if updated_rows != 1:
                raise ValueError(f"Insufficient stock for '{product.name}' during checkout.")
            new_qty = prev_qty - qty

            movement = StockMovement(
                product_id=product.id,
                product_sku=product.sku,
                product_name=product.name,
                user_id=user_id,
                sale_id=sale.id,
                movement_type="SALE",
                quantity_change=-qty,
                previous_quantity=prev_qty,
                new_quantity=new_qty,
                reason=f"Sold via invoice {invoice_number}",
                reference=invoice_number,
            )
            db.session.add(movement)

        log_audit_event(
            action="sale.create",
            entity_type="sale",
            user_id=user_id,
            entity_id=sale.id,
            details=f"{sale.invoice_number} total={sale.total_amount} payment={sale.payment_method}",
        )
        db.session.commit()
        return sale
    except Exception:
        db.session.rollback()
        raise


def process_sale_return(
    *,
    sale_id: int,
    items_payload: list[dict],
    user_id: int,
    reason: str,
    refund_method: str = "Cash",
) -> SaleReturn:
    """
    Process a partial or full sale return atomically:
    - Validates returnable quantities against prior returns
    - Restores product stock and logs RETURN StockMovements with invoice reference
    - Updates sale payment_status cleanly
    """
    sale = Sale.query.filter_by(id=sale_id, user_id=user_id).first()
    if not sale:
        raise ValueError("Invoice not found in your account.")

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 2:
        raise ValueError("Please provide a reason for the sale return.")

    allowed_refund_methods = {"Cash", "Card", "Bank Transfer", "Mobile Pay", "Store Credit"}
    if refund_method not in allowed_refund_methods:
        raise ValueError("Unsupported refund method selected.")

    if not items_payload or not isinstance(items_payload, list):
        raise ValueError("Please select at least one item to return.")

    aggregated: dict[int, int] = {}
    for entry in items_payload:
        if not isinstance(entry, dict):
            raise ValueError("Invalid return item payload.")
        raw_item_id = entry.get("sale_item_id")
        raw_qty = entry.get("quantity")
        if isinstance(raw_item_id, bool) or isinstance(raw_qty, bool) or isinstance(raw_qty, float):
            raise ValueError("Invalid return item or quantity.")
        try:
            si_id = int(raw_item_id)
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise ValueError("Invalid return item or quantity.")
        if si_id <= 0 or qty <= 0:
            raise ValueError("Return quantity must be at least 1.")
        aggregated[si_id] = aggregated.get(si_id, 0) + qty

    try:
        items_by_id = {item.id: item for item in sale.items}
        prepared: list[tuple[SaleItem, int, Decimal]] = []

        ratio = (
            Decimal(str(sale.total_amount)) / Decimal(str(sale.subtotal))
            if Decimal(str(sale.subtotal or 0)) > Decimal("0.00")
            else Decimal("1.00")
        )
        remaining_refundable = max(Decimal("0.00"), Decimal(str(sale.total_amount)) - sale.returned_total)
        total_refund = Decimal("0.00")

        for si_id, qty in aggregated.items():
            sale_item = items_by_id.get(si_id)
            if not sale_item:
                raise ValueError(f"Line item ID {si_id} does not belong to invoice {sale.invoice_number}.")
            avail_to_return = sale_item.returnable_quantity
            if qty > avail_to_return:
                raise ValueError(
                    f"Cannot return {qty} unit(s) of '{sale_item.product_name}'; only {avail_to_return} returnable."
                )
            gross_line = Decimal(str(sale_item.unit_price)) * Decimal(qty)
            line_refund = (gross_line * ratio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            total_refund += line_refund
            prepared.append((sale_item, qty, line_refund))

        # Clamp rounding edge so cumulative refunds never exceed paid total
        if total_refund > remaining_refundable:
            diff = total_refund - remaining_refundable
            last_si, last_qty, last_ref = prepared[-1]
            prepared[-1] = (last_si, last_qty, max(Decimal("0.00"), last_ref - diff))
            total_refund = remaining_refundable

        return_number = generate_return_number(user_id)
        sale_return = SaleReturn(
            return_number=return_number,
            sale_id=sale.id,
            user_id=user_id,
            reason=cleaned_reason,
            refund_method=refund_method,
            total_refund=total_refund.quantize(Decimal("0.01")),
            return_date=utc_now(),
        )
        db.session.add(sale_return)
        db.session.flush()

        for sale_item, qty, line_refund in prepared:
            db.session.add(
                SaleReturnItem(
                    sale_return_id=sale_return.id,
                    sale_item_id=sale_item.id,
                    product_id=sale_item.product_id,
                    product_sku=sale_item.product_sku,
                    product_name=sale_item.product_name,
                    quantity=qty,
                    unit_price=sale_item.unit_price,
                    line_refund=line_refund,
                )
            )

            if sale_item.product_id:
                product = Product.query.filter_by(id=sale_item.product_id, user_id=user_id).first()
                if product:
                    prev_qty = int(product.quantity)
                    updated_rows = (
                        db.session.query(Product)
                        .filter(Product.id == product.id, Product.user_id == user_id)
                        .update({Product.quantity: Product.quantity + qty}, synchronize_session="fetch")
                    )
                    if updated_rows != 1:
                        raise ValueError(f"Failed to restore stock for '{product.name}'.")

                    db.session.add(
                        StockMovement(
                            product_id=product.id,
                            product_sku=product.sku,
                            product_name=product.name,
                            user_id=user_id,
                            sale_id=sale.id,
                            movement_type="RETURN",
                            quantity_change=qty,
                            previous_quantity=prev_qty,
                            new_quantity=prev_qty + qty,
                            reason=f"Sale return ({return_number}): {cleaned_reason}"[:255],
                            reference=f"{sale.invoice_number} / {return_number}"[:80],
                        )
                    )

        db.session.flush()
        db.session.refresh(sale)
        if all(item.returnable_quantity == 0 for item in sale.items):
            sale.payment_status = "Returned"
        else:
            sale.payment_status = "Partially Returned"

        log_audit_event(
            action="sale.return",
            entity_type="sale_return",
            user_id=user_id,
            entity_id=sale_return.id,
            details=f"{return_number} on {sale.invoice_number} refund={sale_return.total_refund}",
        )
        db.session.commit()
        return sale_return
    except Exception:
        db.session.rollback()
        raise


def get_dashboard_metrics(user_id: int) -> dict:
    """Compute real-time KPIs and chart series strictly for the given user_id."""
    settings = get_store_settings(user_id)
    enable_low = bool(settings.enable_low_stock_alerts)
    enable_out = bool(settings.enable_out_of_stock_alerts)

    total_products = Product.query.filter_by(user_id=user_id).count()
    total_stock_qty = (
        db.session.query(func.coalesce(func.sum(Product.quantity), 0))
        .filter(Product.user_id == user_id)
        .scalar()
        or 0
    )
    total_sales = Sale.query.filter_by(user_id=user_id).count()
    gross_revenue_raw = (
        db.session.query(func.coalesce(func.sum(Sale.total_amount), 0))
        .filter(Sale.user_id == user_id)
        .scalar()
        or 0
    )
    refunds_raw = (
        db.session.query(func.coalesce(func.sum(SaleReturn.total_refund), 0))
        .filter(SaleReturn.user_id == user_id)
        .scalar()
        or 0
    )
    total_revenue = max(
        Decimal("0.00"),
        Decimal(str(gross_revenue_raw)) - Decimal(str(refunds_raw)),
    ).quantize(Decimal("0.01"))

    low_stock_products = (
        Product.query.filter(
            Product.user_id == user_id,
            Product.quantity > 0,
            Product.quantity <= Product.min_stock_level,
        )
        .order_by(Product.quantity.asc(), Product.name.asc())
        .all()
        if enable_low
        else []
    )
    out_of_stock_products = (
        Product.query.filter(Product.user_id == user_id, Product.quantity <= 0)
        .order_by(Product.name.asc())
        .all()
        if enable_out
        else []
    )
    attention_products = out_of_stock_products + low_stock_products

    recent_transactions = (
        Sale.query.filter_by(user_id=user_id)
        .order_by(Sale.sale_date.desc(), Sale.id.desc())
        .limit(6)
        .all()
    )

    top_selling_rows = (
        db.session.query(
            SaleItem.product_name,
            SaleItem.product_sku,
            func.sum(SaleItem.quantity).label("units_sold"),
            func.sum(SaleItem.line_total).label("revenue"),
        )
        .join(Sale, SaleItem.sale_id == Sale.id)
        .filter(Sale.user_id == user_id)
        .group_by(SaleItem.product_sku, SaleItem.product_name)
        .order_by(func.sum(SaleItem.quantity).desc())
        .limit(5)
        .all()
    )

    now = utc_now()
    start_14 = (now - timedelta(days=13)).replace(hour=0, minute=0, second=0, microsecond=0)
    recent_sales = Sale.query.filter(Sale.user_id == user_id, Sale.sale_date >= start_14).all()

    daily_map: dict[str, dict] = {}
    for offset in range(14):
        day = (start_14 + timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_map[day] = {"revenue": 0.0, "orders": 0}

    for sale in recent_sales:
        key = sale.sale_date.strftime("%Y-%m-%d")
        if key in daily_map:
            daily_map[key]["revenue"] += float(sale.net_total or 0)
            daily_map[key]["orders"] += 1

    daily_labels = [datetime.strptime(k, "%Y-%m-%d").strftime("%b %d") for k in daily_map.keys()]
    daily_revenue = [round(v["revenue"], 2) for v in daily_map.values()]
    daily_orders = [v["orders"] for v in daily_map.values()]

    monthly_map: dict[str, float] = {}
    month_labels: list[str] = []
    curr_year = now.year
    curr_month = now.month
    months_keys: list[str] = []
    for i in range(5, -1, -1):
        m = curr_month - i
        y = curr_year
        while m <= 0:
            m += 12
            y -= 1
        ym = f"{y:04d}-{m:02d}"
        months_keys.append(ym)
        monthly_map[ym] = 0.0
        month_labels.append(datetime(y, m, 1).strftime("%b %Y"))

    all_sales = Sale.query.filter_by(user_id=user_id).all()
    for sale in all_sales:
        ym = sale.sale_date.strftime("%Y-%m")
        if ym in monthly_map:
            monthly_map[ym] += float(sale.net_total or 0)

    monthly_revenue = [round(monthly_map[k], 2) for k in months_keys]

    products = Product.query.filter_by(user_id=user_id).all()
    inventory_cost_value = sum((p.stock_value for p in products), Decimal("0.00"))
    inventory_retail_value = sum((p.retail_value for p in products), Decimal("0.00"))

    return {
        "total_products": total_products,
        "total_stock_qty": int(total_stock_qty),
        "total_sales": total_sales,
        "total_revenue": total_revenue,
        "total_refunds": Decimal(str(refunds_raw)).quantize(Decimal("0.01")),
        "low_stock_count": len(low_stock_products),
        "out_of_stock_count": len(out_of_stock_products),
        "enable_low_stock_alerts": enable_low,
        "enable_out_of_stock_alerts": enable_out,
        "attention_products": attention_products[:8],
        "recent_transactions": recent_transactions,
        "top_selling": top_selling_rows,
        "inventory_cost_value": inventory_cost_value,
        "inventory_retail_value": inventory_retail_value,
        "charts": {
            "daily_labels": daily_labels,
            "daily_revenue": daily_revenue,
            "daily_orders": daily_orders,
            "monthly_labels": month_labels,
            "monthly_revenue": monthly_revenue,
        },
    }


def get_sales_report_data(
    user_id: int,
    period: str = "monthly",
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> dict:
    """Compute sales, best-sellers, low-stock, and inventory valuation reports strictly for user_id."""
    now = utc_now()
    if period == "daily":
        range_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        range_end = now
        period_label = f"Daily Report ({now.strftime('%b %d, %Y')})"
    elif period == "weekly":
        range_start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        range_end = now
        period_label = f"Weekly Report ({range_start.strftime('%b %d')} - {now.strftime('%b %d, %Y')})"
    elif period == "custom" and start_date and end_date:
        if start_date > end_date:
            start_date, end_date = end_date, start_date
        range_start = start_date.replace(hour=0, minute=0, second=0, microsecond=0)
        range_end = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        period_label = f"Custom Report ({range_start.strftime('%b %d, %Y')} - {range_end.strftime('%b %d, %Y')})"
    elif period == "all":
        range_start = datetime(2000, 1, 1)
        range_end = now
        period_label = "All-Time Sales Report"
    else:
        range_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        range_end = now
        period_label = f"Monthly Report ({now.strftime('%B %Y')})"

    sales = (
        Sale.query.filter(
            Sale.user_id == user_id,
            Sale.sale_date >= range_start,
            Sale.sale_date <= range_end,
        )
        .order_by(Sale.sale_date.desc())
        .all()
    )

    total_revenue = sum((Decimal(s.net_total or 0) for s in sales), Decimal("0.00")).quantize(Decimal("0.01"))
    total_discounts = sum((Decimal(s.discount_amount or 0) for s in sales), Decimal("0.00")).quantize(Decimal("0.01"))
    total_tax = sum((Decimal(s.tax_amount or 0) for s in sales), Decimal("0.00")).quantize(Decimal("0.01"))
    total_orders = len(sales)
    avg_order_value = (
        (total_revenue / Decimal(total_orders)).quantize(Decimal("0.01")) if total_orders > 0 else Decimal("0.00")
    )

    estimated_cost = Decimal("0.00")
    for sale in sales:
        for item in sale.items:
            net_qty = max(0, int(item.quantity) - item.returned_quantity)
            estimated_cost += Decimal(item.purchase_price_snapshot or 0) * Decimal(net_qty)
    estimated_profit = (total_revenue - total_tax - estimated_cost).quantize(Decimal("0.01"))

    sale_ids = [s.id for s in sales]
    if sale_ids:
        best_sellers = (
            db.session.query(
                SaleItem.product_sku,
                SaleItem.product_name,
                func.sum(SaleItem.quantity).label("units_sold"),
                func.sum(SaleItem.line_total).label("revenue"),
            )
            .filter(SaleItem.sale_id.in_(sale_ids))
            .group_by(SaleItem.product_sku, SaleItem.product_name)
            .order_by(func.sum(SaleItem.quantity).desc())
            .limit(10)
            .all()
        )
    else:
        best_sellers = []

    payment_totals: dict[str, Decimal] = {}
    for sale in sales:
        payment_totals[sale.payment_method] = (
            payment_totals.get(sale.payment_method, Decimal("0.00")) + Decimal(sale.net_total or 0)
        )

    all_products = (
        Product.query.filter_by(user_id=user_id)
        .order_by(Product.quantity.asc(), Product.name.asc())
        .all()
    )
    low_stock_products = [p for p in all_products if p.quantity <= p.min_stock_level]

    total_cost_valuation = sum((p.stock_value for p in all_products), Decimal("0.00")).quantize(Decimal("0.01"))
    total_retail_valuation = sum((p.retail_value for p in all_products), Decimal("0.00")).quantize(Decimal("0.01"))
    potential_profit = (total_retail_valuation - total_cost_valuation).quantize(Decimal("0.01"))

    categories = Category.query.filter_by(user_id=user_id).order_by(Category.name.asc()).all()
    category_valuation = []
    for cat in categories:
        cat_products = [p for p in all_products if p.category_id == cat.id]
        qty_sum = sum(p.quantity for p in cat_products)
        cost_sum = sum((p.stock_value for p in cat_products), Decimal("0.00"))
        retail_sum = sum((p.retail_value for p in cat_products), Decimal("0.00"))
        category_valuation.append(
            {
                "name": cat.name,
                "color": cat.color,
                "product_count": len(cat_products),
                "total_units": qty_sum,
                "cost_value": float(cost_sum),
                "retail_value": float(retail_sum),
            }
        )

    trend_map: dict[str, float] = {}
    for sale in sorted(sales, key=lambda s: s.sale_date):
        dkey = sale.sale_date.strftime("%Y-%m-%d")
        trend_map[dkey] = trend_map.get(dkey, 0.0) + float(sale.net_total or 0)

    return {
        "period": period,
        "period_label": period_label,
        "range_start": range_start,
        "range_end": range_end,
        "sales": sales,
        "total_orders": total_orders,
        "total_revenue": total_revenue,
        "total_discounts": total_discounts,
        "total_tax": total_tax,
        "avg_order_value": avg_order_value,
        "estimated_profit": estimated_profit,
        "best_sellers": best_sellers,
        "payment_totals": {k: float(v) for k, v in payment_totals.items()},
        "low_stock_products": low_stock_products,
        "all_products": all_products,
        "total_cost_valuation": total_cost_valuation,
        "total_retail_valuation": total_retail_valuation,
        "potential_profit": potential_profit,
        "category_valuation": category_valuation,
        "chart_labels": list(trend_map.keys()),
        "chart_values": [round(v, 2) for v in trend_map.values()],
    }


def _safe_pdf_text(text: str) -> str:
    """Ensure text renders safely in standard FPDF core fonts (latin-1)."""
    if text is None:
        return ""
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u20ac": "EUR ",
        "\u20b9": "INR ",
    }
    cleaned = str(text)
    for src, dst in replacements.items():
        cleaned = cleaned.replace(src, dst)
    return cleaned.encode("latin-1", "replace").decode("latin-1")


def generate_invoice_pdf(sale: Sale, settings: StoreSetting) -> bytes:
    """Generate a clean, printable A4 commercial PDF invoice for a Sale."""
    currency = _safe_pdf_text(settings.currency_symbol or "$")
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    pdf.set_fill_color(15, 23, 42)
    pdf.rect(0, 0, 210, 36, style="F")

    pdf.set_xy(14, 10)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(110, 8, _safe_pdf_text(settings.business_name), new_x=XPos.RIGHT, new_y=YPos.TOP)

    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(72, 8, "INVOICE", new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="R")

    pdf.set_x(14)
    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(203, 213, 225)
    pdf.cell(110, 6, _safe_pdf_text(settings.business_tagline), new_x=XPos.RIGHT, new_y=YPos.TOP)
    pdf.cell(72, 6, _safe_pdf_text(sale.invoice_number), new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="R")

    pdf.set_y(44)
    pdf.set_text_color(30, 41, 59)

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(95, 6, "From:", new_x=XPos.RIGHT, new_y=YPos.TOP)
    pdf.cell(87, 6, "Invoice Details:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(71, 85, 105)
    y_start = pdf.get_y()
    from_lines = [settings.business_address, f"Phone: {settings.business_phone}", f"Email: {settings.business_email}"]
    if settings.tax_id:
        from_lines.append(f"Tax ID: {settings.tax_id}")
    pdf.multi_cell(
        90,
        5,
        _safe_pdf_text(
            "\n".join(line for line in from_lines if line and line != "Phone: " and line != "Email: ")
        ),
    )
    y_left_end = pdf.get_y()

    pdf.set_xy(109, y_start)
    sale_dt = sale.sale_date.strftime("%Y-%m-%d %H:%M UTC")
    cashier = sale.user.full_name if sale.user else "System"
    pdf.multi_cell(
        87,
        5,
        _safe_pdf_text(
            f"Date: {sale_dt}\nPayment Method: {sale.payment_method}\nStatus: {sale.payment_status}\nPrepared By: {cashier}"
        ),
    )
    y_right_end = pdf.get_y()

    pdf.set_y(max(y_left_end, y_right_end) + 6)

    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(226, 232, 240)
    bill_y = pdf.get_y()
    pdf.rect(14, bill_y, 182, 22, style="DF")
    pdf.set_xy(18, bill_y + 3)
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 5, "Bill To:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(18)
    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(51, 65, 85)
    if sale.customer:
        cust_info = f"{sale.customer.name}  |  {sale.customer.phone}"
        if sale.customer.email:
            cust_info += f"  |  {sale.customer.email}"
        pdf.cell(0, 5, _safe_pdf_text(cust_info), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        if sale.customer.address:
            pdf.set_x(18)
            pdf.cell(0, 5, _safe_pdf_text(sale.customer.address[:95]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.cell(0, 5, _safe_pdf_text(sale.customer_name_snapshot or "Walk-in Customer"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_y(bill_y + 28)

    pdf.set_fill_color(37, 99, 235)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 9.5)
    col_widths = [12, 28, 70, 18, 26, 28]
    headers = ["#", "SKU", "Product Description", "Qty", "Unit Price", "Total"]
    aligns = ["C", "L", "L", "R", "R", "R"]

    for w, title, al in zip(col_widths, headers, aligns):
        pdf.cell(w, 9, title, border=0, align=al, fill=True)
    pdf.ln()

    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(30, 41, 59)
    for idx, item in enumerate(sale.items, start=1):
        fill = idx % 2 == 0
        if fill:
            pdf.set_fill_color(248, 250, 252)
        else:
            pdf.set_fill_color(255, 255, 255)

        pdf.cell(col_widths[0], 8, str(idx), border="B", align="C", fill=True)
        pdf.cell(col_widths[1], 8, _safe_pdf_text(item.product_sku[:16]), border="B", align="L", fill=True)
        pdf.cell(col_widths[2], 8, _safe_pdf_text(item.product_name[:38]), border="B", align="L", fill=True)
        pdf.cell(col_widths[3], 8, str(item.quantity), border="B", align="R", fill=True)
        pdf.cell(col_widths[4], 8, f"{currency}{item.unit_price:,.2f}", border="B", align="R", fill=True)
        pdf.cell(col_widths[5], 8, f"{currency}{item.line_total:,.2f}", border="B", align="R", fill=True)
        pdf.ln()

    pdf.ln(6)
    summary_x = 122
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(71, 85, 105)

    pdf.set_x(summary_x)
    pdf.cell(40, 7, "Subtotal:", align="L")
    pdf.cell(34, 7, f"{currency}{sale.subtotal:,.2f}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if Decimal(sale.discount_amount or 0) > 0:
        pdf.set_x(summary_x)
        pdf.cell(40, 7, "Discount:", align="L")
        pdf.cell(34, 7, f"-{currency}{sale.discount_amount:,.2f}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if Decimal(sale.tax_amount or 0) > 0:
        pdf.set_x(summary_x)
        pdf.cell(40, 7, "Tax:", align="L")
        pdf.cell(34, 7, f"{currency}{sale.tax_amount:,.2f}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(summary_x)
    pdf.set_fill_color(239, 246, 255)
    pdf.set_text_color(30, 64, 175)
    pdf.set_font("Helvetica", "B", 11.5)
    pdf.cell(40, 10, "Total Amount:", border="T", align="L", fill=True)
    pdf.cell(34, 10, f"{currency}{sale.total_amount:,.2f}", border="T", align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if sale.returned_total > 0:
        pdf.set_x(summary_x)
        pdf.set_font("Helvetica", "", 9.5)
        pdf.set_text_color(185, 28, 28)
        pdf.cell(40, 7, "Returned / Refunded:", align="L")
        pdf.cell(34, 7, f"-{currency}{sale.returned_total:,.2f}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if sale.notes:
        pdf.ln(6)
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(0, 5, "Notes:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(71, 85, 105)
        pdf.multi_cell(0, 5, _safe_pdf_text(sale.notes))

    pdf.ln(10)
    pdf.set_draw_color(226, 232, 240)
    pdf.line(14, pdf.get_y(), 196, pdf.get_y())
    pdf.ln(4)
    pdf.set_font("Helvetica", "I", 9)
    pdf.set_text_color(100, 116, 139)
    pdf.multi_cell(0, 5, _safe_pdf_text(settings.invoice_footer), align="C")

    raw_output = pdf.output()
    return bytes(raw_output)


def export_report_csv(report: dict, currency: str = "$") -> str:
    """Export sales & inventory report data as a UTF-8 CSV string."""
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(["SmartStock Business Report", report["period_label"]])
    writer.writerow(["Generated UTC", utc_now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow([])

    writer.writerow(["Summary Metric", "Value"])
    writer.writerow(["Total Orders", report["total_orders"]])
    writer.writerow(["Total Revenue", f"{currency}{report['total_revenue']:.2f}"])
    writer.writerow(["Total Discounts", f"{currency}{report['total_discounts']:.2f}"])
    writer.writerow(["Estimated Gross Profit", f"{currency}{report['estimated_profit']:.2f}"])
    writer.writerow(["Inventory Cost Valuation", f"{currency}{report['total_cost_valuation']:.2f}"])
    writer.writerow(["Inventory Retail Valuation", f"{currency}{report['total_retail_valuation']:.2f}"])
    writer.writerow([])

    writer.writerow(["Sales Transactions"])
    writer.writerow(["Invoice Number", "Date", "Customer", "Payment Method", "Items", "Subtotal", "Discount", "Tax", "Total"])
    for sale in report["sales"]:
        writer.writerow([
            sale.invoice_number,
            sale.sale_date.strftime("%Y-%m-%d %H:%M"),
            sale.customer_name_snapshot,
            sale.payment_method,
            sale.item_count,
            f"{sale.subtotal:.2f}",
            f"{sale.discount_amount:.2f}",
            f"{sale.tax_amount:.2f}",
            f"{sale.net_total:.2f}",
        ])

    writer.writerow([])
    writer.writerow(["Best-Selling Products"])
    writer.writerow(["SKU", "Product Name", "Units Sold", "Revenue"])
    for row in report["best_sellers"]:
        writer.writerow([row.product_sku, row.product_name, int(row.units_sold), f"{float(row.revenue):.2f}"])

    writer.writerow([])
    writer.writerow(["Low-Stock & Out-of-Stock Products"])
    writer.writerow(["SKU", "Product Name", "Category", "Current Qty", "Min Level", "Status"])
    for prod in report["low_stock_products"]:
        writer.writerow([
            prod.sku,
            prod.name,
            prod.category.name if prod.category else "",
            prod.quantity,
            prod.min_stock_level,
            prod.stock_status_label,
        ])

    return output.getvalue()


def export_report_excel(report: dict) -> bytes:
    """Export multi-sheet formatted Excel workbook (.xlsx) for business reports."""
    wb = Workbook()

    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    accent_fill = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    title_font = Font(color="0F172A", bold=True, size=14)

    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum["A1"] = "SmartStock Analytics Report"
    ws_sum["A1"].font = title_font
    ws_sum["A2"] = report["period_label"]

    summary_rows = [
        ("Total Orders", report["total_orders"]),
        ("Total Revenue", float(report["total_revenue"])),
        ("Total Discounts", float(report["total_discounts"])),
        ("Average Order Value", float(report["avg_order_value"])),
        ("Estimated Profit", float(report["estimated_profit"])),
        ("Inventory Cost Valuation", float(report["total_cost_valuation"])),
        ("Inventory Retail Valuation", float(report["total_retail_valuation"])),
        ("Potential Inventory Profit", float(report["potential_profit"])),
    ]
    ws_sum.append([])
    ws_sum.append(["Metric", "Value"])
    for cell in ws_sum[4]:
        cell.fill = header_fill
        cell.font = header_font
    for metric, val in summary_rows:
        ws_sum.append([metric, val])

    ws_sales = wb.create_sheet("Sales Transactions")
    sales_headers = ["Invoice #", "Date", "Customer", "Payment Method", "Items", "Subtotal", "Discount", "Tax", "Net Total"]
    ws_sales.append(sales_headers)
    for cell in ws_sales[1]:
        cell.fill = accent_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    for sale in report["sales"]:
        ws_sales.append([
            sale.invoice_number,
            sale.sale_date.strftime("%Y-%m-%d %H:%M"),
            sale.customer_name_snapshot,
            sale.payment_method,
            sale.item_count,
            float(sale.subtotal),
            float(sale.discount_amount),
            float(sale.tax_amount),
            float(sale.net_total),
        ])

    ws_best = wb.create_sheet("Best Sellers")
    ws_best.append(["SKU", "Product Name", "Units Sold", "Total Revenue"])
    for cell in ws_best[1]:
        cell.fill = accent_fill
        cell.font = header_font
    for row in report["best_sellers"]:
        ws_best.append([row.product_sku, row.product_name, int(row.units_sold), float(row.revenue)])

    ws_inv = wb.create_sheet("Inventory Valuation")
    ws_inv.append(["SKU", "Product", "Category", "Qty", "Min Level", "Status", "Cost Price", "Cost Value", "Retail Value"])
    for cell in ws_inv[1]:
        cell.fill = accent_fill
        cell.font = header_font
    for p in report["all_products"]:
        ws_inv.append([
            p.sku,
            p.name,
            p.category.name if p.category else "",
            p.quantity,
            p.min_stock_level,
            p.stock_status_label,
            float(p.purchase_price),
            float(p.stock_value),
            float(p.retail_value),
        ])

    for ws in wb.worksheets:
        for col in ws.columns:
            max_len = max((len(str(cell.value or "")) for cell in col), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 14), 42)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()
