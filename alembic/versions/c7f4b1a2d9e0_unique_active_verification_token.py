"""unique active verification token

Revision ID: c7f4b1a2d9e0
Revises: 626c5878118d
Create Date: 2026-12-18 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7f4b1a2d9e0"
down_revision: str | None = "626c5878118d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX_NAME = "uq_verification_tokens_active_identity_purpose"


def upgrade() -> None:
    """Upgrade schema."""
    _ensure_no_duplicate_active_tokens()

    op.create_index(
        _INDEX_NAME,
        "verification_tokens",
        ["identity_id", "purpose"],
        unique=True,
        postgresql_where=sa.text("used_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(_INDEX_NAME, table_name="verification_tokens")


def _ensure_no_duplicate_active_tokens() -> None:
    """Проверить отсутствие нескольких пригодных токенов у одной записи.

    Raises
    ------
    RuntimeError
        Если в существующих данных найдены учётные записи с более чем
        одним пригодным токеном одного назначения. Создание частичного
        уникального индекса в таком состоянии невозможно.
    """
    bind = op.get_bind()

    duplicates = bind.execute(
        sa.text(
            """
            SELECT identity_id, purpose, COUNT(*) AS active_count
            FROM verification_tokens
            WHERE used_at IS NULL
            GROUP BY identity_id, purpose
            HAVING COUNT(*) > 1
            """
        )
    ).all()

    if duplicates:
        details = ", ".join(
            f"identity_id={row.identity_id}, purpose={row.purpose}, "
            + f"count={row.active_count}"
            for row in duplicates
        )
        raise RuntimeError(
            "Cannot create unique index for active verification tokens: "
            + f"duplicate active tokens found ({details})."
        )
