# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Take a clinician out of a practice, handing each of their clients to a colleague.

The practice owner or an admin removes a clinician. Each client the leaver is
primary for gets a receiving clinician as primary; every grant the leaver
holds is ended; then the leaver's address grant, mapping and membership go
(``PostgresAllowlistRepository.remove``), so their next request is refused.
Nothing in the chart is deleted.

Every refusal is raised before anything is written, and the writes run in one
savepoint, so a removal happens whole or not at all. The caller commits, then
calls the membership hooks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from ..api_errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableEntityError,
)
from ..db import read_once_as
from ..db.models import PatientClinicianRow, PatientRow
from ..db.platform_models import BookingLinkRow, PracticeMemberRow
from ..db.practice_owner import is_owner, is_owner_or_admin
from ..groups.repository import GroupRepository
from ..models.enums import ClinicianRole
from ..portal.clinicians import practice_clinicians, practice_members
from ..repositories.postgres._grants import grant_in_force
from ..repositories.postgres.allowlist import PostgresAllowlistRepository
from ..repositories.postgres.patient_clinicians import acting_as, grant
from ..supervision import resync_supervisors_of

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from ..db.platform_models import PracticeRow
    from ..groups.service import Access, GroupService
    from ..models import User
    from ..repositories import PracticeAdminRepository, UserRepository


@dataclass(frozen=True)
class PrimaryChart:
    patient_id: str
    first_name: str
    last_name: str
    #: A chart still being created: not listed, and always given a receiver (``hand_over``).
    pending: bool


@dataclass(frozen=True)
class Leaver:
    """A clinician the caller may remove, with the address their access hangs on."""

    user: User
    email: str
    is_admin: bool


@dataclass(frozen=True)
class LedGroup:
    group_id: str
    name: str
    #: Nobody leads it with the leaver, so it needs a new leader.
    alone: bool


def led_groups(session: Session, schema: str, leaver_id: str) -> list[LedGroup]:
    """The active groups *leaver_id* leads. An ended group keeps its leaders as its record.

    A leader no longer in the practice leads nothing, so counts for nobody here.
    """
    repo = GroupRepository(session)
    in_practice = set(practice_clinicians(session, schema))
    return [
        LedGroup(group.id, group.name, set(repo.leaders(group.id)) & in_practice == {leaver_id})
        for group in repo.list_groups(leaver_id)
        if group.status == "active"
    ]


def check_group_leaders(
    groups: list[LedGroup], replacements: dict[str, str], allowed: list[str]
) -> None:
    """Refuse a removal that leaves a group nobody leads, or names a leader who can't lead it."""
    alone = [group for group in groups if group.alone]
    if set(replacements) - {group.group_id for group in alone}:
        raise UnprocessableEntityError(
            "One of those groups isn't one this clinician leads alone", code="NOT_THEIR_GROUP"
        )
    if set(replacements.values()) - set(allowed):
        raise UnprocessableEntityError(
            "A group can only go to another clinician in this practice", code="NOT_A_CLINICIAN"
        )
    missing = [group for group in alone if group.group_id not in replacements]
    if missing:
        raise BadRequestError(
            "Choose who leads " + ", ".join(group.name for group in missing),
            {"groups": [{"group_id": group.group_id, "name": group.name} for group in missing]},
            code="GROUP_WITHOUT_LEADER",
        )


def hand_over_groups(
    groups: GroupService,
    led: list[LedGroup],
    leaver_id: str,
    replacements: dict[str, str],
    now: datetime,
) -> dict[str, Access]:
    """Take the leaver off each group they lead; returns the access each change gave."""
    return {
        group.group_id: groups.replace_leader(
            group.group_id, leaver_id, replacements.get(group.group_id), now
        )
        for group in led
    }


def primary_charts(session: Session, clinician_id: str) -> list[PrimaryChart]:
    """Every chart *clinician_id* is primary for and that is not deleted, read as them."""
    rows = read_once_as(
        session,
        principal="app.current_user_id",
        value=clinician_id,
        statement=select(
            PatientRow.id, PatientRow.first_name, PatientRow.last_name, PatientRow.status
        )
        .join(PatientClinicianRow, PatientClinicianRow.patient_id == PatientRow.id)
        .where(
            PatientClinicianRow.user_id == clinician_id,
            PatientClinicianRow.role == ClinicianRole.PRIMARY.value,
            grant_in_force(),
            PatientRow.deleted_at.is_(None),
        )
        .order_by(PatientRow.last_name, PatientRow.first_name),
    )
    return [
        PrimaryChart(
            patient_id=str(row[0]),
            first_name=row[1] or "",
            last_name=row[2] or "",
            pending=row[3] == "pending",
        )
        for row in rows
    ]


def receivers(
    session: Session, practice: PracticeRow, leaver_id: str, users: UserRepository
) -> list[User]:
    """The practice's clinicians who may take the leaver's clients: active, and not the leaver."""
    found = []
    for user_id in practice_clinicians(session, practice.schema_name):
        user = users.get(user_id) if user_id != leaver_id else None
        if user is not None and user.status != "disabled":
            found.append(user)
    return found


