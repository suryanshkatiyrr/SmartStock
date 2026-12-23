"""baseline existing schema

Revision ID: c04f7c89ac43
Revises:
Create Date: 2026-12-23 15:55:08.666819

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c04f7c89ac43"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("users"):
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("username", sa.String(length=64), nullable=False),
            sa.Column("email", sa.String(length=120), nullable=False),
            sa.Column("full_name", sa.String(length=120), nullable=False),
            sa.Column("password_hash", sa.String(length=256), nullable=False),
            sa.Column("role", sa.String(length=32), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("users", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_users_email"), ["email"], unique=True)
            batch_op.create_index(batch_op.f("ix_users_username"), ["username"], unique=True)

    if not inspector.has_table("categories"):
        op.create_table(
            "categories",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("color", sa.String(length=20), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "name", name="uq_category_user_name"),
        )
        with op.batch_alter_table("categories", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_categories_name"), ["name"], unique=False)
            batch_op.create_index(batch_op.f("ix_categories_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("customers"):
        op.create_table(
            "customers",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column("phone", sa.String(length=40), nullable=False),
            sa.Column("email", sa.String(length=120), nullable=True),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("customers", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_customers_name"), ["name"], unique=False)
            batch_op.create_index(batch_op.f("ix_customers_phone"), ["phone"], unique=False)
            batch_op.create_index(batch_op.f("ix_customers_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("purchases"):
        op.create_table(
            "purchases",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("purchase_number", sa.String(length=40), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("supplier_name", sa.String(length=150), nullable=False),
            sa.Column("supplier_invoice", sa.String(length=80), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("total_cost", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("purchase_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("total_cost >= 0", name="ck_purchase_total_nonneg"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "purchase_number", name="uq_purchase_user_number"),
        )
        with op.batch_alter_table("purchases", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_purchases_purchase_date"), ["purchase_date"], unique=False)
            batch_op.create_index(batch_op.f("ix_purchases_purchase_number"), ["purchase_number"], unique=False)
            batch_op.create_index(batch_op.f("ix_purchases_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("store_settings"):
        op.create_table(
            "store_settings",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("business_name", sa.String(length=150), nullable=False),
            sa.Column("business_tagline", sa.String(length=200), nullable=False),
            sa.Column("business_email", sa.String(length=120), nullable=False),
            sa.Column("business_phone", sa.String(length=40), nullable=False),
            sa.Column("business_address", sa.Text(), nullable=False),
            sa.Column("tax_id", sa.String(length=64), nullable=False),
            sa.Column("currency_symbol", sa.String(length=8), nullable=False),
            sa.Column("default_tax_rate", sa.Numeric(precision=5, scale=2), nullable=False),
            sa.Column("default_min_stock", sa.Integer(), nullable=False),
            sa.Column("enable_low_stock_alerts", sa.Boolean(), nullable=False),
            sa.Column("enable_out_of_stock_alerts", sa.Boolean(), nullable=False),
            sa.Column("invoice_footer", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("store_settings", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_store_settings_user_id"), ["user_id"], unique=True)

    if not inspector.has_table("products"):
        op.create_table(
            "products",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("sku", sa.String(length=50), nullable=False),
            sa.Column("name", sa.String(length=150), nullable=False),
            sa.Column("category_id", sa.Integer(), nullable=False),
            sa.Column("purchase_price", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("selling_price", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("min_stock_level", sa.Integer(), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("min_stock_level >= 0", name="ck_product_min_stock_nonneg"),
            sa.CheckConstraint("purchase_price >= 0", name="ck_product_purchase_price_nonneg"),
            sa.CheckConstraint("quantity >= 0", name="ck_product_quantity_nonneg"),
            sa.CheckConstraint("selling_price >= 0", name="ck_product_selling_price_nonneg"),
            sa.ForeignKeyConstraint(["category_id"], ["categories.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "sku", name="uq_product_user_sku"),
        )
        with op.batch_alter_table("products", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_products_category_id"), ["category_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_products_name"), ["name"], unique=False)
            batch_op.create_index(batch_op.f("ix_products_sku"), ["sku"], unique=False)
            batch_op.create_index(batch_op.f("ix_products_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("sales"):
        op.create_table(
            "sales",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("invoice_number", sa.String(length=40), nullable=False),
            sa.Column("customer_id", sa.Integer(), nullable=True),
            sa.Column("customer_name_snapshot", sa.String(length=120), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("subtotal", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("discount_type", sa.String(length=16), nullable=False),
            sa.Column("discount_value", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("discount_amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("tax_amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("total_amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("payment_method", sa.String(length=32), nullable=False),
            sa.Column("payment_status", sa.String(length=24), nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("sale_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("discount_amount >= 0", name="ck_sale_discount_nonneg"),
            sa.CheckConstraint("subtotal >= 0", name="ck_sale_subtotal_nonneg"),
            sa.CheckConstraint("total_amount >= 0", name="ck_sale_total_nonneg"),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "invoice_number", name="uq_sale_user_invoice"),
        )
        with op.batch_alter_table("sales", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_sales_customer_id"), ["customer_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_sales_invoice_number"), ["invoice_number"], unique=False)
            batch_op.create_index(batch_op.f("ix_sales_sale_date"), ["sale_date"], unique=False)
            batch_op.create_index(batch_op.f("ix_sales_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("purchase_items"):
        op.create_table(
            "purchase_items",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("purchase_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("product_sku", sa.String(length=50), nullable=False),
            sa.Column("product_name", sa.String(length=150), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("unit_cost", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.CheckConstraint("line_total >= 0", name="ck_purchase_item_total_nonneg"),
            sa.CheckConstraint("quantity > 0", name="ck_purchase_item_qty_pos"),
            sa.CheckConstraint("unit_cost >= 0", name="ck_purchase_item_cost_nonneg"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["purchase_id"], ["purchases.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("purchase_items", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_purchase_items_product_id"), ["product_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_purchase_items_purchase_id"), ["purchase_id"], unique=False)

    if not inspector.has_table("sale_items"):
        op.create_table(
            "sale_items",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("sale_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("product_sku", sa.String(length=50), nullable=False),
            sa.Column("product_name", sa.String(length=150), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("purchase_price_snapshot", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.CheckConstraint("line_total >= 0", name="ck_sale_item_total_nonneg"),
            sa.CheckConstraint("quantity > 0", name="ck_sale_item_qty_pos"),
            sa.CheckConstraint("unit_price >= 0", name="ck_sale_item_price_nonneg"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("sale_items", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_sale_items_product_id"), ["product_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_items_sale_id"), ["sale_id"], unique=False)

    if not inspector.has_table("sale_returns"):
        op.create_table(
            "sale_returns",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("return_number", sa.String(length=40), nullable=False),
            sa.Column("sale_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("reason", sa.String(length=255), nullable=False),
            sa.Column("refund_method", sa.String(length=32), nullable=False),
            sa.Column("total_refund", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("return_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("total_refund >= 0", name="ck_return_total_nonneg"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "return_number", name="uq_return_user_number"),
        )
        with op.batch_alter_table("sale_returns", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_sale_returns_return_date"), ["return_date"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_returns_return_number"), ["return_number"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_returns_sale_id"), ["sale_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_returns_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("stock_movements"):
        op.create_table(
            "stock_movements",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("product_sku", sa.String(length=50), nullable=False),
            sa.Column("product_name", sa.String(length=150), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("sale_id", sa.Integer(), nullable=True),
            sa.Column("purchase_id", sa.Integer(), nullable=True),
            sa.Column("movement_type", sa.String(length=24), nullable=False),
            sa.Column("quantity_change", sa.Integer(), nullable=False),
            sa.Column("previous_quantity", sa.Integer(), nullable=False),
            sa.Column("new_quantity", sa.Integer(), nullable=False),
            sa.Column("reason", sa.String(length=255), nullable=False),
            sa.Column("reference", sa.String(length=80), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["purchase_id"], ["purchases.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("stock_movements", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_stock_movements_created_at"), ["created_at"], unique=False)
            batch_op.create_index(batch_op.f("ix_stock_movements_movement_type"), ["movement_type"], unique=False)
            batch_op.create_index(batch_op.f("ix_stock_movements_product_id"), ["product_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_stock_movements_purchase_id"), ["purchase_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_stock_movements_sale_id"), ["sale_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_stock_movements_user_id"), ["user_id"], unique=False)

    if not inspector.has_table("sale_return_items"):
        op.create_table(
            "sale_return_items",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("sale_return_id", sa.Integer(), nullable=False),
            sa.Column("sale_item_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("product_sku", sa.String(length=50), nullable=False),
            sa.Column("product_name", sa.String(length=150), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("line_refund", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.CheckConstraint("line_refund >= 0", name="ck_return_item_refund_nonneg"),
            sa.CheckConstraint("quantity > 0", name="ck_return_item_qty_pos"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["sale_item_id"], ["sale_items.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["sale_return_id"], ["sale_returns.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("sale_return_items", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_sale_return_items_product_id"), ["product_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_return_items_sale_item_id"), ["sale_item_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_sale_return_items_sale_return_id"), ["sale_return_id"], unique=False)


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for tbl in (
        "sale_return_items",
        "stock_movements",
        "sale_returns",
        "sale_items",
        "purchase_items",
        "sales",
        "products",
        "store_settings",
        "purchases",
        "customers",
        "categories",
        "users",
    ):
        if inspector.has_table(tbl):
            op.drop_table(tbl)
