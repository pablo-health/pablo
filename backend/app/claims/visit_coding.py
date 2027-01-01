# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Signing a note writes its visit's billing codes; unlocking it marks them reopened.

The codes live on the visit, so whoever bills it reads them without the note.
Signing, unlocking, the backfill revisions and the visit's own clinician (choosing
codes, or editing the service code) are the only writers of these columns. A
visit is the client's appointment holding the note's session; a note with no
session codes nothing. Nothing here ever refuses a signature.

Signing and unlocking write through ``practice_code_visit``, so a colleague with
a grant on the client codes a visit their own row policies would not let them update.
Someone who bills (``billing_access.can_bill``) reads a colleague's codes through
``practice_visit_codes`` and sets them through ``practice_bill_visit_codes``, always
as hand-set, grant or not.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import case, select, text, update

from ..billing_access import can_bill
from ..db import get_db_session
from ..db.models import AppointmentRow
from ..db.practice_directory_definitions import (
    BILL_VISIT_CODES_FUNCTION,
    CHOSEN_COLUMNS,
    CODED_COLUMNS,
    VISIT_CODES_FUNCTION,
)
from ..models.audit import AuditAction
from ..notes.mdm import ADD_ON_CODES, EM_CODES
from ..utcnow import utc_now
from .reviewed_codes import ADD_ON_UNDECIDED, CODE_UNDECIDED, note_signed_codes

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from fastapi import Request
    from sqlalchemy.engine import Row

    from ..db.platform_models import PracticeRow
    from ..models import Note, User
    from ..services import AuditService

Written = tuple[str, tuple[str, ...]]
"""The visit written and the fields set, for its audit row."""

#: Every column signing writes when the note's review gives codes.
CODED_FIELDS = CODED_COLUMNS
#: What signing clears on a reopened visit the note never coded, when the review gives no codes.
CLEARED_FIELDS = ("codes_reopened", "billing_question", "billing_question_codes")
#: Every column a choice of codes writes, the clinician's own or a biller's.
CHOSEN_FIELDS = CHOSEN_COLUMNS


@dataclass(frozen=True)
class VisitCodes:
    """A visit's billing codes and their state; never anything from the note's text."""

    service_code: str | None
    add_on_code: str | None
    codes_source: str
    note_em_code: str | None
    note_add_on_code: str | None
    billing_question: str | None
    billing_question_codes: list[str] | None
    codes_reopened: bool


_COLUMNS = [getattr(AppointmentRow, f.name) for f in fields(VisitCodes)]


def read_visit_codes(appointment_id: str) -> VisitCodes | None:
    """The codes of ``appointment_id`` as the request's session sees the row."""
    statement = select(*_COLUMNS).where(AppointmentRow.id == appointment_id)
    row = get_db_session().execute(statement).first()
    return VisitCodes(*row) if row is not None else None


@dataclass(frozen=True)
class BilledVisit:
    """A visit as someone who bills reads it: whose it is, and its codes."""

    id: str
    user_id: str
    patient_id: str
    codes: VisitCodes


_BILLED = ", ".join(("id", "user_id", "patient_id", *(f.name for f in fields(VisitCodes))))
# nosemgrep: avoid-sqlalchemy-text -- constant function names; values are bound
_READ_BILLED = text(f"SELECT {_BILLED} FROM {VISIT_CODES_FUNCTION}(:id)")  # noqa: S608
_WRITE_BILLED = text(
    f"SELECT {_BILLED} FROM {BILL_VISIT_CODES_FUNCTION}(:id, :service_code, :add_on_code, :now)"  # noqa: S608
)


def _billed(row: Row[Any] | None) -> BilledVisit | None:
    if row is None:
        return None
    return BilledVisit(str(row.id), str(row.user_id), str(row.patient_id), VisitCodes(*row[3:]))


