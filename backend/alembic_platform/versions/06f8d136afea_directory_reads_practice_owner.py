# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice directory role reads two columns of platform.practices

``rls_practice_billing`` on a practice's claims, claim_lines and claim_events
names no role, so the directory role evaluates it whenever a directory
function reads those tables; its owner arm reads ``owner_user_id`` and
``schema_name`` here. The role already holds USAGE on ``platform``
(``a6248b0a751e``). platform.practices has no row security, so it needs no
policy. The tenant half is ``practice_admins.user_id``.

Revision ID: 06f8d136afea
Revises: e5a8c3f17b42
Create Date: 2026-12-14
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "06f8d136afea"
down_revision: str | Sequence[str] | None = "e5a8c3f17b42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE = "pablo_practice_directory"
_TABLE = "platform.practices"
_COLUMNS = "owner_user_id, schema_name"


def upgrade() -> None:
    op.execute(f"GRANT SELECT ({_COLUMNS}) ON {_TABLE} TO {_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT ({_COLUMNS}) ON {_TABLE} FROM {_ROLE}")  # noqa: S608 — constants
