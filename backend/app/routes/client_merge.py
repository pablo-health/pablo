# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Merge two records of one client, list a chart's merges, and the owner's undo.

Merging needs ``ClinicianAction.MERGE`` on both records (primary on both, or
the practice owner or an admin). Undo is the practice owner's alone.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from ..api_errors import (
    APIError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableEntityError,
)
from ..auth.service import _resolve_practice, require_baa_acceptance
from ..db import get_db_session
from ..db.platform_models import PracticeRow
from ..db.practice_owner import is_owner
from ..models import User  # noqa: TC001 — fastapi resolves the annotation at runtime
from ..models.audit import AuditAction, ResourceType
from ..patients.merge import UNDO_DAYS, MergeChoices, MergeRefused, merge_clients
from ..patients.merge_preview import preview_merge
from ..patients.merge_undo import move_stragglers, undo_merge, undo_preview
from ..permissions.clinician_roles import ClinicianAction, for_client, roles_held
from ..repositories.postgres.patient import _is_uuid
from ..services import AuditService, get_audit_service
from ..utcnow import utc_now

router = APIRouter(tags=["patients"])

Side = Literal["survivor", "merged"]


class MergeChoicesBody(BaseModel):
    fields: dict[str, Side] = Field(default_factory=dict)
    card: Side = "survivor"
    coverage: Side = "survivor"
    chart_history: dict[str, Side] = Field(default_factory=dict)


class MergeRequest(BaseModel):
    other_id: str
    choices: MergeChoicesBody = Field(default_factory=MergeChoicesBody)
    confirm_same_person: Literal[True]
    #: The last name the record that stays will carry, typed by the person merging.
    confirm_last_name: str


def merged_into(patient_id: str) -> str | None:
    """The record *patient_id* was merged into, if the caller may see that one."""
    found = (
        get_db_session()
        .execute(
            text(
                "SELECT survivor_id::text FROM client_merges WHERE merged_id::text = :p"
                " AND state = 'done'"
            ),
            {"p": patient_id},
        )
        .scalar_one_or_none()
    )
    return str(found) if found else None


def not_found_details(patient_id: str) -> dict[str, str]:
    """A missing chart's 404 details, pointing at the record it was merged into."""
    survivor = merged_into(patient_id)
    return {"patient_id": patient_id, **({"merged_into_id": survivor} if survivor else {})}


def refuse_restore_if_merged(patient_id: str) -> None:
    if merged_into(patient_id):
        raise ConflictError("Undo the merge instead", code="PATIENT_MERGED")


def _merge_ids(merge_id: str) -> tuple[str, str]:
    row = (
        get_db_session()
        .execute(
            text(
                "SELECT survivor_id::text, merged_id::text FROM client_merges WHERE id::text = :m"
            ),
            {"m": merge_id},
        )
        .one()
    )
    return (row[0], row[1])


def _refused(exc: MergeRefused) -> APIError:
    if exc.code == "client_not_found":
        return NotFoundError("Patient not found", {"reason": exc.code})
    if exc.code == "merge_not_found":
        return NotFoundError("Merge not found", {"reason": exc.code})
    details: dict[str, Any] = {"reason": exc.code}
    if exc.tables:
        details["tables"] = list(exc.tables)
    return ConflictError(exc.message, details, code=f"MERGE_{exc.code.upper()}")


def _require_merge(user: User, *patient_ids: str) -> None:
    for patient_id in patient_ids:
        # The owner may merge without a role on the client, so the role check
        # alone would let an id that is no client's reach the uuid casts.
        if not _is_uuid(patient_id):
            raise NotFoundError("Patient not found", {"patient_id": patient_id})
        for_client(user, patient_id).require(ClinicianAction.MERGE)


def _require_owner(user: User) -> None:
    resolved = _resolve_practice(user.id, user.email)
    practice = get_db_session().get(PracticeRow, resolved[0]) if resolved else None
    if practice is None or not is_owner(practice, user):
        raise ForbiddenError("Only the practice owner can undo a merge", code="OWNER_ONLY")


