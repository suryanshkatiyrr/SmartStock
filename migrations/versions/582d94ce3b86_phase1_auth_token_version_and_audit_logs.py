"""phase1 auth token version and audit logs

Revision ID: 582d94ce3b86
Revises: c04f7c89ac43
Create Date: 2026-12-23 15:56:23.562069

"""
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "582d94ce3b86"
down_revision = "c04f7c89ac43"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("audit_logs"):
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("action", sa.String(length=64), nullable=False),
            sa.Column("entity_type", sa.String(length=64), nullable=False),
            sa.Column("entity_id", sa.Integer(), nullable=True),
            sa.Column("details", sa.Text(), nullable=True),
            sa.Column("ip_address", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        with op.batch_alter_table("audit_logs", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_audit_logs_action"), ["action"], unique=False)
            batch_op.create_index(batch_op.f("ix_audit_logs_created_at"), ["created_at"], unique=False)
            batch_op.create_index(batch_op.f("ix_audit_logs_entity_id"), ["entity_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_audit_logs_entity_type"), ["entity_type"], unique=False)
            batch_op.create_index(batch_op.f("ix_audit_logs_user_id"), ["user_id"], unique=False)

    user_cols = {col["name"] for col in inspector.get_columns("users")}
    if "auth_token_version" not in user_cols:
        with op.batch_alter_table("users", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "auth_token_version",
                    sa.String(length=36),
                    server_default="legacy-v1",
                    nullable=False,
                )
            )

    rows = bind.execute(sa.text("SELECT id, auth_token_version FROM users")).fetchall()
    for user_id, token_val in rows:
        if not token_val or token_val == "legacy-v1":
            bind.execute(
                sa.text("UPDATE users SET auth_token_version = :token WHERE id = :uid"),
                {"token": uuid.uuid4().hex, "uid": user_id},
            )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("users"):
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        if "auth_token_version" in user_cols:
            with op.batch_alter_table("users", schema=None) as batch_op:
                batch_op.drop_column("auth_token_version")

    if inspector.has_table("audit_logs"):
        with op.batch_alter_table("audit_logs", schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_audit_logs_user_id"))
            batch_op.drop_index(batch_op.f("ix_audit_logs_entity_type"))
            batch_op.drop_index(batch_op.f("ix_audit_logs_entity_id"))
            batch_op.drop_index(batch_op.f("ix_audit_logs_created_at"))
            batch_op.drop_index(batch_op.f("ix_audit_logs_action"))

        op.drop_table("audit_logs")
