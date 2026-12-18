# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A group session's notes: the shared summary, each member's lines, and signing them together.

Only a leader of the group writes or signs, after the session has ended. A
member who came gets a draft ``group_progress`` note on their own chart, with
no therapy session until it is signed. Signing writes, per member listed, a
``therapy_sessions`` row with an empty transcript and the signed note, and
marks the summary signed; a member left out is signed later. Saving returns
the name hits; signing refuses a note with any left.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select

from ..api_errors import ConflictError, ForbiddenError, NotFoundError, UnprocessableEntityError
from ..db.models import NoteRow, PatientRow, TherapySessionRow
from ..models.enums import SessionStatus, SessionType
from ..notes.builtin import GROUP_PROGRESS_DEFINITION
from ..portal.clinicians import clinician_name
from ..repositories.postgres.session import PostgresTherapySessionRepository
from ..services.group_note_hooks import (
    GroupSummary,
    MemberDraftRequest,
    MemberLines,
    draft_member_note,
    get_group_note_drafter_registry,
)
from .names import NameHit, Person, name_hits, replace_name
from .repository import ATTENDED
from .service import Access

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from ..db.group_session_models import GroupRow, GroupSessionRow
    from ..models import Note
    from ..models.note_signing import NoteSignature
    from ..services.note_service import NoteService
    from .repository import Attendance
    from .service import GroupService

GROUP_NOTE_TYPE = GROUP_PROGRESS_DEFINITION.key
ATTENDANCE_LINE = {"present": "Attended the group session.", "late": "Arrived late."}
LINE_KEYS = ("participation", "response", "plan")
_GROUP_SESSION = "group_session_id"
_DIFFERENT_PERSON = "different_person"
_LEFT_FOR_LEADER = "left_for_leader"

# Risk or crisis words in the leader's lines: such a note is not drafted, and is
# held out of signing until the leader writes it themselves. Errs toward flagging.
_SELF_OR_OTHER = (
    r"(myself|himself|herself|themselves|themself|someone|others|him|her|them"
    r"|(my|his|her|their) \w+)"
)
_RISK = re.compile(
    r"\b(suicid\w*|self[- ]?harm\w*|overdos\w*|homicid\w*|crisis|safety plan|988"
    rf"|(kill|hurt|harm|cut)\w* {_SELF_OR_OTHER}|cutting(?! (back|down|out)\b)"
    r"|wants? to die|wanting to die|better off dead|better off without (me|him|her|them)"
    r"|end\w* (my|his|her|their) life|end\w* it all|unalive\w*|too many pills"
    r"|(not|don't|doesn't|didn't|no longer) (want\w*|wish\w*) to (be here|live|wake up))\b",
    re.IGNORECASE,
)
# Clinical shorthand, matched in capitals only so "hi" and "si" in prose pass.
_RISK_SHORTHAND = re.compile(r"\b(SI|HI|NSSI|SIB)\b")


def is_risky(text: str) -> bool:
    return bool(_RISK.search(text) or _RISK_SHORTHAND.search(text))


@dataclass
class MemberNote:
    patient_id: str
    name: str
    attendance: str
    note: Note | None
    hits: list[NameHit] = field(default_factory=list)

    @property
    def left_for_leader(self) -> bool:
        return bool(self.note and (self.note.note_inputs or {}).get(_LEFT_FOR_LEADER))

    @property
    def fields(self) -> dict[str, str]:
        return fields_of(self.note) if self.note else dict.fromkeys(LINE_KEYS, "")

    @property
    def different_person(self) -> list[str]:
        return _cleared(self.note)

    @property
    def signed(self) -> bool:
        return bool(self.note and self.note.finalized_at is not None)


@dataclass
class GroupNotes:
    session: GroupSessionRow
    shape: str
    summary_hits: list[NameHit]
    members: list[MemberNote]


def summary_of(row: GroupSessionRow) -> GroupSummary:
    return GroupSummary(
        row.summary_topics or "", row.summary_exercises or "", row.summary_plan or ""
    )


def summary_text(summary: GroupSummary) -> str:
    """The summary as one block, copied into each member's note when signed."""
    parts = (("Topics", summary.topics), ("Exercises", summary.exercises), ("Plan", summary.plan))
    return "\n".join(f"{label}: {text.strip()}" for label, text in parts if text.strip())


def fields_of(note: Note) -> dict[str, str]:
    member = (note.content or {}).get("member") or {}
    return {key: str(member.get(key) or "") for key in LINE_KEYS}


