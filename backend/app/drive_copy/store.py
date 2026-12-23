# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reads and writes the practice's one ``practice_drive_copy`` row.

Runs on the request's tenant-scoped session; the schema is the boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ..db.drive_copy_models import PracticeDriveCopyRow
from .google_drive import TOKEN_REVOKED

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


CONNECTOR_NOT_ADMIN = "CONNECTOR_NOT_ADMIN"
TOKEN_UNREADABLE = "TOKEN_UNREADABLE"  # noqa: S105 — an error code, not a secret

#: Run failures that only an administrator's new connect can fix.
RECONNECT_ERROR_CODES = frozenset({TOKEN_REVOKED, CONNECTOR_NOT_ADMIN, TOKEN_UNREADABLE})


class AlreadyConnectedError(Exception):
    """The practice already has a Drive connected."""


@dataclass
class DriveCopyStore:
    session: Session

    def get(self) -> PracticeDriveCopyRow | None:
        return self.session.scalars(select(PracticeDriveCopyRow).limit(1)).first()

    def add(self, row: PracticeDriveCopyRow) -> None:
        """Insert the row, or raise AlreadyConnectedError when another connect won the race."""
        try:
            with self.session.begin_nested():
                self.session.add(row)
        except IntegrityError as exc:
            raise AlreadyConnectedError from exc

    def delete(self) -> None:
        self.session.execute(delete(PracticeDriveCopyRow))
