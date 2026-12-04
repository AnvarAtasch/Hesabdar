"""initial schema: shops, users, customers, append-only entries

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shops",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False, server_default="Asia/Baku"),
        sa.Column("currency", sa.String(3), nullable=False, server_default="AZN"),
        sa.Column("default_due_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("tg_user_id", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("role", sa.String(10), nullable=False, server_default="owner"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('owner', 'staff')", name="users_role_check"),
    )
    op.create_table(
        "customers",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("aliases", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_customers_shop", "customers", ["shop_id"])
    op.create_table(
        "entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("shop_id", sa.Integer(), sa.ForeignKey("shops.id"), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("amount_qepik", sa.BigInteger(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("reverses_id", sa.BigInteger(), sa.ForeignKey("entries.id"), nullable=True, unique=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('debt', 'payment', 'reversal')", name="entries_kind_check"),
        sa.CheckConstraint("amount_qepik > 0", name="entries_amount_positive"),
        sa.CheckConstraint("(kind = 'debt') = (due_date IS NOT NULL)", name="entries_due_only_debt"),
        sa.CheckConstraint("(kind = 'reversal') = (reverses_id IS NOT NULL)", name="entries_reversal_target"),
    )
    op.create_index("ix_entries_shop_customer", "entries", ["shop_id", "customer_id", "created_at"])

    # The ledger is append-only: nobody (including a buggy bot) can edit or delete history.
    op.execute(
        """
        CREATE FUNCTION entries_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'entries is append-only: % is not allowed', TG_OP;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER entries_no_update_delete BEFORE UPDATE OR DELETE ON entries "
        "FOR EACH ROW EXECUTE FUNCTION entries_append_only()"
    )
    op.execute(
        "CREATE TRIGGER entries_no_truncate BEFORE TRUNCATE ON entries "
        "FOR EACH STATEMENT EXECUTE FUNCTION entries_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS entries_no_truncate ON entries")
    op.execute("DROP TRIGGER IF EXISTS entries_no_update_delete ON entries")
    op.execute("DROP FUNCTION IF EXISTS entries_append_only()")
    op.drop_index("ix_entries_shop_customer", table_name="entries")
    op.drop_table("entries")
    op.drop_index("ix_customers_shop", table_name="customers")
    op.drop_table("customers")
    op.drop_table("users")
    op.drop_table("shops")
