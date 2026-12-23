import uuid
from datetime import datetime, timezone
from decimal import Decimal

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, UniqueConstraint, event
from sqlalchemy.engine import Engine
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utc_now() -> datetime:
    """Return current naive UTC datetime for consistent SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record):
    """Ensure SQLite enforces foreign key constraints without touching PostgreSQL."""
    if "sqlite" not in type(dbapi_connection).__module__:
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


class User(UserMixin, db.Model):
    """Application user / shop owner account."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(32), nullable=False, default="owner")
    active = db.Column(db.Boolean, nullable=False, default=True)
    auth_token_version = db.Column(
        db.String(36),
        nullable=False,
        default=lambda: uuid.uuid4().hex,
        server_default="legacy-v1",
    )
    assistant_language = db.Column(
        db.String(8),
        nullable=False,
        default="en",
        server_default="en",
    )
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    store_setting = db.relationship(
        "StoreSetting", back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    categories = db.relationship("Category", back_populates="user", lazy="dynamic", cascade="all, delete-orphan")
    products = db.relationship("Product", back_populates="user", lazy="dynamic", cascade="all, delete-orphan")
    customers = db.relationship("Customer", back_populates="user", lazy="dynamic", cascade="all, delete-orphan")
    sales = db.relationship("Sale", back_populates="user", lazy="dynamic")
    purchases = db.relationship("Purchase", back_populates="user", lazy="dynamic")
    sale_returns = db.relationship("SaleReturn", back_populates="user", lazy="dynamic")
    stock_movements = db.relationship("StockMovement", back_populates="user", lazy="dynamic")
    audit_logs = db.relationship("AuditLog", back_populates="user", lazy="dynamic")
    memberships = db.relationship(
        "OrganizationMember",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )

    @property
    def is_active(self) -> bool:
        return bool(self.active)

    def get_id(self) -> str:
        return f"{self.id}:{self.auth_token_version or ''}"

    def rotate_session_token(self) -> None:
        self.auth_token_version = uuid.uuid4().hex

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    def __repr__(self) -> str:
        return f"<User {self.username}>"


class Organization(db.Model):
    """Multi-tenant business / store organization."""

    __tablename__ = "organizations"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False, index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    members = db.relationship(
        "OrganizationMember",
        back_populates="organization",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )

    def __repr__(self) -> str:
        return f"<Organization {self.name}>"


class OrganizationMember(db.Model):
    """RBAC membership linking a User to an Organization with a business role."""

    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_org_member_org_user"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(32), nullable=False, default="owner")
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    organization = db.relationship("Organization", back_populates="members")
    user = db.relationship("User", back_populates="memberships")

    def __repr__(self) -> str:
        return f"<OrganizationMember org={self.organization_id} user={self.user_id} role={self.role}>"


class StoreSetting(db.Model):
    """Per-user / per-shop persistent store, alert, and invoicing settings."""

    __tablename__ = "store_settings"

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    business_name = db.Column(db.String(150), nullable=False, default="My Store")
    business_tagline = db.Column(db.String(200), nullable=False, default="Inventory & Billing")
    business_email = db.Column(db.String(120), nullable=False, default="")
    business_phone = db.Column(db.String(40), nullable=False, default="")
    business_address = db.Column(db.Text, nullable=False, default="")
    tax_id = db.Column(db.String(64), nullable=False, default="")
    currency_symbol = db.Column(db.String(8), nullable=False, default="$")
    default_tax_rate = db.Column(db.Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    default_min_stock = db.Column(db.Integer, nullable=False, default=5)
    enable_low_stock_alerts = db.Column(db.Boolean, nullable=False, default=True)
    enable_out_of_stock_alerts = db.Column(db.Boolean, nullable=False, default=True)
    invoice_footer = db.Column(
        db.Text,
        nullable=False,
        default="Thank you for your business!",
    )
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    user = db.relationship("User", back_populates="store_setting")


class Category(db.Model):
    """Product category classification scoped to a shop / organization."""

    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_category_user_name"),)

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id = db.Column(db.Integer, db.ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(80), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True, default="")
    color = db.Column(db.String(20), nullable=False, default="#2563eb")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    user = db.relationship("User", back_populates="categories")
    parent = db.relationship("Category", remote_side=[id], backref="subcategories")
    products = db.relationship("Product", back_populates="category", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<Category {self.name}>"


class Product(db.Model):
    """Inventory product item scoped to a shop owner."""

    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("user_id", "sku", name="uq_product_user_sku"),
        CheckConstraint("purchase_price >= 0", name="ck_product_purchase_price_nonneg"),
        CheckConstraint("selling_price >= 0", name="ck_product_selling_price_nonneg"),
        CheckConstraint("quantity >= 0", name="ck_product_quantity_nonneg"),
        CheckConstraint("min_stock_level >= 0", name="ck_product_min_stock_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    sku = db.Column(db.String(50), nullable=False, index=True)
    barcode = db.Column(db.String(64), nullable=True, default="", index=True)
    name = db.Column(db.String(150), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id"), nullable=False, index=True)
    unit = db.Column(db.String(24), nullable=False, default="piece", server_default="piece")
    image_filename = db.Column(db.String(255), nullable=True, default="")
    track_batches = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    purchase_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    selling_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    quantity = db.Column(db.Integer, nullable=False, default=0)
    min_stock_level = db.Column(db.Integer, nullable=False, default=5)
    lead_time_days = db.Column(db.Integer, nullable=True)
    safety_stock_days = db.Column(db.Integer, nullable=False, default=3, server_default="3")
    description = db.Column(db.Text, nullable=True, default="")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    user = db.relationship("User", back_populates="products")
    category = db.relationship("Category", back_populates="products")
    batches = db.relationship(
        "ProductBatch",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductBatch.expiry_date.asc(), ProductBatch.id.asc()",
        passive_deletes=True,
    )
    sale_items = db.relationship("SaleItem", back_populates="product", passive_deletes=True)
    purchase_items = db.relationship("PurchaseItem", back_populates="product", passive_deletes=True)
    stock_movements = db.relationship(
        "StockMovement",
        back_populates="product",
        order_by="StockMovement.created_at.desc()",
        passive_deletes=True,
    )

    @property
    def stock_status(self) -> str:
        if self.quantity <= 0:
            return "out_of_stock"
        if self.quantity <= self.min_stock_level:
            return "low_stock"
        return "in_stock"

    @property
    def stock_status_label(self) -> str:
        mapping = {
            "out_of_stock": "Out of Stock",
            "low_stock": "Low Stock",
            "in_stock": "In Stock",
        }
        return mapping[self.stock_status]

    @property
    def stock_value(self) -> Decimal:
        return (Decimal(self.purchase_price or 0) * Decimal(self.quantity or 0)).quantize(Decimal("0.01"))

    @property
    def retail_value(self) -> Decimal:
        return (Decimal(self.selling_price or 0) * Decimal(self.quantity or 0)).quantize(Decimal("0.01"))

    @property
    def unit_profit(self) -> Decimal:
        return (Decimal(self.selling_price or 0) - Decimal(self.purchase_price or 0)).quantize(Decimal("0.01"))

    def __repr__(self) -> str:
        return f"<Product {self.sku} - {self.name}>"


class Customer(db.Model):
    """Customer directory record scoped to a shop / organization."""

    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    phone = db.Column(db.String(40), nullable=False, index=True)
    email = db.Column(db.String(120), nullable=True, default="")
    address = db.Column(db.Text, nullable=True, default="")
    opening_balance = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    credit_limit = db.Column(db.Numeric(12, 2), nullable=True)
    notes = db.Column(db.Text, nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    user = db.relationship("User", back_populates="customers")
    sales = db.relationship("Sale", back_populates="customer", order_by="Sale.sale_date.desc()")
    payments = db.relationship(
        "CustomerPayment",
        back_populates="customer",
        cascade="all, delete-orphan",
        order_by="CustomerPayment.payment_date.desc(), CustomerPayment.id.desc()",
        passive_deletes=True,
    )

    @property
    def total_spent(self) -> Decimal:
        total = sum((Decimal(s.net_total or 0) for s in self.sales), Decimal("0.00"))
        return total.quantize(Decimal("0.01"))

    @property
    def total_paid(self) -> Decimal:
        sale_paid = sum((Decimal(s.paid_amount or 0) for s in self.sales), Decimal("0.00"))
        # Subsequent CustomerPayments already increment allocated Sale.paid_amount;
        # unallocated payments reduce opening_balance.
        return sale_paid.quantize(Decimal("0.01"))

    @property
    def outstanding_balance(self) -> Decimal:
        sales_due = sum((Decimal(s.due_amount or 0) for s in self.sales), Decimal("0.00"))
        unallocated_payments = sum(
            (Decimal(p.unallocated_amount or 0) for p in self.payments), Decimal("0.00")
        )
        raw = Decimal(self.opening_balance or 0) + sales_due - unallocated_payments
        return max(Decimal("0.00"), raw).quantize(Decimal("0.01"))

    @property
    def orders_count(self) -> int:
        return len(self.sales)

    def __repr__(self) -> str:
        return f"<Customer {self.name}>"


class Sale(db.Model):
    """Sales transaction and invoice header scoped to a shop owner."""

    __tablename__ = "sales"
    __table_args__ = (
        UniqueConstraint("user_id", "invoice_number", name="uq_sale_user_invoice"),
        CheckConstraint("subtotal >= 0", name="ck_sale_subtotal_nonneg"),
        CheckConstraint("discount_amount >= 0", name="ck_sale_discount_nonneg"),
        CheckConstraint("total_amount >= 0", name="ck_sale_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    invoice_number = db.Column(db.String(40), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_name_snapshot = db.Column(db.String(120), nullable=False, default="Walk-in Customer")
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_type = db.Column(db.String(16), nullable=False, default="fixed")
    discount_value = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    tax_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    paid_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00")
    due_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00")

    payment_method = db.Column(db.String(32), nullable=False, default="Cash")
    payment_status = db.Column(db.String(24), nullable=False, default="Paid")
    notes = db.Column(db.Text, nullable=True, default="")
    sale_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    customer = db.relationship("Customer", back_populates="sales")
    user = db.relationship("User", back_populates="sales")
    items = db.relationship(
        "SaleItem",
        back_populates="sale",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    payments = db.relationship(
        "SalePayment",
        back_populates="sale",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    returns = db.relationship(
        "SaleReturn",
        back_populates="sale",
        cascade="all, delete-orphan",
        order_by="SaleReturn.return_date.desc()",
        passive_deletes=True,
    )
    stock_movements = db.relationship("StockMovement", back_populates="sale")

    @property
    def item_count(self) -> int:
        return sum(item.quantity for item in self.items)

    @property
    def returned_total(self) -> Decimal:
        total = sum((Decimal(r.total_refund or 0) for r in self.returns), Decimal("0.00"))
        return total.quantize(Decimal("0.01"))

    @property
    def net_total(self) -> Decimal:
        return max(Decimal("0.00"), Decimal(self.total_amount or 0) - self.returned_total).quantize(Decimal("0.01"))

    @property
    def has_returnable_items(self) -> bool:
        return any(item.returnable_quantity > 0 for item in self.items)

    def __repr__(self) -> str:
        return f"<Sale {self.invoice_number}>"


class SaleItem(db.Model):
    """Line item belonging to a Sale."""

    __tablename__ = "sale_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_sale_item_qty_pos"),
        CheckConstraint("unit_price >= 0", name="ck_sale_item_price_nonneg"),
        CheckConstraint("line_total >= 0", name="ck_sale_item_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True)
    product_sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    purchase_price_snapshot = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    line_total = db.Column(db.Numeric(12, 2), nullable=False)

    sale = db.relationship("Sale", back_populates="items")
    product = db.relationship("Product", back_populates="sale_items")
    return_items = db.relationship("SaleReturnItem", back_populates="sale_item", passive_deletes=True)

    @property
    def returned_quantity(self) -> int:
        return sum(ri.quantity for ri in self.return_items)

    @property
    def returnable_quantity(self) -> int:
        return max(0, int(self.quantity) - self.returned_quantity)

    def __repr__(self) -> str:
        return f"<SaleItem {self.product_sku} x{self.quantity}>"


class SaleReturn(db.Model):
    """Customer sale return record that restores product inventory."""

    __tablename__ = "sale_returns"
    __table_args__ = (
        UniqueConstraint("user_id", "return_number", name="uq_return_user_number"),
        CheckConstraint("total_refund >= 0", name="ck_return_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    return_number = db.Column(db.String(40), nullable=False, index=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="CASCADE"), nullable=False, index=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reason = db.Column(db.String(255), nullable=False)
    refund_method = db.Column(db.String(32), nullable=False, default="Cash")
    total_refund = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    return_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    sale = db.relationship("Sale", back_populates="returns")
    user = db.relationship("User", back_populates="sale_returns")
    items = db.relationship(
        "SaleReturnItem",
        back_populates="sale_return",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def item_count(self) -> int:
        return sum(i.quantity for i in self.items)

    def __repr__(self) -> str:
        return f"<SaleReturn {self.return_number}>"


class SaleReturnItem(db.Model):
    """Line item belonging to a SaleReturn."""

    __tablename__ = "sale_return_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_return_item_qty_pos"),
        CheckConstraint("line_refund >= 0", name="ck_return_item_refund_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    sale_return_id = db.Column(
        db.Integer, db.ForeignKey("sale_returns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sale_item_id = db.Column(
        db.Integer, db.ForeignKey("sale_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True)
    product_sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    line_refund = db.Column(db.Numeric(12, 2), nullable=False)

    sale_return = db.relationship("SaleReturn", back_populates="items")
    sale_item = db.relationship("SaleItem", back_populates="return_items")

    def __repr__(self) -> str:
        return f"<SaleReturnItem {self.product_sku} x{self.quantity}>"


class Purchase(db.Model):
    """Supplier purchase order / purchase entry header."""

    __tablename__ = "purchases"
    __table_args__ = (
        UniqueConstraint("user_id", "purchase_number", name="uq_purchase_user_number"),
        CheckConstraint("total_cost >= 0", name="ck_purchase_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    purchase_number = db.Column(db.String(40), nullable=False, index=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id", ondelete="SET NULL"), nullable=True, index=True)
    supplier_name = db.Column(db.String(150), nullable=False)
    supplier_invoice = db.Column(db.String(80), nullable=True, default="")
    status = db.Column(db.String(24), nullable=False, default="RECEIVED", server_default="RECEIVED", index=True)
    payment_status = db.Column(db.String(24), nullable=False, default="Paid", server_default="Paid")
    paid_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00")
    due_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00")
    expected_date = db.Column(db.Date, nullable=True)
    notes = db.Column(db.Text, nullable=True, default="")
    total_cost = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    purchase_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    user = db.relationship("User", back_populates="purchases")
    supplier = db.relationship("Supplier", back_populates="purchases")
    items = db.relationship(
        "PurchaseItem",
        back_populates="purchase",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    returns = db.relationship(
        "PurchaseReturn",
        back_populates="purchase",
        cascade="all, delete-orphan",
        order_by="PurchaseReturn.return_date.desc()",
        passive_deletes=True,
    )
    stock_movements = db.relationship("StockMovement", back_populates="purchase")

    @property
    def item_count(self) -> int:
        return sum(i.quantity for i in self.items)

    @property
    def returned_total(self) -> Decimal:
        total = sum((Decimal(r.total_credit or 0) for r in self.returns), Decimal("0.00"))
        return total.quantize(Decimal("0.01"))

    @property
    def has_returnable_items(self) -> bool:
        return self.status == "RECEIVED" and any(item.returnable_quantity > 0 for item in self.items)

    def __repr__(self) -> str:
        return f"<Purchase {self.purchase_number}>"


class PurchaseItem(db.Model):
    """Line item belonging to a Purchase entry."""

    __tablename__ = "purchase_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_purchase_item_qty_pos"),
        CheckConstraint("unit_cost >= 0", name="ck_purchase_item_cost_nonneg"),
        CheckConstraint("line_total >= 0", name="ck_purchase_item_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchases.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True)
    product_sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_cost = db.Column(db.Numeric(12, 2), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)
    batch_number = db.Column(db.String(64), nullable=True, default="")
    expiry_date = db.Column(db.Date, nullable=True)

    purchase = db.relationship("Purchase", back_populates="items")
    product = db.relationship("Product", back_populates="purchase_items")
    return_items = db.relationship("PurchaseReturnItem", back_populates="purchase_item", passive_deletes=True)

    @property
    def returned_quantity(self) -> int:
        return sum(ri.quantity for ri in self.return_items)

    @property
    def returnable_quantity(self) -> int:
        return max(0, int(self.quantity) - self.returned_quantity)

    def __repr__(self) -> str:
        return f"<PurchaseItem {self.product_sku} +{self.quantity}>"


class StockMovement(db.Model):
    """Immutable audit log of every inventory change scoped to a shop / organization."""

    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True)
    product_sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="SET NULL"), nullable=True, index=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchases.id", ondelete="SET NULL"), nullable=True, index=True)

    movement_type = db.Column(db.String(24), nullable=False, index=True)
    quantity_change = db.Column(db.Integer, nullable=False)
    previous_quantity = db.Column(db.Integer, nullable=False)
    new_quantity = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(255), nullable=False)
    reference = db.Column(db.String(80), nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    product = db.relationship("Product", back_populates="stock_movements")
    user = db.relationship("User", back_populates="stock_movements")
    sale = db.relationship("Sale", back_populates="stock_movements")
    purchase = db.relationship("Purchase", back_populates="stock_movements")

    def __repr__(self) -> str:
        return f"<StockMovement {self.product_sku} {self.quantity_change:+d}>"


class AuditLog(db.Model):
    """Security and business action audit trail."""

    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    action = db.Column(db.String(64), nullable=False, index=True)
    entity_type = db.Column(db.String(64), nullable=False, index=True)
    entity_id = db.Column(db.Integer, nullable=True, index=True)
    details = db.Column(db.Text, nullable=True, default="")
    ip_address = db.Column(db.String(64), nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    user = db.relationship("User", back_populates="audit_logs")

    def __repr__(self) -> str:
        return f"<AuditLog {self.action} {self.entity_type}:{self.entity_id}>"


class ProductBatch(db.Model):
    """Batch and expiry tracking for perishable or lot-controlled inventory."""

    __tablename__ = "product_batches"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_batch_quantity_nonneg"),
        CheckConstraint("cost_price >= 0", name="ck_batch_cost_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_number = db.Column(db.String(64), nullable=False, index=True)
    expiry_date = db.Column(db.Date, nullable=True, index=True)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    cost_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    product = db.relationship("Product", back_populates="batches")

    def __repr__(self) -> str:
        return f"<ProductBatch {self.batch_number} qty={self.quantity}>"


class SalePayment(db.Model):
    """Payment leg for single or split-payment POS transactions."""

    __tablename__ = "sale_payments"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_sale_payment_amount_pos"),)

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="CASCADE"), nullable=False, index=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    method = db.Column(db.String(32), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    reference = db.Column(db.String(80), nullable=True, default="")
    paid_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    sale = db.relationship("Sale", back_populates="payments")

    def __repr__(self) -> str:
        return f"<SalePayment {self.method} {self.amount}>"


class CustomerPayment(db.Model):
    """Customer Udhaar / credit settlement payment."""

    __tablename__ = "customer_payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_customer_payment_amount_pos"),
        CheckConstraint("unallocated_amount >= 0", name="ck_customer_payment_unalloc_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id", ondelete="SET NULL"), nullable=True, index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    unallocated_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    payment_method = db.Column(db.String(32), nullable=False, default="Cash")
    reference = db.Column(db.String(80), nullable=True, default="")
    notes = db.Column(db.String(255), nullable=True, default="")
    payment_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    customer = db.relationship("Customer", back_populates="payments")

    def __repr__(self) -> str:
        return f"<CustomerPayment cust={self.customer_id} {self.amount}>"


class Supplier(db.Model):
    """Supplier directory record for purchases, payables, and returns."""

    __tablename__ = "suppliers"

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False, index=True)
    phone = db.Column(db.String(40), nullable=False, index=True)
    email = db.Column(db.String(120), nullable=True, default="")
    address = db.Column(db.Text, nullable=True, default="")
    tax_id = db.Column(db.String(64), nullable=True, default="")
    lead_time_days = db.Column(db.Integer, nullable=False, default=3, server_default="3")
    opening_balance = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    notes = db.Column(db.Text, nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    purchases = db.relationship(
        "Purchase", back_populates="supplier", order_by="Purchase.purchase_date.desc()"
    )
    payments = db.relationship(
        "SupplierPayment",
        back_populates="supplier",
        cascade="all, delete-orphan",
        order_by="SupplierPayment.payment_date.desc(), SupplierPayment.id.desc()",
        passive_deletes=True,
    )

    @property
    def total_purchased(self) -> Decimal:
        total = sum(
            (Decimal(p.total_cost or 0) - p.returned_total for p in self.purchases if p.status == "RECEIVED"),
            Decimal("0.00"),
        )
        return max(Decimal("0.00"), total).quantize(Decimal("0.01"))

    @property
    def outstanding_balance(self) -> Decimal:
        po_due = sum(
            (Decimal(p.due_amount or 0) for p in self.purchases if p.status == "RECEIVED"),
            Decimal("0.00"),
        )
        unallocated = sum((Decimal(pm.unallocated_amount or 0) for pm in self.payments), Decimal("0.00"))
        raw = Decimal(self.opening_balance or 0) + po_due - unallocated
        return max(Decimal("0.00"), raw).quantize(Decimal("0.01"))

    def __repr__(self) -> str:
        return f"<Supplier {self.name}>"


class SupplierPayment(db.Model):
    """Payment made to a supplier against pending payables or purchases."""

    __tablename__ = "supplier_payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_supplier_payment_amount_pos"),
        CheckConstraint("unallocated_amount >= 0", name="ck_supplier_payment_unalloc_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id", ondelete="CASCADE"), nullable=False, index=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchases.id", ondelete="SET NULL"), nullable=True, index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    unallocated_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    payment_method = db.Column(db.String(32), nullable=False, default="Bank Transfer")
    reference = db.Column(db.String(80), nullable=True, default="")
    notes = db.Column(db.String(255), nullable=True, default="")
    payment_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    supplier = db.relationship("Supplier", back_populates="payments")

    def __repr__(self) -> str:
        return f"<SupplierPayment sup={self.supplier_id} {self.amount}>"


class PurchaseReturn(db.Model):
    """Purchase return record deducting returned supplier stock."""

    __tablename__ = "purchase_returns"
    __table_args__ = (
        UniqueConstraint("organization_id", "return_number", name="uq_po_return_org_number"),
        CheckConstraint("total_credit >= 0", name="ck_po_return_total_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    return_number = db.Column(db.String(40), nullable=False, index=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchases.id", ondelete="CASCADE"), nullable=False, index=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reason = db.Column(db.String(255), nullable=False)
    total_credit = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    return_date = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    purchase = db.relationship("Purchase", back_populates="returns")
    items = db.relationship(
        "PurchaseReturnItem",
        back_populates="purchase_return",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def item_count(self) -> int:
        return sum(i.quantity for i in self.items)

    def __repr__(self) -> str:
        return f"<PurchaseReturn {self.return_number}>"


class PurchaseReturnItem(db.Model):
    """Line item belonging to a PurchaseReturn."""

    __tablename__ = "purchase_return_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_po_return_item_qty_pos"),
        CheckConstraint("line_credit >= 0", name="ck_po_return_item_credit_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    purchase_return_id = db.Column(
        db.Integer, db.ForeignKey("purchase_returns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_item_id = db.Column(
        db.Integer, db.ForeignKey("purchase_items.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True)
    product_sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_cost = db.Column(db.Numeric(12, 2), nullable=False)
    line_credit = db.Column(db.Numeric(12, 2), nullable=False)

    purchase_return = db.relationship("PurchaseReturn", back_populates="items")
    purchase_item = db.relationship("PurchaseItem", back_populates="return_items")


class ExpenseCategory(db.Model):
    """Expense category classification scoped to an organization."""

    __tablename__ = "expense_categories"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_expense_cat_org_name"),)

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False, index=True)
    color = db.Column(db.String(20), nullable=False, default="#dc2626")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    expenses = db.relationship("Expense", back_populates="category", lazy="dynamic")

    def __repr__(self) -> str:
        return f"<ExpenseCategory {self.name}>"


class Expense(db.Model):
    """Business operating expense record."""

    __tablename__ = "expenses"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_expense_amount_pos"),)

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expense_category_id = db.Column(
        db.Integer, db.ForeignKey("expense_categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title = db.Column(db.String(150), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    payment_method = db.Column(db.String(32), nullable=False, default="Cash")
    expense_date = db.Column(db.Date, nullable=False, index=True)
    reference = db.Column(db.String(80), nullable=True, default="")
    notes = db.Column(db.Text, nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    category = db.relationship("ExpenseCategory", back_populates="expenses")

    def __repr__(self) -> str:
        return f"<Expense {self.title} {self.amount}>"


class ForecastSnapshot(db.Model):
    """Historical backtest & forecast accuracy evaluation record scoped to an organization."""

    __tablename__ = "forecast_snapshots"
    __table_args__ = (
        db.Index("ix_forecast_org_created", "organization_id", "created_at"),
        db.Index("ix_forecast_org_product", "organization_id", "product_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=True, index=True)
    horizon_days = db.Column(db.Integer, nullable=False, default=15)
    window_start = db.Column(db.Date, nullable=False)
    window_end = db.Column(db.Date, nullable=False)
    actual_units = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    predicted_units = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    mae = db.Column(db.Numeric(12, 4), nullable=True)
    wmape = db.Column(db.Numeric(8, 2), nullable=True)
    confidence_level = db.Column(db.String(32), nullable=False, default="Insufficient Data")
    method_used = db.Column(db.String(64), nullable=False, default="moving_average")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    product = db.relationship("Product")

    def __repr__(self) -> str:
        return f"<ForecastSnapshot org={self.organization_id} prod={self.product_id} h={self.horizon_days}>"


class ReorderRecommendation(db.Model):
    """Human-reviewable smart replenishment recommendation (never auto-orders)."""

    __tablename__ = "reorder_recommendations"
    __table_args__ = (
        db.Index("ix_reorder_org_status", "organization_id", "status"),
        db.Index("ix_reorder_org_product", "organization_id", "product_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id", ondelete="SET NULL"), nullable=True, index=True)
    status = db.Column(db.String(24), nullable=False, default="PENDING", index=True)
    current_stock = db.Column(db.Integer, nullable=False, default=0)
    incoming_stock = db.Column(db.Integer, nullable=False, default=0)
    avg_daily_demand = db.Column(db.Numeric(10, 3), nullable=False, default=Decimal("0.000"))
    days_remaining = db.Column(db.Numeric(10, 1), nullable=True)
    lead_time_days = db.Column(db.Integer, nullable=False, default=3)
    safety_stock = db.Column(db.Integer, nullable=False, default=0)
    suggested_qty = db.Column(db.Integer, nullable=False, default=0)
    recommended_date = db.Column(db.Date, nullable=True)
    risk_level = db.Column(db.String(24), nullable=False, default="MEDIUM", index=True)
    reason = db.Column(db.Text, nullable=False, default="")
    linked_purchase_id = db.Column(
        db.Integer, db.ForeignKey("purchases.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    product = db.relationship("Product")
    supplier = db.relationship("Supplier")
    linked_purchase = db.relationship("Purchase")
    reviewed_by = db.relationship("User")

    def __repr__(self) -> str:
        return f"<ReorderRecommendation prod={self.product_id} qty={self.suggested_qty} status={self.status}>"


class AssistantConversation(db.Model):
    """Per-user, organization-scoped AI Business Assistant conversation thread."""

    __tablename__ = "assistant_conversations"
    __table_args__ = (
        db.Index(
            "ix_assistant_conv_org_user_updated",
            "organization_id",
            "user_id",
            "updated_at",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = db.Column(db.String(160), nullable=False, default="New Business Chat")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    messages = db.relationship(
        "AssistantMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="AssistantMessage.created_at.asc(), AssistantMessage.id.asc()",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"<AssistantConversation id={self.id} org={self.organization_id} user={self.user_id}>"


class AssistantMessage(db.Model):
    """Single message turn inside an AssistantConversation."""

    __tablename__ = "assistant_messages"
    __table_args__ = (
        db.Index("ix_assistant_msg_conv_created", "conversation_id", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer, db.ForeignKey("assistant_conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    organization_id = db.Column(
        db.Integer, db.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role = db.Column(db.String(24), nullable=False, default="user")
    content = db.Column(db.Text, nullable=False)
    intent = db.Column(db.String(64), nullable=True, default="")
    provider_used = db.Column(db.String(64), nullable=True, default="built-in")
    data_basis_json = db.Column(db.Text, nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    conversation = db.relationship("AssistantConversation", back_populates="messages")

    def __repr__(self) -> str:
        return f"<AssistantMessage id={self.id} conv={self.conversation_id} role={self.role}>"

