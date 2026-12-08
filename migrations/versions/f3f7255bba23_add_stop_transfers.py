"""add stop_transfers

Revision ID: f3f7255bba23
Revises: 7becddb4867a
Create Date: 2026-12-08 10:04:03.501290

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f3f7255bba23"
down_revision: str | Sequence[str] | None = "7becddb4867a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # The primary key starts with from_stop_id, so it is also the index the
    # planner uses to find where you can walk from a stop
    op.execute("""
        CREATE TABLE stop_transfers (
            from_stop_id TEXT NOT NULL,
            to_stop_id TEXT NOT NULL,
            distance_m SMALLINT NOT NULL,
            PRIMARY KEY (from_stop_id, to_stop_id)
        )
    """)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE stop_transfers")