def _content(summary: str, lines: MemberLines) -> dict[str, Any]:
    return {
        "group": {"group_summary": summary},
        "member": {key: getattr(lines, key) for key in LINE_KEYS},
    }


def _version(note: Note | None) -> tuple[Any, ...] | None:
    """What a save would overwrite: a note that differs was written by someone else."""
    if note is None:
        return None
    return (note.id, note.content, note.content_edited, note.note_inputs, note.finalized_at)


def _cleared(note: Note | None) -> list[str]:
    raw = (note.note_inputs or {}).get(_DIFFERENT_PERSON, "") if note else ""
    return [name for name in raw.split("\n") if name]


class GroupNotesService:
    def __init__(self, groups: GroupService, notes: NoteService) -> None:
        self.groups = groups
        self.notes = notes
        self.db = groups.session
        self.user = groups.user

    # -- reading ------------------------------------------------------------

    def _open(
        self, group_id: str, session_id: str, *, lock: bool = False
    ) -> tuple[GroupRow, dict[str, str], GroupSessionRow]:
        group, leaders, row = self.groups.meeting(group_id, session_id, lock=lock)
        if self.user.id not in leaders:
            raise ForbiddenError(
                "Only a leader of this group writes and signs its notes", code="CALLER_NOT_LEADER"
            )
        if row.status != "ended":
            raise ConflictError("End the session first", code="SESSION_NOT_ENDED")
        return group, leaders, row

    def _people(self, roll: dict[str, Attendance]) -> dict[str, Person]:
        # Read as the leaders, like the roll: a co-leader whose grant on a member
        # ended still has that member's names checked.
        return {pid: Person(pid, a.first, a.last, a.preferred) for pid, a in roll.items()}

    def _drafts(self, row: GroupSessionRow, patient_ids: Iterable[str]) -> dict[str, Note]:
        rows = self.db.execute(
            select(NoteRow.id, NoteRow.patient_id).where(
                NoteRow.patient_id.in_(list(patient_ids)),
                NoteRow.note_type == GROUP_NOTE_TYPE,
                NoteRow.note_inputs[_GROUP_SESSION].astext == row.id,
                NoteRow.deleted_at.is_(None),
            )
        ).all()
        return {str(pid): self.notes.get_note(str(nid), self.user.id) for nid, pid in rows}

    def review(self, group_id: str, session_id: str) -> GroupNotes:
        group, leaders, row = self._open(group_id, session_id)
        return self._review(group, leaders, row)

    def _review(self, group: GroupRow, leaders: dict[str, str], row: GroupSessionRow) -> GroupNotes:
        roll = self.groups.repo.attendance(row.id, leaders)
        people = self._people(roll)
        came = sorted((a for a in roll.values() if a.status in ATTENDED), key=lambda a: a.name)
        drafts = self._drafts(row, [a.patient_id for a in came])
        members = []
        for mark in came:
            note = drafts.get(mark.patient_id)
            others = [p for pid, p in people.items() if pid != mark.patient_id]
            text = "\n".join(fields_of(note).values()) if note else ""
            hits = (
                []
                if note is None or note.finalized_at
                else name_hits(text, others, different_person=_cleared(note))
            )
            members.append(
                MemberNote(mark.patient_id, mark.name, cast("str", mark.status), note, hits)
            )
        summary = summary_text(summary_of(row))
        return GroupNotes(row, group.note_shape, name_hits(summary, people.values()), members)

    # -- writing ------------------------------------------------------------

    def save_summary(self, group_id: str, session_id: str, summary: GroupSummary) -> GroupNotes:
        group, leaders, row = self._open(group_id, session_id, lock=True)
        if row.summary_status == "signed":
            raise ConflictError("The summary is signed", code="SUMMARY_SIGNED")
        row.summary_topics = summary.topics.strip() or None
        row.summary_exercises = summary.exercises.strip() or None
        row.summary_plan = summary.plan.strip() or None
        self.db.flush()
        return self._review(group, leaders, row)

    def save_member(
        self,
        group_id: str,
        session_id: str,
        patient_id: str,
        lines: MemberLines,
        *,
        as_written: bool,
    ) -> tuple[Note, GroupNotes]:
        """Draft (or keep as written) one member's note; *as_written* is the leader's own text.

        Lines with risk or crisis words are never drafted, and stay out of
        signing until saved *as_written*. The draft is written with no lock
        held, so the note is read again under the lock and the save refused if
        it was signed or changed meanwhile.
        """
        group, leaders, row = self._open(group_id, session_id)
        before = self._unsigned(self._attending(group, leaders, row, patient_id))
        drafting = not as_written and get_group_note_drafter_registry().drafter is not None
        risky = drafting and is_risky(" ".join(vars(lines).values()))
        drafted = None
        if drafting and not risky:
            drafted = draft_member_note(
                MemberDraftRequest(
                    self.groups.schema,
                    summary_of(row),
                    lines,
                    clinician_name(self.db, self.user.id) or "",
                )
            )
        # The model gateway commits the request on entry, and the session keeps
        # loaded rows as they were: drop them so the locked read sees the database.
        self.db.expire_all()
        group, leaders, row = self._open(group_id, session_id, lock=True)
        member = self._unsigned(self._attending(group, leaders, row, patient_id))
        if _version(member.note) != _version(before.note):
            raise ConflictError(
                "This note changed while yours was being drafted. "
                "Your lines are still here; save again to keep them.",
                code="NOTE_CHANGED",
            )
        inputs = {
            _GROUP_SESSION: row.id,
            _DIFFERENT_PERSON: "\n".join(_cleared(member.note)),
        }
        if risky:
            inputs[_LEFT_FOR_LEADER] = "risk"
        content = _content("", drafted or lines)
        note = self._write(member, content, inputs)
        return note, self._review(group, leaders, row)

    def resolve_name(
        self, group_id: str, session_id: str, patient_id: str, name: str, *, replace: bool
    ) -> tuple[Note, GroupNotes]:
        """Replace *name* in the note with "a group member", or remember it is someone else."""
        group, leaders, row = self._open(group_id, session_id, lock=True)
        member = self._attending(group, leaders, row, patient_id)
        if member.note is None or member.signed:
            raise ConflictError("There is no draft to change", code="NO_DRAFT_NOTE")
        hit = next((h for h in member.hits if h.name.casefold() == name.casefold()), None)
        if hit is None:
            raise NotFoundError("That name is not flagged in this note", code="NAME_NOT_FLAGGED")
        inputs = dict(member.note.note_inputs or {})
        fields = fields_of(member.note)
        if replace:
            fields = {key: replace_name(text, hit.name) for key, text in fields.items()}
        else:
            inputs[_DIFFERENT_PERSON] = "\n".join([*_cleared(member.note), hit.name])
        note = self._write(member, _content("", MemberLines(**fields)), inputs)
        return note, self._review(group, leaders, row)

    @staticmethod
    def _unsigned(member: MemberNote) -> MemberNote:
        if member.signed:
            raise ConflictError("This member's note is signed", code="NOTE_ALREADY_SIGNED")
        return member

    def _attending(
        self, group: GroupRow, leaders: dict[str, str], row: GroupSessionRow, patient_id: str
    ) -> MemberNote:
        member = next(
            (m for m in self._review(group, leaders, row).members if m.patient_id == patient_id),
            None,
        )
        if member is None:
            raise NotFoundError("This client did not come to this session", code="NOT_ATTENDING")
        return member

    def _write(self, member: MemberNote, content: dict[str, Any], inputs: dict[str, str]) -> Note:
        if member.note is None:
            return self.notes.create_standalone_note(
                patient_id=member.patient_id,
                note_type=GROUP_NOTE_TYPE,
                content=content,
                note_inputs=inputs,
                user_id=self.user.id,
            )
        stored = self.db.get(NoteRow, member.note.id)
        if stored is None:
            raise NotFoundError("Note not found", code="NOTE_NOT_FOUND")
        stored.content = content
        stored.content_edited = None
        stored.note_inputs = inputs
        self.db.flush()
        return self.notes.get_note(stored.id, self.user.id)

    # -- signing ------------------------------------------------------------

    def sign(  # noqa: PLR0913 — the meeting, who is signed, and the signature as entered
        self,
        group_id: str,
        session_id: str,
        patient_ids: list[str],
        *,
        signer_name: str,
        signer_credentials: str | None,
        now: datetime,
    ) -> list[tuple[Note, NoteSignature]]:
        """Sign the listed members' notes and the summary, in one transaction.

        422 naming the first note that cannot be signed: a name hit not yet
        resolved, a note left for the leader, missing lines, or a member who
        did not come. Absent and excused members get no note.
        """
        group, leaders, row = self._open(group_id, session_id, lock=True)
        review = self._review(group, leaders, row)
        summary = summary_text(summary_of(row))
        self._check_summary(review, summary)
        by_id = {m.patient_id: m for m in review.members}
        chosen = [self._signable(by_id.get(pid), pid, review.shape) for pid in patient_ids]
        if not chosen:
            raise UnprocessableEntityError("Choose whose notes to sign", code="NO_NOTES_CHOSEN")
        signed = []
        for member in chosen:
            content = _content(summary, self._lines(member))
            note = member.note or self._write(member, content, {_GROUP_SESSION: row.id})
            stored = self.db.get(NoteRow, note.id)
            if stored is None:
                raise NotFoundError("Note not found", code="NOTE_NOT_FOUND")
            stored.content = content
            stored.content_edited = None
            stored.session_id = self._therapy_session(row, member.patient_id, now)
            self.db.flush()
            signed.append(
                self.notes.sign_note(
                    note.id,
                    signer_name=signer_name,
                    signer_credentials=signer_credentials,
                    user_id=self.user.id,
                    now=now,
                )
            )
        if row.summary_status != "signed":
            row.summary_status = "signed"
            row.signed_by = self.user.id
            row.signed_at = now
            self.db.flush()
        return signed

    def release(self, group_id: str, session_id: str, now: datetime) -> Access:
        """After signing: end the group's grant on whoever came and left, once nothing is due."""
        group, leaders, row = self._open(group_id, session_id)
        came = [a.patient_id for a in self.groups.repo.attendance(row.id, leaders).values()]
        return Access(ended=self.groups.release(group.id, leaders, came, now))

    @staticmethod
    def _check_summary(review: GroupNotes, summary: str) -> None:
        if not summary:
            raise UnprocessableEntityError("Write the shared summary first", code="SUMMARY_EMPTY")
        if review.summary_hits:
            raise UnprocessableEntityError(
                "The shared summary names a member: "
                + ", ".join(h.name for h in review.summary_hits),
                {"names": [h.name for h in review.summary_hits]},
                code="SUMMARY_NAMES_MEMBER",
            )

    @staticmethod
    def _signable(member: MemberNote | None, patient_id: str, shape: str) -> MemberNote:
        if member is None:
            raise UnprocessableEntityError(
                "This client did not come to this session",
                {"patient_id": patient_id},
                code="NOT_ATTENDING",
            )
        details: dict[str, Any] = {"patient_id": patient_id, "name": member.name}
        if member.signed:
            raise UnprocessableEntityError(
                f"{member.name}'s note is already signed", details, code="NOTE_ALREADY_SIGNED"
            )
        if member.note is None and shape != "summary_and_attendance":
            raise UnprocessableEntityError(
                f"Write {member.name}'s note first", details, code="MEMBER_NOTE_MISSING"
            )
        if member.left_for_leader:
            raise UnprocessableEntityError(
                f"{member.name}'s note needs your own words before it is signed",
                details,
                code="NOTE_LEFT_FOR_LEADER",
            )
        if member.hits:
            raise UnprocessableEntityError(
                f"{member.name}'s note names another member: "
                + ", ".join(h.name for h in member.hits),
                {**details, "names": [h.name for h in member.hits]},
                code="NOTE_NAMES_MEMBER",
            )
        return member

    @staticmethod
    def _lines(member: MemberNote) -> MemberLines:
        if member.note is not None:
            return MemberLines(**fields_of(member.note))
        return MemberLines(ATTENDANCE_LINE[member.attendance], "", "")

    def _therapy_session(self, row: GroupSessionRow, patient_id: str, now: datetime) -> str:
        """The member's own session row for this meeting: no recording, an empty transcript."""
        number = PostgresTherapySessionRepository(self.db).get_session_number_for_patient(
            patient_id
        )
        session_id = str(uuid.uuid4())
        self.db.add(
            TherapySessionRow(
                id=session_id,
                user_id=self.user.id,
                patient_id=patient_id,
                session_date=row.start_at,
                session_number=number,
                status=SessionStatus.FINALIZED.value,
                transcript={"format": "txt", "content": ""},
                created_at=now,
                updated_at=now,
                scheduled_at=row.start_at,
                started_at=row.start_at,
                ended_at=row.end_at,
                session_type=SessionType.GROUP.value,
                duration_minutes=int((row.end_at - row.start_at).total_seconds() // 60),
                group_session_id=row.id,
            )
        )
        patient = self.db.get(PatientRow, patient_id)
        if patient is not None:
            patient.session_count = (patient.session_count or 0) + 1
            if patient.last_session_date is None or row.start_at > patient.last_session_date:
                patient.last_session_date = row.start_at
        self.db.flush()
        return session_id