def _audit_row(patient_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """The keyword arguments of one merge audit row on *patient_id*."""
    return {
        "resource_type": ResourceType.PATIENT,
        "resource_id": patient_id,
        "patient_id": patient_id,
        "changes": changes,
    }


@router.get("/api/patients/{patient_id}/merge-preview")
def get_merge_preview(
    patient_id: str,
    other: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, Any]:
    """Both records side by side, which stays, what moves, and what needs a choice."""
    _require_merge(user, patient_id, other)
    # The same grant GET /chart-history and the card on file read through.
    readable = roles_held(user.id, (patient_id, other)).keys()
    try:
        preview = preview_merge(
            get_db_session(),
            caller_id=user.id,
            first_id=patient_id,
            second_id=other,
            readable=readable,
        )
    except MergeRefused as exc:
        raise _refused(exc) from exc
    for audited in (preview["survivor_id"], preview["merged_id"]):
        changes = {"survivor_id": preview["survivor_id"], "merged_id": preview["merged_id"]}
        audit.log(AuditAction.CLIENT_MERGE_PREVIEWED, user, request, **_audit_row(audited, changes))
    return preview


@router.post("/api/patients/{patient_id}/merge")
def post_merge(
    patient_id: str,
    body: MergeRequest,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, Any]:
    """Merge *other_id* and *patient_id* into one record; the older one keeps its id."""
    _require_merge(user, patient_id, body.other_id)
    session = get_db_session()
    choices = MergeChoices(
        fields=dict(body.choices.fields),
        card=body.choices.card,
        coverage=body.choices.coverage,
        chart_history=dict(body.choices.chart_history),
    )
    savepoint = session.begin_nested()
    try:
        result = merge_clients(
            session,
            caller_id=user.id,
            first_id=patient_id,
            second_id=body.other_id,
            choices=choices,
        )
        last_name = result.last_name
        if _folded(body.confirm_last_name) != _folded(last_name or "") or not last_name:
            raise UnprocessableEntityError(
                "Type the last name the merged record will have",
                {"field": "confirm_last_name"},
            )
    except MergeRefused as exc:
        savepoint.rollback()
        raise _refused(exc) from exc
    except BaseException:
        savepoint.rollback()
        raise
    savepoint.commit()
    session.commit()
    move_stragglers(session, result.merge_id)
    session.commit()
    changes = {
        "merge_id": result.merge_id,
        "survivor_id": result.survivor_id,
        "merged_id": result.merged_id,
        "fields_from_merged": result.from_merged,
        "moved": result.counts,
    }
    for audited in (result.survivor_id, result.merged_id):
        audit.log(AuditAction.CLIENT_MERGED, user, request, **_audit_row(audited, changes))
    return {
        "merge_id": result.merge_id,
        "survivor_id": result.survivor_id,
        "merged_id": result.merged_id,
        "moved": result.counts,
    }


def _folded(name: str) -> str:
    return " ".join(name.split()).casefold()


@router.get("/api/patients/{patient_id}/merges")
def list_merges(
    patient_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> list[dict[str, Any]]:
    """The merges this chart was part of: who, when, and until when undo is open."""
    permissions = for_client(user, patient_id)
    if permissions.role is None and not permissions.may(ClinicianAction.MERGE):
        raise NotFoundError("Patient not found", {"patient_id": patient_id})
    rows = (
        get_db_session()
        .execute(
            text(
                "SELECT id::text, survivor_id::text, merged_id::text, merged_by::text, merged_at,"
                " state, undo_closed_at, undone_at FROM client_merges"
                " WHERE survivor_id::text = :p OR merged_id::text = :p ORDER BY merged_at DESC"
            ),
            {"p": patient_id},
        )
        .all()
    )
    # Without a grant, the client is known only through its merges: none, and it is not ours.
    if permissions.role is None and not rows:
        raise NotFoundError("Patient not found", {"patient_id": patient_id})
    audit.log(
        AuditAction.PATIENT_VIEWED, user, request, **_audit_row(patient_id, {"view": "merges"})
    )
    return [
        {
            "merge_id": r.id,
            "survivor_id": r.survivor_id,
            "merged_id": r.merged_id,
            "merged_by": r.merged_by,
            "merged_at": r.merged_at,
            "state": r.state,
            "undone_at": r.undone_at,
            "undo_until": _undo_until(r.merged_at, r.state, r.undo_closed_at),
        }
        for r in rows
    ]


def _undo_until(merged_at: datetime, state: str, closed_at: datetime | None) -> datetime | None:
    """When undo closes, or None once it has (a claim went out, it was undone, 30 days passed)."""
    until = merged_at + timedelta(days=UNDO_DAYS)
    return until if state == "done" and closed_at is None and until > utc_now() else None


@router.get("/api/patient-merges/{merge_id}/undo-preview")
def get_undo_preview(
    merge_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, Any]:
    """Whether the merge can be undone, what added since would stay, and what goes back."""
    _require_owner(user)
    try:
        result = undo_preview(get_db_session(), merge_id, caller_id=user.id)
    except MergeRefused as exc:
        raise _refused(exc) from exc
    for audited in _merge_ids(merge_id):
        audit.log(
            AuditAction.CLIENT_MERGE_PREVIEWED,
            user,
            request,
            **_audit_row(audited, {"merge_id": merge_id, "undo": True}),
        )
    return {
        "merge_id": merge_id,
        "added_since": result.added_since,
        "carried": result.carried,
        "kept_edits": result.kept_edits,
    }


@router.post("/api/patient-merges/{merge_id}/undo")
def post_undo(
    merge_id: str,
    request: Request,
    user: User = Depends(require_baa_acceptance),
    audit: AuditService = Depends(get_audit_service),
) -> dict[str, Any]:
    """Split the merged records apart again, as they were before the merge."""
    _require_owner(user)
    session = get_db_session()
    savepoint = session.begin_nested()
    try:
        result = undo_merge(session, merge_id=merge_id, caller_id=user.id)
        ids = _merge_ids(merge_id)
    except MergeRefused as exc:
        savepoint.rollback()
        raise _refused(exc) from exc
    except BaseException:
        savepoint.rollback()
        raise
    savepoint.commit()
    session.commit()
    changes = {
        "merge_id": merge_id,
        "survivor_id": ids[0],
        "merged_id": ids[1],
        "kept_edits": result.kept_edits,
        "skipped": result.skipped,
        "carried": result.carried,
    }
    for audited in ids:
        audit.log(AuditAction.CLIENT_MERGE_UNDONE, user, request, **_audit_row(audited, changes))
    return {
        "merge_id": merge_id,
        "kept_edits": result.kept_edits,
        "skipped": result.skipped,
        "added_since": result.added_since,
        "carried": result.carried,
    }
