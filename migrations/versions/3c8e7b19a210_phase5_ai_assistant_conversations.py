"""phase5 ai business assistant conversations

Revision ID: 3c8e7b19a210
Revises: 0edf91d4c62c
Create Date: 2026-12-23 18:20:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "3c8e7b19a210"
down_revision = "0edf91d4c62c"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("assistant_conversations"):
        op.create_table(
            "assistant_conversations",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=160), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_assistant_conv_org_user_updated",
            "assistant_conversations",
            ["organization_id", "user_id", "updated_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_conversations_organization_id",
            "assistant_conversations",
            ["organization_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_conversations_user_id",
            "assistant_conversations",
            ["user_id"],
            unique=False,
        )

    if not inspector.has_table("assistant_messages"):
        op.create_table(
            "assistant_messages",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("conversation_id", sa.Integer(), nullable=False),
            sa.Column("organization_id", sa.Integer(), nullable=False),
            sa.Column("role", sa.String(length=24), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("intent", sa.String(length=64), nullable=True),
            sa.Column("provider_used", sa.String(length=64), nullable=True),
            sa.Column("data_basis_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["conversation_id"], ["assistant_conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_assistant_msg_conv_created",
            "assistant_messages",
            ["conversation_id", "created_at"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_messages_conversation_id",
            "assistant_messages",
            ["conversation_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_messages_organization_id",
            "assistant_messages",
            ["organization_id"],
            unique=False,
        )
        op.create_index(
            "ix_assistant_messages_created_at",
            "assistant_messages",
            ["created_at"],
            unique=False,
        )


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("assistant_messages"):
        op.drop_table("assistant_messages")
    if inspector.has_table("assistant_conversations"):
        op.drop_table("assistant_conversations")