def read_billed_visit(
    practice: PracticeRow | None, user: User, appointment_id: str
) -> BilledVisit | None:
    """Any visit's codes in the practice, for someone who may bill; else ``None``.

    ``None`` too for an unknown or malformed id, or a deleted client.
    """
    if practice is None or not can_bill(practice, user):
        return None
    try:
        wanted = uuid.UUID(appointment_id)
    except ValueError:
        return None
    return _billed(get_db_session().execute(_READ_BILLED, {"id": wanted}).first())


def write_billed(
    appointment_id: str, em_code: str, add_on: str | None, now: datetime
) -> BilledVisit | None:
    """Set a colleague's visit codes by hand, for someone who bills; ``None`` if it is reopened.

    The database refuses anyone who does not bill, so check :func:`read_billed_visit` first.
    """
    params = {"id": appointment_id, "service_code": em_code, "add_on_code": add_on, "now": now}
    return _billed(get_db_session().execute(_WRITE_BILLED, params).first())


def _from_note(codes: VisitCodes, em_code: str, add_on: str | None) -> bool:
    """Whether the pair is one the note's review offered: its codes, or its question's answers."""
    if codes.billing_question == ADD_ON_UNDECIDED:
        return em_code == codes.note_em_code and (add_on is None or add_on in ADD_ON_CODES)
    if codes.billing_question == CODE_UNDECIDED:
        offered = codes.billing_question_codes or []
        return em_code in offered and add_on == codes.note_add_on_code
    if codes.codes_source == "note" and (em_code, add_on) == (
        codes.service_code,
        codes.add_on_code,
    ):
        return True  # an answered question's pair, saved again
    return codes.note_em_code is not None and (em_code, add_on) == (
        codes.note_em_code,
        codes.note_add_on_code,
    )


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

    def write_chosen(
        self, appointment_id: str, em_code: str, add_on: str | None, now: datetime
    ) -> VisitCodes | None:
        """Set the codes the clinician chose and close any open question.

        ``None`` when the visit is gone or its note is unlocked. The note's own
        codes are kept, so a hand choice can still be named against them.
        """
        current = read_visit_codes(appointment_id)
        if current is None:
            return None
        changed = (AppointmentRow.service_code.is_distinct_from(em_code)) | (
            AppointmentRow.add_on_code.is_distinct_from(add_on)
        )
        values = {
            "service_code": em_code,
            "add_on_code": add_on,
            "codes_source": "note" if _from_note(current, em_code, add_on) else "hand",
            "billing_question": None,
            "billing_question_codes": None,
            "codes_changed_at": case((changed, now), else_=AppointmentRow.codes_changed_at),
        }
        statement = (
            update(AppointmentRow)
            .where(AppointmentRow.id == appointment_id, AppointmentRow.codes_reopened.is_(False))
            .values(values)
            .returning(*_COLUMNS)
            .execution_options(synchronize_session=False)
        )
        row = get_db_session().execute(statement).first()
        return VisitCodes(*row) if row is not None else None

    def write_hand_edit(
        self, appointment_id: str, was: str | None, updates: Mapping[str, object], now: datetime
    ) -> tuple[str, ...]:
        """Mark the codes hand-set when an appointment edit moved the service code from ``was``.

        A code that is not E/M drops the add-on, which bills only beside one.
        Returns the fields written, for the edit's audit row.
        """
        code = updates.get("service_code", was)
        if code == was:
            return ()
        values: dict[str, object] = {"codes_source": "hand", "codes_changed_at": now}
        if code not in EM_CODES:
            values["add_on_code"] = None
        statement = (
            update(AppointmentRow)
            .where(AppointmentRow.id == appointment_id)
            .values(values)
            .execution_options(synchronize_session=False)
        )
        get_db_session().execute(statement)
        return tuple(sorted(values))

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


__all__ = [
    "CHOSEN_FIELDS",
    "CLEARED_FIELDS",
    "CODED_FIELDS",
    "BilledVisit",
    "VisitCodes",
    "VisitCoding",
    "get_visit_coding",
    "read_billed_visit",
    "read_visit_codes",
    "write_billed",
]
