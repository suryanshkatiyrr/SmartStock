"""phase5 user assistant language

Revision ID: 7f4a21c8e902
Revises: 3c8e7b19a210
Create Date: 2026-12-23 18:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "7f4a21c8e902"
down_revision = "3c8e7b19a210"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    user_cols = {c["name"] for c in inspector.get_columns("users")}
    if "assistant_language" not in user_cols:
        with op.batch_alter_table("users", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "assistant_language",
                    sa.String(length=8),
                    nullable=False,
                    server_default="en",
                )
            )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    user_cols = {c["name"] for c in inspector.get_columns("users")}
    if "assistant_language" in user_cols:
        with op.batch_alter_table("users", schema=None) as batch_op:
            batch_op.drop_column("assistant_language")
