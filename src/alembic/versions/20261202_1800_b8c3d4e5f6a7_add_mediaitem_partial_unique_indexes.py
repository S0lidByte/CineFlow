"""add partial unique indexes on MediaItem external IDs

Revision ID: b8c3d4e5f6a7
Revises: a7b2c3d4e5f6
Create Date: 2026-12-02 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8c3d4e5f6a7"
down_revision: str | None = "a7b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_NAME = "MediaItem"
_INDEX_SPECS: tuple[tuple[str, str], ...] = (
    ("ux_mediaitem_type_tmdb_id", "tmdb_id"),
    ("ux_mediaitem_type_tvdb_id", "tvdb_id"),
    ("ux_mediaitem_type_imdb_id", "imdb_id"),
)


def _table_exists() -> bool:
    bind = op.get_bind()
    return sa.inspect(bind).has_table(_TABLE_NAME)


def _existing_indexes() -> set[str]:
    bind = op.get_bind()
    return {
        str(idx["name"])
        for idx in sa.inspect(bind).get_indexes(_TABLE_NAME)
        if idx.get("name")
    }


def _deduplicate_external_id_rows(column_name: str) -> None:
    """Remove duplicate movie/show rows for the given external ID column, keeping best winner."""
    bind = op.get_bind()
    bind.execute(
        sa.text(
            f'UPDATE "{_TABLE_NAME}" SET "{column_name}" = NULL '
            f"WHERE \"{column_name}\" = ''"
        )
    )

    dup_groups = bind.execute(
        sa.text(
            f'SELECT "type", "{column_name}" FROM "{_TABLE_NAME}" '
            f"WHERE \"type\" IN ('movie', 'show') AND \"{column_name}\" IS NOT NULL "
            f'GROUP BY "type", "{column_name}" '
            f"HAVING COUNT(*) > 1"
        )
    ).fetchall()

    for item_type, external_val in dup_groups:
        candidate_ids = (
            bind.execute(
                sa.text(
                    f'SELECT "id" FROM "{_TABLE_NAME}" '
                    f'WHERE "type" = :item_type AND "{column_name}" = :external_val '
                    f"ORDER BY "
                    f"CASE WHEN \"last_state\" = 'Completed' THEN 0 "
                    f"WHEN \"last_state\" IN ('PartiallyCompleted', 'Downloaded', 'Scraped', 'Indexed') THEN 1 "
                    f"ELSE 2 END, "
                    f'CASE WHEN "indexed_at" IS NOT NULL THEN 0 ELSE 1 END, '
                    f'(CASE WHEN "imdb_id" IS NOT NULL THEN 1 ELSE 0 END '
                    f'+ CASE WHEN "tvdb_id" IS NOT NULL THEN 1 ELSE 0 END '
                    f'+ CASE WHEN "tmdb_id" IS NOT NULL THEN 1 ELSE 0 END) DESC, '
                    f'"id" ASC'
                ),
                {"item_type": item_type, "external_val": external_val},
            )
            .scalars()
            .all()
        )

        for loser_id in candidate_ids[1:]:
            bind.execute(
                sa.text(f'DELETE FROM "{_TABLE_NAME}" WHERE "id" = :loser_id'),
                {"loser_id": loser_id},
            )


def upgrade() -> None:
    """Normalize blank IDs, deduplicate pre-existing collisions, and create partial unique indexes."""
    if not _table_exists():
        return
    existing = _existing_indexes()
    for index_name, column_name in _INDEX_SPECS:
        _deduplicate_external_id_rows(column_name)
        if index_name not in existing:
            predicate = sa.text(
                f"{column_name} IS NOT NULL AND {column_name} != '' "
                f"AND type IN ('movie', 'show')"
            )
            op.create_index(
                index_name,
                _TABLE_NAME,
                ["type", column_name],
                unique=True,
                postgresql_where=predicate,
                sqlite_where=predicate,
            )


def downgrade() -> None:
    """Drop partial unique indexes on MediaItem external IDs."""
    if not _table_exists():
        return
    existing = _existing_indexes()
    for index_name, _column_name in reversed(_INDEX_SPECS):
        if index_name in existing:
            op.drop_index(index_name, table_name=_TABLE_NAME)
