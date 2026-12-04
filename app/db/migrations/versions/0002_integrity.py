"""integrity: same-shop references, validated reversals, idempotent posting

- entries.customer_id and entries.created_by must belong to the entry's own shop
- a reversal must target a debt/payment of the same shop and customer, for the same amount
- entries.intent_id: the confirmation card a row came from, unique per shop, so a repeated
  or replayed "Yaz" tap can never book twice

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _inventory() -> None:
    """Refuse to migrate over inconsistent history instead of silently 'fixing' it.
    The owner decides what to do with any row listed here."""
    bind = op.get_bind()
    problems = bind.execute(
        sa.text(
            """
            SELECT 'entry ' || e.id || ': customer from another shop'
              FROM entries e JOIN customers c ON c.id = e.customer_id WHERE c.shop_id <> e.shop_id
            UNION ALL
            SELECT 'entry ' || e.id || ': actor from another shop'
              FROM entries e JOIN users u ON u.id = e.created_by WHERE u.shop_id <> e.shop_id
            UNION ALL
            SELECT 'reversal ' || r.id || ': does not match entry ' || t.id
              FROM entries r JOIN entries t ON t.id = r.reverses_id
             WHERE r.kind = 'reversal'
               AND (t.kind NOT IN ('debt', 'payment') OR t.shop_id <> r.shop_id
                    OR t.customer_id <> r.customer_id OR t.amount_qepik <> r.amount_qepik)
            """
        )
    ).scalars().all()
    if problems:
        raise RuntimeError("inconsistent ledger rows, not migrating:\n" + "\n".join(problems))


def upgrade() -> None:
    _inventory()

    op.create_unique_constraint("customers_shop_id_id_key", "customers", ["shop_id", "id"])
    op.create_unique_constraint("users_shop_id_id_key", "users", ["shop_id", "id"])
    op.create_foreign_key(
        "entries_customer_same_shop", "entries", "customers", ["shop_id", "customer_id"], ["shop_id", "id"]
    )
    op.create_foreign_key(
        "entries_actor_same_shop", "entries", "users", ["shop_id", "created_by"], ["shop_id", "id"]
    )

    op.add_column("entries", sa.Column("intent_id", sa.Text(), nullable=True))
    op.create_check_constraint("entries_intent_len", "entries", "length(intent_id) <= 64")
    op.create_unique_constraint("entries_intent_unique", "entries", ["shop_id", "intent_id"])

    op.execute(
        """
        CREATE FUNCTION entries_reversal_check() RETURNS trigger AS $$
        DECLARE
            t entries%ROWTYPE;
        BEGIN
            SELECT * INTO t FROM entries WHERE id = NEW.reverses_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'reversal target % does not exist', NEW.reverses_id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF t.kind NOT IN ('debt', 'payment') THEN
                RAISE EXCEPTION 'only a debt or a payment can be reversed'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF t.shop_id <> NEW.shop_id OR t.customer_id <> NEW.customer_id THEN
                RAISE EXCEPTION 'reversal must have the same shop and customer as entry %', t.id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF t.amount_qepik <> NEW.amount_qepik THEN
                RAISE EXCEPTION 'reversal amount must equal the amount of entry %', t.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER entries_reversal_valid BEFORE INSERT ON entries "
        "FOR EACH ROW WHEN (NEW.kind = 'reversal') EXECUTE FUNCTION entries_reversal_check()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS entries_reversal_valid ON entries")
    op.execute("DROP FUNCTION IF EXISTS entries_reversal_check()")
    op.drop_constraint("entries_intent_unique", "entries", type_="unique")
    op.drop_constraint("entries_intent_len", "entries", type_="check")
    op.drop_column("entries", "intent_id")
    op.drop_constraint("entries_actor_same_shop", "entries", type_="foreignkey")
    op.drop_constraint("entries_customer_same_shop", "entries", type_="foreignkey")
    op.drop_constraint("users_shop_id_id_key", "users", type_="unique")
    op.drop_constraint("customers_shop_id_id_key", "customers", type_="unique")
