"""guests can leave

`removedguest.left_themselves`: True when the guest left the event themselves
(leave_event, or the admin "forget" endpoint), False when the host removed them.
Both are final the same way (join_event refuses them); the column only lets
join_event say the right thing. Existing rows were all removals -> False.

Revision ID: 0002
Revises: 0001
Created: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A plain ALTER TABLE ... ADD COLUMN on both databases (op.add_column, NOT batch mode:
    # batch mode would rebuild the whole table on SQLite). A constant default is allowed
    # with NOT NULL on SQLite, and Postgres fills it in instantly.
    op.add_column(
        "removedguest",
        sa.Column("left_themselves", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    # Dropping a column needs a table rebuild on older SQLite: batch mode does that.
    with op.batch_alter_table("removedguest", schema=None) as batch_op:
        batch_op.drop_column("left_themselves")
