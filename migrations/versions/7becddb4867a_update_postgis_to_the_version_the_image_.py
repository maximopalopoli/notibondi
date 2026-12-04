"""update postgis to the version the image ships

Revision ID: 7becddb4867a
Revises: 9e1f4c2b7a10
Create Date: 2026-12-04 12:03:22.200507

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7becddb4867a"
down_revision: str | Sequence[str] | None = "9e1f4c2b7a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Move PostGIS to the version the database image ships.

    The image went from postgis/postgis:17-3.5 to 17-3.6 (2026-12-04). The
    library file is postgis-3 in both, so an old database keeps working with
    the new image, but its SQL objects stay at 3.5 until this runs. On a new
    database CREATE EXTENSION already made it 3.6, and this does nothing.
    """
    op.execute("ALTER EXTENSION postgis UPDATE")


def downgrade() -> None:
    """Nothing: PostGIS has no scripts to go back to an older version, and the
    3.5 SQL objects would need the old image anyway."""
