"""entries.created_at = time of the insert (clock_timestamp), not the transaction start

Ordering never relies on it (posting order is the id, allocated under the shop write lock);
this only makes the dates shown to the owner match the order entries were posted.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE entries ALTER COLUMN created_at SET DEFAULT clock_timestamp()")


def downgrade() -> None:
    op.execute("ALTER TABLE entries ALTER COLUMN created_at SET DEFAULT now()")