def check_leaver(
    session: Session,
    practice: PracticeRow,
    caller: User,
    leaver_id: str,
    users: UserRepository,
    admins: PracticeAdminRepository,
) -> Leaver:
    """Refuse a removal the caller may not make: only the owner or an admin removes."""
    if not is_owner_or_admin(practice, caller):
        raise ForbiddenError(
            "Only the practice owner or a practice admin can remove a clinician",
            code="NOT_PRACTICE_ADMIN",
        )
    user = users.get(leaver_id)
    if user is None or leaver_id not in practice_members(session, practice.schema_name):
        raise NotFoundError("No member with that id in this practice", code="NOT_A_MEMBER")
    if is_owner(practice, user):
        raise BadRequestError(
            "The practice owner can't be removed from the practice", code="PRACTICE_OWNER"
        )
    is_admin = admins.is_admin(leaver_id)
    if is_admin and not is_owner(practice, caller):
        raise ForbiddenError(
            "Only the practice owner can remove a practice admin", code="NOT_PRACTICE_OWNER"
        )
    membership = session.get(PracticeMemberRow, leaver_id)
    email = (membership.claimed_email if membership else None) or user.email.lower()
    if not PostgresAllowlistRepository(session).is_allowed(email):
        # Access that no grant gave cannot be taken away here; the operator disables the account.
        raise BadRequestError(
            "This clinician's sign-in isn't managed by the practice, so it can't be removed here",
            code="NOT_REMOVABLE",
        )
    return Leaver(user=user, email=email, is_admin=is_admin)


def hand_over(
    charts: list[PrimaryChart],
    default_receiver: str | None,
    overrides: dict[str, str],
    allowed: list[str],
    caller_id: str,
) -> dict[str, str]:
    """Each chart's receiver: its override, else the default. Refuses gaps and strangers.

    A pending chart is not in the dialog, so it falls back to any named receiver, then the caller.
    """
    chart_ids = {chart.patient_id for chart in charts}
    if set(overrides) - chart_ids:
        raise UnprocessableEntityError(
            "One of those clients isn't this clinician's", code="NOT_THEIR_CLIENT"
        )
    named = set(overrides.values()) | ({default_receiver} if default_receiver else set())
    if named - set(allowed):
        raise UnprocessableEntityError(
            "Clients can only go to another clinician in this practice", code="NOT_A_CLINICIAN"
        )
    fallback = default_receiver or next(iter(overrides.values()), None) or caller_id
    plan = {
        chart.patient_id: overrides.get(chart.patient_id)
        or (fallback if chart.pending else default_receiver)
        for chart in charts
    }
    if any(receiver is None for receiver in plan.values()):
        raise BadRequestError(
            "Choose who takes each of this clinician's clients", code="CLIENT_WITHOUT_RECEIVER"
        )
    return {pid: receiver for pid, receiver in plan.items() if receiver is not None}


def remove(
    session: Session, leaver: Leaver, plan: dict[str, str], removed_by: str, now: datetime
) -> list[str]:
    """End the leaver's grants and booking links, give each client its receiver, cut access.

    Returns the clients whose grants were ended. Runs in one savepoint.
    """
    leaver_id = leaver.user.id
    # Read in the UPDATE's own snapshot, so it sees the chart while the leaver's grant still holds.
    chart_live = (
        select(PatientRow.deleted_at.is_(None))
        .where(PatientRow.id == PatientClinicianRow.patient_id)
        .scalar_subquery()
    )
    with session.begin_nested():
        # The leaver's primary rows leave the one-live-primary index before the receivers enter it.
        with acting_as(session, leaver_id):
            ended = session.execute(
                update(PatientClinicianRow)
                .where(PatientClinicianRow.user_id == leaver_id, grant_in_force())
                .values(expires_at=now)
                .returning(PatientClinicianRow.patient_id, PatientClinicianRow.role, chart_live)
            ).all()
        if any(
            role == ClinicianRole.PRIMARY.value and live and str(patient_id) not in plan
            for patient_id, role, live in ended
        ):
            # A chart made for the leaver after the plan was read would be left with no primary.
            raise ConflictError(
                "This clinician's clients changed. Check who takes each one and try again",
                code="CLIENTS_CHANGED",
            )
        by_receiver: dict[str, list[str]] = {}
        for patient_id, receiver in plan.items():
            by_receiver.setdefault(receiver, []).append(patient_id)
        for receiver, patient_ids in by_receiver.items():
            grant(session, receiver, patient_ids, ClinicianRole.PRIMARY, removed_by, now)
        session.execute(
            update(BookingLinkRow)
            .where(BookingLinkRow.user_id == leaver_id, BookingLinkRow.is_active)
            .values(is_active=False, updated_at=now)
        )
        PostgresAllowlistRepository(session).remove(leaver.email)
        resync_supervisors_of(session, leaver_id, now=now)
    return [str(row[0]) for row in ended]
