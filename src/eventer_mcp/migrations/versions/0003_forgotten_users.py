"""forgotten users

`user.forgotten_at`: when the admin "forget" (Project 2's /forget) ended the user's
access. NULL = a normal user. rotate_token refuses forgotten users, so their access
can't quietly come back; `user list` marks them.

Revision ID: 0003
Revises: 0002
Created: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A nullable column: a plain ALTER TABLE ... ADD COLUMN on both databases (no rebuild
    # of `user`, which most tables point at).
    op.add_column("user", sa.Column("forgotten_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("user", schema=None) as batch_op:
        batch_op.drop_column("forgotten_at")
