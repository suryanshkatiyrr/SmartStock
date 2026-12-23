"""phase3 core operations and org tenancy

Revision ID: 867000bad0f7
Revises: 582d94ce3b86
Create Date: 2026-12-23 16:29:51.266343

"""
import re
import uuid
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "867000bad0f7"
down_revision = "582d94ce3b86"
branch_labels = None
depends_on = None


def _add_col_if_missing(table_name: str, col: sa.Column, inspector) -> None:
    existing = {c["name"] for c in inspector.get_columns(table_name)}
    if col.name not in existing:
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            batch_op.add_column(col)


def _create_idx_if_missing(table_name: str, idx_name: str, cols: list[str], inspector) -> None:
    existing = {i["name"] for i in inspector.get_indexes(table_name)}
    if idx_name not in existing:
        op.create_index(idx_name, table_name, cols, unique=False)


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("organizations"):
        op.create_table(
            "organizations",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=150), nullable=False),
            sa.Column("slug", sa.String(length=120), nullable=False),
            sa.Column("owner_id", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_organizations_owner_id", "organizations", ["owner_id"], unique=False)
        op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=True)

    if not inspector.has_table("organization_members"):
        op.create_table(
            "organization_members",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("role", sa.String(length=32), nullable=False),
            sa.Column("is_active", sa.Boolean(), server_default="1", nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("organization_id", "user_id", name="uq_org_member_org_user"),
        )
        op.create_index(
            "ix_organization_members_organization_id",
            "organization_members",
            ["organization_id"],
            unique=False,
        )
        op.create_index("ix_organization_members_user_id", "organization_members", ["user_id"], unique=False)

    if not inspector.has_table("suppliers"):
        op.create_table(
            "suppliers",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=150), nullable=False),
            sa.Column("phone", sa.String(length=40), nullable=False),
            sa.Column("email", sa.String(length=120), nullable=True),
            sa.Column("address", sa.Text(), nullable=True),
            sa.Column("tax_id", sa.String(length=64), nullable=True),
            sa.Column("opening_balance", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_suppliers_name", "suppliers", ["name"], unique=False)
        op.create_index("ix_suppliers_organization_id", "suppliers", ["organization_id"], unique=False)
        op.create_index("ix_suppliers_phone", "suppliers", ["phone"], unique=False)
        op.create_index("ix_suppliers_user_id", "suppliers", ["user_id"], unique=False)

    if not inspector.has_table("expense_categories"):
        op.create_table(
            "expense_categories",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("color", sa.String(length=20), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("organization_id", "name", name="uq_expense_cat_org_name"),
        )
        op.create_index("ix_expense_categories_name", "expense_categories", ["name"], unique=False)
        op.create_index(
            "ix_expense_categories_organization_id",
            "expense_categories",
            ["organization_id"],
            unique=False,
        )
        op.create_index("ix_expense_categories_user_id", "expense_categories", ["user_id"], unique=False)

    if not inspector.has_table("expenses"):
        op.create_table(
            "expenses",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("expense_category_id", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=150), nullable=False),
            sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("payment_method", sa.String(length=32), nullable=False),
            sa.Column("expense_date", sa.Date(), nullable=False),
            sa.Column("reference", sa.String(length=80), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("amount > 0", name="ck_expense_amount_pos"),
            sa.ForeignKeyConstraint(["expense_category_id"], ["expense_categories.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_expenses_expense_category_id", "expenses", ["expense_category_id"], unique=False)
        op.create_index("ix_expenses_expense_date", "expenses", ["expense_date"], unique=False)
        op.create_index("ix_expenses_organization_id", "expenses", ["organization_id"], unique=False)
        op.create_index("ix_expenses_user_id", "expenses", ["user_id"], unique=False)

    if not inspector.has_table("product_batches"):
        op.create_table(
            "product_batches",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("batch_number", sa.String(length=64), nullable=False),
            sa.Column("expiry_date", sa.Date(), nullable=True),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("cost_price", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("cost_price >= 0", name="ck_batch_cost_nonneg"),
            sa.CheckConstraint("quantity >= 0", name="ck_batch_quantity_nonneg"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_product_batches_batch_number", "product_batches", ["batch_number"], unique=False)
        op.create_index("ix_product_batches_expiry_date", "product_batches", ["expiry_date"], unique=False)
        op.create_index("ix_product_batches_organization_id", "product_batches", ["organization_id"], unique=False)
        op.create_index("ix_product_batches_product_id", "product_batches", ["product_id"], unique=False)
        op.create_index("ix_product_batches_user_id", "product_batches", ["user_id"], unique=False)

    if not inspector.has_table("sale_payments"):
        op.create_table(
            "sale_payments",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("sale_id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("method", sa.String(length=32), nullable=False),
            sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("reference", sa.String(length=80), nullable=True),
            sa.Column("paid_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("amount > 0", name="ck_sale_payment_amount_pos"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_sale_payments_organization_id", "sale_payments", ["organization_id"], unique=False)
        op.create_index("ix_sale_payments_paid_at", "sale_payments", ["paid_at"], unique=False)
        op.create_index("ix_sale_payments_sale_id", "sale_payments", ["sale_id"], unique=False)
        op.create_index("ix_sale_payments_user_id", "sale_payments", ["user_id"], unique=False)

    if not inspector.has_table("customer_payments"):
        op.create_table(
            "customer_payments",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("customer_id", sa.Integer(), nullable=False),
            sa.Column("sale_id", sa.Integer(), nullable=True),
            sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("unallocated_amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("payment_method", sa.String(length=32), nullable=False),
            sa.Column("reference", sa.String(length=80), nullable=True),
            sa.Column("notes", sa.String(length=255), nullable=True),
            sa.Column("payment_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("amount > 0", name="ck_customer_payment_amount_pos"),
            sa.CheckConstraint("unallocated_amount >= 0", name="ck_customer_payment_unalloc_nonneg"),
            sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["sale_id"], ["sales.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_customer_payments_customer_id", "customer_payments", ["customer_id"], unique=False)
        op.create_index("ix_customer_payments_organization_id", "customer_payments", ["organization_id"], unique=False)
        op.create_index("ix_customer_payments_payment_date", "customer_payments", ["payment_date"], unique=False)
        op.create_index("ix_customer_payments_sale_id", "customer_payments", ["sale_id"], unique=False)
        op.create_index("ix_customer_payments_user_id", "customer_payments", ["user_id"], unique=False)

    if not inspector.has_table("supplier_payments"):
        op.create_table(
            "supplier_payments",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=False),
            sa.Column("purchase_id", sa.Integer(), nullable=True),
            sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("unallocated_amount", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("payment_method", sa.String(length=32), nullable=False),
            sa.Column("reference", sa.String(length=80), nullable=True),
            sa.Column("notes", sa.String(length=255), nullable=True),
            sa.Column("payment_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("amount > 0", name="ck_supplier_payment_amount_pos"),
            sa.CheckConstraint("unallocated_amount >= 0", name="ck_supplier_payment_unalloc_nonneg"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["purchase_id"], ["purchases.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_supplier_payments_organization_id", "supplier_payments", ["organization_id"], unique=False)
        op.create_index("ix_supplier_payments_payment_date", "supplier_payments", ["payment_date"], unique=False)
        op.create_index("ix_supplier_payments_purchase_id", "supplier_payments", ["purchase_id"], unique=False)
        op.create_index("ix_supplier_payments_supplier_id", "supplier_payments", ["supplier_id"], unique=False)
        op.create_index("ix_supplier_payments_user_id", "supplier_payments", ["user_id"], unique=False)

    if not inspector.has_table("purchase_returns"):
        op.create_table(
            "purchase_returns",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("return_number", sa.String(length=40), nullable=False),
            sa.Column("purchase_id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("reason", sa.String(length=255), nullable=False),
            sa.Column("total_credit", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("return_date", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("total_credit >= 0", name="ck_po_return_total_nonneg"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["purchase_id"], ["purchases.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("organization_id", "return_number", name="uq_po_return_org_number"),
        )
        op.create_index("ix_purchase_returns_organization_id", "purchase_returns", ["organization_id"], unique=False)
        op.create_index("ix_purchase_returns_purchase_id", "purchase_returns", ["purchase_id"], unique=False)
        op.create_index("ix_purchase_returns_return_date", "purchase_returns", ["return_date"], unique=False)
        op.create_index("ix_purchase_returns_return_number", "purchase_returns", ["return_number"], unique=False)
        op.create_index("ix_purchase_returns_user_id", "purchase_returns", ["user_id"], unique=False)

    if not inspector.has_table("purchase_return_items"):
        op.create_table(
            "purchase_return_items",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("purchase_return_id", sa.Integer(), nullable=False),
            sa.Column("purchase_item_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("product_sku", sa.String(length=50), nullable=False),
            sa.Column("product_name", sa.String(length=150), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("unit_cost", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("line_credit", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.CheckConstraint("line_credit >= 0", name="ck_po_return_item_credit_nonneg"),
            sa.CheckConstraint("quantity > 0", name="ck_po_return_item_qty_pos"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["purchase_item_id"], ["purchase_items.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["purchase_return_id"], ["purchase_returns.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_purchase_return_items_product_id", "purchase_return_items", ["product_id"], unique=False
        )
        op.create_index(
            "ix_purchase_return_items_purchase_item_id", "purchase_return_items", ["purchase_item_id"], unique=False
        )
        op.create_index(
            "ix_purchase_return_items_purchase_return_id",
            "purchase_return_items",
            ["purchase_return_id"],
            unique=False,
        )

    # Incremental columns on existing tables (idempotent, nullable or defaulted)
    _add_col_if_missing("audit_logs", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _create_idx_if_missing("audit_logs", "ix_audit_logs_organization_id", ["organization_id"], inspector)

    _add_col_if_missing("store_settings", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _create_idx_if_missing("store_settings", "ix_store_settings_organization_id", ["organization_id"], inspector)

    _add_col_if_missing("categories", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing("categories", sa.Column("parent_id", sa.Integer(), nullable=True), inspector)
    _create_idx_if_missing("categories", "ix_categories_organization_id", ["organization_id"], inspector)
    _create_idx_if_missing("categories", "ix_categories_parent_id", ["parent_id"], inspector)

    _add_col_if_missing("products", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing("products", sa.Column("barcode", sa.String(length=64), nullable=True), inspector)
    _add_col_if_missing(
        "products", sa.Column("unit", sa.String(length=24), server_default="piece", nullable=False), inspector
    )
    _add_col_if_missing("products", sa.Column("image_filename", sa.String(length=255), nullable=True), inspector)
    _add_col_if_missing(
        "products", sa.Column("track_batches", sa.Boolean(), server_default="0", nullable=False), inspector
    )
    _create_idx_if_missing("products", "ix_products_organization_id", ["organization_id"], inspector)
    _create_idx_if_missing("products", "ix_products_barcode", ["barcode"], inspector)

    _add_col_if_missing("customers", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing(
        "customers",
        sa.Column("opening_balance", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        inspector,
    )
    _add_col_if_missing(
        "customers", sa.Column("credit_limit", sa.Numeric(precision=12, scale=2), nullable=True), inspector
    )
    _create_idx_if_missing("customers", "ix_customers_organization_id", ["organization_id"], inspector)

    _add_col_if_missing("sales", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing(
        "sales",
        sa.Column("paid_amount", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        inspector,
    )
    _add_col_if_missing(
        "sales",
        sa.Column("due_amount", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        inspector,
    )
    _create_idx_if_missing("sales", "ix_sales_organization_id", ["organization_id"], inspector)

    _add_col_if_missing("sale_returns", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _create_idx_if_missing("sale_returns", "ix_sale_returns_organization_id", ["organization_id"], inspector)

    _add_col_if_missing("purchases", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing("purchases", sa.Column("supplier_id", sa.Integer(), nullable=True), inspector)
    _add_col_if_missing(
        "purchases", sa.Column("status", sa.String(length=24), server_default="RECEIVED", nullable=False), inspector
    )
    _add_col_if_missing(
        "purchases", sa.Column("payment_status", sa.String(length=24), server_default="Paid", nullable=False), inspector
    )
    _add_col_if_missing(
        "purchases",
        sa.Column("paid_amount", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        inspector,
    )
    _add_col_if_missing(
        "purchases",
        sa.Column("due_amount", sa.Numeric(precision=12, scale=2), server_default="0.00", nullable=False),
        inspector,
    )
    _add_col_if_missing("purchases", sa.Column("expected_date", sa.Date(), nullable=True), inspector)
    _create_idx_if_missing("purchases", "ix_purchases_organization_id", ["organization_id"], inspector)
    _create_idx_if_missing("purchases", "ix_purchases_status", ["status"], inspector)
    _create_idx_if_missing("purchases", "ix_purchases_supplier_id", ["supplier_id"], inspector)

    _add_col_if_missing("purchase_items", sa.Column("batch_number", sa.String(length=64), nullable=True), inspector)
    _add_col_if_missing("purchase_items", sa.Column("expiry_date", sa.Date(), nullable=True), inspector)

    _add_col_if_missing("stock_movements", sa.Column("organization_id", sa.Integer(), nullable=True), inspector)
    _create_idx_if_missing("stock_movements", "ix_stock_movements_organization_id", ["organization_id"], inspector)

    # Backfill default Organization & OrganizationMember for all existing users
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    user_rows = bind.execute(sa.text("SELECT id, full_name, role FROM users ORDER BY id ASC")).fetchall()
    for uid, full_name, role in user_rows:
        existing_org_id = bind.execute(
            sa.text(
                "SELECT organization_id FROM organization_members WHERE user_id = :uid AND is_active = :act LIMIT 1"
            ),
            {"uid": uid, "act": True},
        ).scalar()
        if not existing_org_id:
            biz_name = bind.execute(
                sa.text("SELECT business_name FROM store_settings WHERE user_id = :uid LIMIT 1"),
                {"uid": uid},
            ).scalar()
            org_name = (biz_name or f"{full_name}'s Store")[:150]
            base_slug = re.sub(r"[^a-z0-9]+", "-", org_name.lower()).strip("-") or "store"
            slug = f"{base_slug[:48]}-{uuid.uuid4().hex[:8]}"
            bind.execute(
                sa.text(
                    "INSERT INTO organizations (name, slug, owner_id, is_active, created_at, updated_at) "
                    "VALUES (:name, :slug, :owner_id, :active, :now, :now)"
                ),
                {"name": org_name, "slug": slug, "owner_id": uid, "active": True, "now": now},
            )
            existing_org_id = bind.execute(
                sa.text("SELECT id FROM organizations WHERE slug = :slug"), {"slug": slug}
            ).scalar()
            member_role = role if role in ("owner", "manager", "cashier", "accountant", "staff") else "owner"
            bind.execute(
                sa.text(
                    "INSERT INTO organization_members (organization_id, user_id, role, is_active, created_at) "
                    "VALUES (:org_id, :uid, :role, :active, :now)"
                ),
                {"org_id": existing_org_id, "uid": uid, "role": member_role, "active": True, "now": now},
            )

        for tbl in (
            "store_settings",
            "categories",
            "products",
            "customers",
            "sales",
            "purchases",
            "sale_returns",
            "stock_movements",
            "audit_logs",
        ):
            bind.execute(
                sa.text(f"UPDATE {tbl} SET organization_id = :org_id WHERE user_id = :uid AND organization_id IS NULL"),
                {"org_id": existing_org_id, "uid": uid},
            )

    # Backfill existing paid sales & purchases so balances stay accurate
    bind.execute(
        sa.text(
            "UPDATE sales SET paid_amount = total_amount, due_amount = 0.00 "
            "WHERE paid_amount = 0.00 AND due_amount = 0.00 AND payment_status = 'Paid'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE purchases SET paid_amount = total_cost, due_amount = 0.00 "
            "WHERE paid_amount = 0.00 AND due_amount = 0.00 AND payment_status = 'Paid'"
        )
    )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for tbl in (
        "purchase_return_items",
        "purchase_returns",
        "supplier_payments",
        "customer_payments",
        "sale_payments",
        "product_batches",
        "expenses",
        "expense_categories",
        "suppliers",
        "organization_members",
        "organizations",
    ):
        if inspector.has_table(tbl):
            op.drop_table(tbl)
