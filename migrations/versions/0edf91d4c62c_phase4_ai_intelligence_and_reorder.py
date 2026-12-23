"""phase4 ai intelligence and reorder

Revision ID: 0edf91d4c62c
Revises: 867000bad0f7
Create Date: 2026-12-23 17:59:15.569201

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "0edf91d4c62c"
down_revision = "867000bad0f7"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("forecast_snapshots"):
        op.create_table(
            "forecast_snapshots",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=True),
            sa.Column("horizon_days", sa.Integer(), nullable=False),
            sa.Column("window_start", sa.Date(), nullable=False),
            sa.Column("window_end", sa.Date(), nullable=False),
            sa.Column("actual_units", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("predicted_units", sa.Numeric(precision=12, scale=2), nullable=False),
            sa.Column("mae", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("wmape", sa.Numeric(precision=8, scale=2), nullable=True),
            sa.Column("confidence_level", sa.String(length=32), nullable=False),
            sa.Column("method_used", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_forecast_org_created", "forecast_snapshots", ["organization_id", "created_at"], unique=False)
        op.create_index("ix_forecast_org_product", "forecast_snapshots", ["organization_id", "product_id"], unique=False)
        op.create_index("ix_forecast_snapshots_created_at", "forecast_snapshots", ["created_at"], unique=False)
        op.create_index("ix_forecast_snapshots_organization_id", "forecast_snapshots", ["organization_id"], unique=False)
        op.create_index("ix_forecast_snapshots_product_id", "forecast_snapshots", ["product_id"], unique=False)

    if not inspector.has_table("reorder_recommendations"):
        op.create_table(
            "reorder_recommendations",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("product_id", sa.Integer(), nullable=False),
            sa.Column("supplier_id", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("current_stock", sa.Integer(), nullable=False),
            sa.Column("incoming_stock", sa.Integer(), nullable=False),
            sa.Column("avg_daily_demand", sa.Numeric(precision=10, scale=3), nullable=False),
            sa.Column("days_remaining", sa.Numeric(precision=10, scale=1), nullable=True),
            sa.Column("lead_time_days", sa.Integer(), nullable=False),
            sa.Column("safety_stock", sa.Integer(), nullable=False),
            sa.Column("suggested_qty", sa.Integer(), nullable=False),
            sa.Column("recommended_date", sa.Date(), nullable=True),
            sa.Column("risk_level", sa.String(length=24), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("linked_purchase_id", sa.Integer(), nullable=True),
            sa.Column("reviewed_by_id", sa.Integer(), nullable=True),
            sa.Column("reviewed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["linked_purchase_id"], ["purchases.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["reviewed_by_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_reorder_org_product", "reorder_recommendations", ["organization_id", "product_id"], unique=False)
        op.create_index("ix_reorder_org_status", "reorder_recommendations", ["organization_id", "status"], unique=False)
        op.create_index("ix_reorder_recommendations_created_at", "reorder_recommendations", ["created_at"], unique=False)
        op.create_index("ix_reorder_recommendations_organization_id", "reorder_recommendations", ["organization_id"], unique=False)
        op.create_index("ix_reorder_recommendations_product_id", "reorder_recommendations", ["product_id"], unique=False)
        op.create_index("ix_reorder_recommendations_risk_level", "reorder_recommendations", ["risk_level"], unique=False)
        op.create_index("ix_reorder_recommendations_status", "reorder_recommendations", ["status"], unique=False)
        op.create_index("ix_reorder_recommendations_supplier_id", "reorder_recommendations", ["supplier_id"], unique=False)

    prod_cols = {c["name"] for c in inspector.get_columns("products")}
    with op.batch_alter_table("products", schema=None) as batch_op:
        if "lead_time_days" not in prod_cols:
            batch_op.add_column(sa.Column("lead_time_days", sa.Integer(), nullable=True))
        if "safety_stock_days" not in prod_cols:
            batch_op.add_column(sa.Column("safety_stock_days", sa.Integer(), server_default="3", nullable=False))

    sup_cols = {c["name"] for c in inspector.get_columns("suppliers")}
    if "lead_time_days" not in sup_cols:
        with op.batch_alter_table("suppliers", schema=None) as batch_op:
            batch_op.add_column(sa.Column("lead_time_days", sa.Integer(), server_default="3", nullable=False))


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    sup_cols = {c["name"] for c in inspector.get_columns("suppliers")}
    if "lead_time_days" in sup_cols:
        with op.batch_alter_table("suppliers", schema=None) as batch_op:
            batch_op.drop_column("lead_time_days")

    prod_cols = {c["name"] for c in inspector.get_columns("products")}
    with op.batch_alter_table("products", schema=None) as batch_op:
        if "safety_stock_days" in prod_cols:
            batch_op.drop_column("safety_stock_days")
        if "lead_time_days" in prod_cols:
            batch_op.drop_column("lead_time_days")

    if inspector.has_table("reorder_recommendations"):
        op.drop_table("reorder_recommendations")
    if inspector.has_table("forecast_snapshots"):
        op.drop_table("forecast_snapshots")
