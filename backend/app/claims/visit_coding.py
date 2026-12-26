# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Signing a note writes its visit's billing codes; unlocking it marks them reopened.

The codes live on the visit, so whoever bills it reads them without the note.
Signing, unlocking and the backfill revisions are the only writers of these
columns. A visit is the client's appointment holding the note's session; a note
with no session codes nothing. Nothing here ever refuses a signature.

Every write goes through ``practice_code_visit``, so a colleague with a grant on
the client codes a visit their own row policies would not let them update.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text

from ..db import get_db_session
from ..db.practice_directory_definitions import CODED_COLUMNS
from ..models.audit import AuditAction
from ..utcnow import utc_now
from .reviewed_codes import note_signed_codes

if TYPE_CHECKING:
    from datetime import datetime

    from fastapi import Request

    from ..models import Note, User
    from ..services import AuditService

Written = tuple[str, tuple[str, ...]]
"""The visit written and the fields set, for its audit row."""

#: Every column signing writes when the note's review gives codes.
CODED_FIELDS = CODED_COLUMNS
#: What signing clears on a reopened visit the note never coded, when the review gives no codes.
CLEARED_FIELDS = ("codes_reopened", "billing_question", "billing_question_codes")

Write = Literal["coded", "cleared", "reopened"]
_CODE_VISIT = text(
    "SELECT practice_code_visit(CAST(:session AS uuid), CAST(:patient AS uuid), :write, "
    ":service_code, :add_on_code, :codes_source, :note_em_code, :note_add_on_code, "
    ":billing_question, CAST(:billing_question_codes AS jsonb), :codes_reopened, "
    ":codes_changed_at)"
)


class VisitCoding:
    """Writes through the request's session, opened only when a note has a visit.

    Each write is audited as an appointment update naming the fields, never their values.
    """

    def signed(self, note: Note, user: User, request: Request, audit: AuditService) -> None:
        _audit(self.write_signed(note, utc_now()), note, user, request, audit)

    def unlocked(self, note: Note, user: User, request: Request, audit: AuditService) -> None:
        _audit(self.write_unlocked(note), note, user, request, audit)

    def write_signed(self, note: Note, now: datetime) -> Written | None:
        """Write what ``note``'s review gives onto its visit."""
        if note.session_id is None:
            return None
        codes = note_signed_codes(note)
        if codes is None:
            values: dict[str, object] = {
                "codes_reopened": False,
                "billing_question": None,
                "billing_question_codes": None,
            }
            # Codes an earlier signature wrote stay reopened: no review stands behind them now.
            return self._write(note, "cleared", values, CLEARED_FIELDS)
        values = {
            "service_code": codes.em_code,
            "add_on_code": codes.add_on,
            "codes_source": "note",
            "note_em_code": codes.em_code,
            "note_add_on_code": codes.add_on,
            "billing_question": codes.question,
            "billing_question_codes": list(codes.question_codes) if codes.question_codes else None,
            "codes_reopened": False,
            # Stamped only when the code or add-on changes.
            "codes_changed_at": now,
        }
        return self._write(note, "coded", values, CODED_FIELDS)

    def write_unlocked(self, note: Note) -> Written | None:
        """Mark the codes of ``note``'s visit reopened until it is signed again."""
        if note.session_id is None:
            return None
        return self._write(note, "reopened", {"codes_reopened": True}, ("codes_reopened",))

    @staticmethod
    def _write(
        note: Note, write: Write, values: dict[str, object], fields: tuple[str, ...]
    ) -> Written | None:
        params = dict.fromkeys(CODED_COLUMNS) | values
        if params["billing_question_codes"] is not None:
            params["billing_question_codes"] = json.dumps(params["billing_question_codes"])
        appointment_id = (
            get_db_session()
            .execute(
                _CODE_VISIT,
                {"session": note.session_id, "patient": note.patient_id, "write": write, **params},
            )
            .scalar()
        )
        return (str(appointment_id), fields) if appointment_id is not None else None


def _audit(
    written: Written | None, note: Note, user: User, request: Request, audit: AuditService
) -> None:
    if written is not None:
        appointment_id, fields = written
        audit.log_appointment_action(
            AuditAction.APPOINTMENT_UPDATED,
            user,
            request,
            appointment_id,
            patient_id=note.patient_id,
            changes={"changed_fields": sorted(fields)},
        )


def get_visit_coding() -> VisitCoding:
    return VisitCoding()


__all__ = ["CLEARED_FIELDS", "CODED_FIELDS", "VisitCoding", "get_visit_coding"]
