"""add route_offsets

Revision ID: 8c361990c270
Revises: f3f7255bba23
Create Date: 2026-12-08 11:02:41.115163

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8c361990c270"
down_revision: str | Sequence[str] | None = "f3f7255bba23"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("""
        CREATE TABLE route_offsets (
            route_id TEXT NOT NULL,
            direction_id SMALLINT NOT NULL,
            service_id TEXT NOT NULL,
            stop_sequence INTEGER NOT NULL,
            stop_id TEXT NOT NULL,
            offset_s INTEGER NOT NULL,
            trip_id TEXT NOT NULL,
            PRIMARY KEY (route_id, direction_id, service_id, stop_sequence)
        )
    """)
    # The planner starts from the stops near the origin, on one service
    op.execute(
        "CREATE INDEX route_offsets_stop_service_idx"
        " ON route_offsets (stop_id, service_id)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TABLE route_offsets")
