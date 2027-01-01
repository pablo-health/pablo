# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The one writer of ``patient_clinicians`` grants.

A grant row is visible to, and writable by, only the clinician it names
(``rls_user_isolation``), so every write here runs as that clinician
(:func:`as_clinician`). Who may cause a write is decided by the caller:
chart creation, coverage and the clinicians routes. A clinician holds at most
one row per client, so a change of role is an upsert of that row.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert

from ...api_errors import ConflictError
from ...db import read_once_as
from ...db.models import PatientClinicianRow, PatientRow
from ...models.enums import ClinicianRole
from ...permissions import practice_roles
from ._grants import grant_in_force

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from datetime import datetime

    from sqlalchemy import ColumnElement, Executable
    from sqlalchemy.orm import Session


@contextmanager
def acting_as(session: Session, user_id: str) -> Iterator[None]:
    """Run a block as *user_id*, then put the caller's identity back.

    The setting is transaction-local and made inside a savepoint, so a failed
    statement reverts it, and nothing re-arms the borrowed identity later.
    Pending ORM writes are flushed before the identity is handed back.
    """
    savepoint = session.begin_nested()
    try:
        previous = session.execute(
            text("SELECT current_setting('app.current_user_id', true)")
        ).scalar()
        session.execute(
            text("SELECT set_config('app.current_user_id', :value, true)"), {"value": user_id}
        )
        yield
        session.flush()
        session.execute(
            text("SELECT set_config('app.current_user_id', :value, true)"),
            {"value": previous or ""},
        )
    except BaseException:
        savepoint.rollback()
        raise
    savepoint.commit()


def as_clinician(session: Session, user_id: str, statement: Executable) -> list[tuple[str]]:
    """Run one write as *user_id* (:func:`acting_as`)."""
    with acting_as(session, user_id):
        return [(row[0],) for row in session.execute(statement).all()]


def grant(  # noqa: PLR0913 — the row's columns
    session: Session,
    user_id: str,
    patient_ids: Sequence[str],
    role: ClinicianRole,
    granted_by: str,
    now: datetime,
    *,
    starts_at: datetime | None = None,
    expires_at: datetime | None = None,
    away_period_id: str | None = None,
    only_over: ColumnElement[bool] | None = None,
) -> list[str]:
    """Give *user_id* the grant on each client, replacing the row they hold. Returns those written.

    *only_over* limits which existing rows may be replaced; a client whose row
    fails it keeps that row and is left out of the result.
    """
    if not patient_ids:
        return []
    if practice_roles.is_staff(session, user_id):
        # The database refuses it too; this gives the caller a clean answer.
        raise ConflictError("A staff member can't hold a client", code="STAFF_CANNOT_HOLD_CLIENTS")
    values = [
        {
            "patient_id": patient_id,
            "user_id": user_id,
            "role": role.value,
            "granted_at": now,
            "granted_by": granted_by,
            "starts_at": starts_at,
            "expires_at": expires_at,
            "away_period_id": away_period_id,
        }
        for patient_id in patient_ids
    ]
    proposed = insert(PatientClinicianRow).values(values)
    statement = proposed.on_conflict_do_update(
        index_elements=["patient_id", "user_id"],
        set_={
            column: proposed.excluded[column]
            for column in (
                "role",
                "granted_at",
                "granted_by",
                "starts_at",
                "expires_at",
                "away_period_id",
            )
        },
        where=only_over,
    ).returning(PatientClinicianRow.patient_id)
    return [str(row[0]) for row in as_clinician(session, user_id, statement)]


def expire(session: Session, patient_id: str, user_id: str, at: datetime) -> bool:
    """End *user_id*'s grant on the client at *at*. False when they held none in force."""
    statement = (
        update(PatientClinicianRow)
        .where(
            PatientClinicianRow.patient_id == patient_id,
            PatientClinicianRow.user_id == user_id,
            grant_in_force(),
        )
        .values(expires_at=at)
        .returning(PatientClinicianRow.patient_id)
    )
    if not as_clinician(session, user_id, statement):
        return False
    # A cycle at import time: supervision writes its grants through this module.
    from ...supervision import resync_supervisors_of  # noqa: PLC0415

    resync_supervisors_of(session, user_id, now=at)
    return True


def live_grants(
    session: Session, clinician_ids: Sequence[str], patient_id: str
) -> dict[str, ClinicianRole]:
    """Each of *clinician_ids* holding a grant in force on the live chart, with its role.

    Asked of each clinician in turn, as them, since nobody can see a
    colleague's grant. Empty when the chart is deleted, pending or not here.
    """
    found: dict[str, ClinicianRole] = {}
    for clinician_id in clinician_ids:
        rows = read_once_as(
            session,
            principal="app.current_user_id",
            value=clinician_id,
            statement=select(PatientClinicianRow.role)
            .join(PatientRow, PatientRow.id == PatientClinicianRow.patient_id)
            .where(
                PatientClinicianRow.patient_id == patient_id,
                PatientClinicianRow.user_id == clinician_id,
                grant_in_force(),
                PatientRow.deleted_at.is_(None),
                PatientRow.status != "pending",
            ),
        )
        if rows:
            found[clinician_id] = ClinicianRole(rows[0][0])
    return found
