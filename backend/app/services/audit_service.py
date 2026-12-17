# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Audit logging service for HIPAA compliance."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from ..models.audit import (
    ACTOR_COMPONENT_MAX_LENGTH,
    ACTOR_TYPE_CLINICIAN,
    ACTOR_TYPE_PATIENT,
    ACTOR_TYPE_SYSTEM,
    LIST_READ_IDS_PER_ROW,
    PHI_FIELD_NAMES,
    VIA_LIST,
    VIA_RECORD,
    VIAS,
    AuditAction,
    AuditCursor,
    AuditLogEntry,
    ResourceType,
)
from ..repositories.audit import AuditRepository, InMemoryAuditRepository
from ..request_context import extract_request_context
from .audit_coalesce import (
    _CALENDAR_DAY_KEY_TTL_SECONDS,
    _COALESCED_READ_ACTION_VALUES,
    _REGISTERED_WINDOWS,
    CoalesceWindow,
    _action_value,
    register_coalesced_read,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from datetime import datetime

    from fastapi import Request

    from ..models import Patient, User
    from ..models.session import TherapySession

logger = logging.getLogger(__name__)

# What callers import from here, including names defined elsewhere.
__all__ = [
    "ACTOR_TYPE_CLINICIAN",
    "ACTOR_TYPE_SYSTEM",
    "AuditService",
    "CoalesceWindow",
    "InMemoryAuditRepository",
    "get_audit_service",
    "register_coalesced_read",
]


class AuditService:
    """Service for logging PHI access and modifications.

    HIPAA § 164.312(b) requires persistent audit records. Writes go through
    an AuditRepository (Postgres in production). Never falls back to stdout
    — a missing repo in production is a configuration bug, not a valid mode.
    """

    def __init__(self, repo: AuditRepository) -> None:
        self._repo = repo
        # Entries collected by :meth:`batched`, each with whether it may
        # coalesce; None outside a batch.
        self._batch: list[tuple[AuditLogEntry, bool]] | None = None
        # How the records were reached, for entries logged inside a batch.
        self._via: str | None = None

    @contextmanager
    def batched(self, via: str | None = None) -> Iterator[None]:
        """Persist every entry logged inside the block together, on exit.

        ``via`` says how the records were reached (``VIAS``); it is stamped
        on every entry inside the block that does not name its own.

        For a list view that audits one read per row this turns N Redis
        round-trips, N INSERT flushes and N mirror writes into one of each.
        The rows are the same rows: one per record, same coalescing window,
        and a failed write still fails the request. Only the trip count
        changes. Nested blocks join the outermost one.

        If the block raises, nothing collected is written. The response
        that would have disclosed those records was never sent, so there is
        no access to record; the exception is the record of what happened.
        """
        outer_via, self._via = self._via, via or self._via
        try:
            if self._batch is not None:
                yield
                return
            self._batch = []
            try:
                yield
            except BaseException:
                self._batch = None
                raise
            entries, self._batch = self._batch, None
            self._persist_many(entries)
        finally:
            self._via = outer_via

    @staticmethod
    def _coalesce_ttl() -> int:
        from ..settings import get_settings

        return get_settings().audit_read_coalesce_seconds

    @staticmethod
    def _coalesce_key(entry: AuditLogEntry) -> str:
        return f"audit:seen:{entry.user_id}:{entry.action}:{entry.via}:{entry.resource_id}"

    def _coalesce_gate(self, entry: AuditLogEntry) -> tuple[str, int] | None:
        """The Redis key and expiry that gate ``entry``, or ``None`` if it is never coalesced.

        A registered action (``register_coalesced_read``) uses its own window
        whatever ``audit_read_coalesce_seconds`` says. A built-in coalesced
        read uses that setting, and is not coalesced when it is 0. A
        calendar-day window dates its key by the entry's own UTC timestamp,
        so the first read of each day writes its row.
        """
        window = _REGISTERED_WINDOWS.get(entry.action)
        if window is not None:
            if window.calendar_day:
                day = entry.timestamp[:10]
                return f"{self._coalesce_key(entry)}:{day}", _CALENDAR_DAY_KEY_TTL_SECONDS
            return self._coalesce_key(entry), window.seconds
        if entry.action not in _COALESCED_READ_ACTION_VALUES:
            return None
        ttl = self._coalesce_ttl()
        if ttl <= 0:
            return None
        return self._coalesce_key(entry), ttl

    def _should_skip_duplicate(self, entry: AuditLogEntry) -> bool:
        """True if this exact read was already recorded in the active window.

        Uses Redis (the instance backing rate-limit / idle-session) as a
        cross-instance dedup gate: ``SET key 1 NX EX ttl`` is atomic and
        self-expiring, so the first read in a window sets the key and writes
        the row, and repeats within ``ttl`` collapse. The window is FIXED
        (the key expires ``ttl`` after the first access, not extended on
        hits), guaranteeing at least one durable access record per work
        window rather than suppressing for hours of continuous work.

        Fails OPEN: a disabled/absent client or any Redis error falls through
        to writing the row. For audit the safe failure is a duplicate row,
        never a dropped access — the inverse of idle_session's fail-closed
        posture. Redis only decides WHETHER to write; Postgres remains the
        synchronous system-of-record and never stores the event itself.
        """
        gate = self._coalesce_gate(entry)
        if gate is None:
            return False
        key, ttl = gate
        try:
            from ..redis_client import get_redis_client

            redis = get_redis_client()
            if redis is None:
                return False
            # True when the key was set (first access), None when it already
            # existed (already logged this window) -> skip the duplicate.
            first_time = redis.set(key, "1", nx=True, ex=ttl)
            return first_time is None
        except Exception:
            logger.warning("Audit coalesce check failed; writing row (fail-open)", exc_info=True)
            return False

    def _duplicates_in(self, entries: list[tuple[AuditLogEntry, bool]]) -> list[bool]:
        """The batch form of :meth:`_should_skip_duplicate`: one flag per entry.

        Every coalescable entry's ``SET NX`` goes to Redis in one pipeline,
        so a hundred-row page costs one round-trip. Two reads of the same
        record in one batch collapse the same way two requests would: the
        second ``SET NX`` finds the first one's key. Fails open as a whole;
        a Redis problem writes every row.
        """
        skip = [False] * len(entries)
        gated = [
            (i, gate)
            for i, (entry, coalesce) in enumerate(entries)
            if coalesce and (gate := self._coalesce_gate(entry)) is not None
        ]
        if not gated:
            return skip
        try:
            from ..redis_client import get_redis_client

            redis = get_redis_client()
            if redis is None:
                return skip
            pipe = redis.pipeline()
            for _i, (key, ttl) in gated:
                pipe.set(key, "1", nx=True, ex=ttl)
            for (i, _gate), first_time in zip(gated, pipe.execute(), strict=True):
                skip[i] = first_time is None
        except Exception:
            logger.warning("Audit coalesce check failed; writing rows (fail-open)", exc_info=True)
            return [False] * len(entries)
        return skip

    @staticmethod
    def _prepare(entry: AuditLogEntry) -> None:
        if entry.via is None and entry.action.endswith(("_viewed", "_viewed_restricted")):
            # A read that names no other path is a read of the one record.
            entry.via = VIA_RECORD
        if entry.via is not None and entry.via not in VIAS:
            msg = f"unknown audit via {entry.via!r}"
            raise ValueError(msg)
        if entry.changes is not None:
            _assert_changes_phi_free(entry.changes)
        if entry.actor_component is not None:
            # A component label is a developer-supplied constant, so a value
            # too long for the column is a bug in the caller, not user input.
            # Truncate rather than raise: losing the tail of a label is a far
            # better outcome than losing the audit row (a failed audit write
            # fails the request).
            entry.actor_component = entry.actor_component[:ACTOR_COMPONENT_MAX_LENGTH]

    def _persist(self, entry: AuditLogEntry, *, coalesce: bool = True) -> None:
        if entry.via is None:
            entry.via = self._via
        self._prepare(entry)
        if self._batch is not None:
            self._batch.append((entry, coalesce))
            return
        if coalesce and self._should_skip_duplicate(entry):
            return
        try:
            self._repo.append(entry)
        except Exception:
            # Logging the audit failure is safe (no PHI in the entry itself
            # after the cleanup). Re-raise: a failing audit write must fail
            # the request — a silent miss is a HIPAA gap.
            logger.exception(
                "Failed to persist audit log entry id=%s action=%s", entry.id, entry.action
            )
            raise
        self._mirror([entry])

    def _persist_many(self, entries: list[tuple[AuditLogEntry, bool]]) -> None:
        skip = self._duplicates_in(entries)
        kept = [e for (e, _c), s in zip(entries, skip, strict=True) if not s]
        if not kept:
            return
        try:
            self._repo.append_many(kept)
        except Exception:
            logger.exception(
                "Failed to persist %d audit log entries (first id=%s action=%s)",
                len(kept),
                kept[0].id,
                kept[0].action,
            )
            raise
        self._mirror(kept)

    @staticmethod
    def _mirror(entries: list[AuditLogEntry]) -> None:
        """Best-effort dual-write to Cloud Logging, after Postgres succeeded.

        Postgres is the system of record; Cloud Logging is the tamper-evident
        mirror. The import sits inside the flag check so environments without
        google-cloud-logging installed (tests, local dev with the flag off)
        never load it. The try/except is belt-and-suspenders: the writer
        already swallows, but a refactor there must never turn a mirror-write
        failure into a request failure.
        """
        from ..settings import get_settings

        if not get_settings().audit_dual_write_enabled:
            return
        try:
            from .audit_cloud_logging import write_many_to_cloud_logging, write_to_cloud_logging

            if len(entries) == 1:
                write_to_cloud_logging(entries[0])
            else:
                write_many_to_cloud_logging(entries)
        except Exception:
            logger.warning(
                "Audit dual-write to Cloud Logging failed for %d entries (first id=%s); "
                "Postgres rows already persisted",
                len(entries),
                entries[0].id,
                exc_info=True,
            )

    def log(
        self,
        action: AuditAction | str,
        user: User,
        request: Request | None,
        resource_type: ResourceType,
        resource_id: str,
        patient: Patient | None = None,
        session: TherapySession | None = None,
        changes: dict[str, Any] | None = None,
        actor_type: str = ACTOR_TYPE_CLINICIAN,
        actor_component: str | None = None,
        patient_id: str | None = None,
        via: str | None = None,
        *,
        coalesce: bool = True,
    ) -> AuditLogEntry:
        """Log an audit event. ``patient_id`` stands in for ``patient`` with no chart to pass.

        ``coalesce=False`` keeps a row that records a decision, not a look,
        even when its action is a coalesced read.

        ``request`` is ``None`` on off-request paths (completion callbacks,
        Cloud Tasks workers): the row then has no ip or user agent.

        ``user`` is the principal the row is SCOPED to — the identity the
        write runs under, which for every authenticated path is also who
        acted. ``actor_type`` is what separates the two: a public surface
        passes ``ACTOR_TYPE_ANONYMOUS`` so the row stops claiming its owner
        did the thing.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=actor_type,
            actor_component=actor_component,
            action=_action_value(action),
            resource_type=resource_type.value,
            resource_id=resource_id,
            patient_id=patient.id if patient else patient_id,
            session_id=session.id if session else None,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
            via=via,
        )
        self._persist(entry, coalesce=coalesce)
        return entry

    def log_list_read(
        self,
        action: AuditAction,
        user: User,
        request: Request,
        *,
        screen: str,
        via: str,
        resource_type: ResourceType,
        records: Sequence[tuple[str, str | None]],
        changes: dict[str, Any] | None = None,
    ) -> None:
        """One uncoalesced row per load naming its (id, patient id) records, split never cut."""
        if action in _COALESCED_READ_ACTION_VALUES or action in _REGISTERED_WINDOWS:
            msg = f"{action} is a coalesced read; a list row needs its own action"
            raise ValueError(msg)
        for start in range(0, len(records), LIST_READ_IDS_PER_ROW):
            chunk = records[start : start + LIST_READ_IDS_PER_ROW]
            patient_ids = sorted({p for _r, p in chunk if p})
            row: dict[str, Any] = {"screen": screen, "count": len(records)}
            if resource_type is not ResourceType.PATIENT:
                row["ids"] = [r for r, _p in chunk]
            self.log(
                action,
                user,
                request,
                resource_type=resource_type,
                resource_id=screen,
                patient_id=patient_ids[0] if len(patient_ids) == 1 else None,
                changes={**row, "patient_ids": patient_ids, **(changes or {})},
                via=via,
            )

    def log_session_list(
        self, user: User, request: Request, screen: str, sessions: Iterable[TherapySession]
    ) -> None:
        records = [(s.id, s.patient_id) for s in sessions]
        self.log_list_read(
            AuditAction.SESSION_LISTED,
            user,
            request,
            screen=screen,
            via=VIA_LIST,
            resource_type=ResourceType.SESSION,
            records=records,
        )

    def log_patient_principal_action(
        self,
        action: AuditAction | str,
        request: Request | None,
        patient_id: str,
        resource_type: ResourceType,
        resource_id: str,
        session_id: str | None = None,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record something a PATIENT did, acting as themselves.

        Distinct from :meth:`log_patient_action`, which records a clinician
        acting ON a patient. Here the patient is the actor, so their id is
        what the row is scoped to — ``user_id`` holds whoever acted, and on
        this path that is the patient. ``patient_id`` carries the subject,
        which for a self-action is the same person; keeping both columns
        populated means a query for "everything about this patient" and a
        query for "everything this actor did" both find the row.

        There is no ``user`` argument because there is no clinician in the
        room. A patient principal arms a different GUC and has no ``User``
        record, which is exactly why :meth:`log` cannot serve this path.

        ``changes`` stays PHI-free like everywhere else: it records that a
        disclosure or a write happened, never what was said.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=patient_id,
            actor_type=ACTOR_TYPE_PATIENT,
            action=_action_value(action),
            resource_type=resource_type.value,
            resource_id=resource_id,
            patient_id=patient_id,
            session_id=session_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_patient_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        patient: Patient,
        changes: dict[str, Any] | None = None,
        actor_type: str = ACTOR_TYPE_CLINICIAN,
        actor_component: str | None = None,
        *,
        coalesce: bool = True,
    ) -> AuditLogEntry:
        return self.log(
            action=action,
            user=user,
            request=request,
            resource_type=ResourceType.PATIENT,
            resource_id=patient.id,
            patient=patient,
            changes=changes,
            actor_type=actor_type,
            actor_component=actor_component,
            coalesce=coalesce,
        )

    def log_session_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request | None,
        session: TherapySession,
        patient: Patient | None = None,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        return self.log(
            action=action,
            user=user,
            request=request,
            resource_type=ResourceType.SESSION,
            resource_id=session.id,
            patient=patient,
            session=session,
            changes=changes,
        )

    def log_note_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        note_id: str,
        patient_id: str | None,
        session_id: str | None,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Audit a note-scoped operation.

        Notes are PHI-adjacent. We reuse ``ResourceType.SESSION`` (the
        clinical-content resource family) so admins can run a single
        query against ``resource_type='session'`` to see all reads/writes
        of clinical artifacts. Standalone notes (no session_id) record
        ``session_id=NULL`` and the note's own id under ``resource_id``.
        """
        ip_address, user_agent = extract_request_context(request)
        if changes is not None:
            _assert_changes_phi_free(changes)
        entry = AuditLogEntry(
            user_id=user.id,
            action=_action_value(action),
            resource_type=ResourceType.SESSION.value,
            resource_id=note_id,
            patient_id=patient_id,
            session_id=session_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_chat_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        conversation_id: str,
        patient_id: str,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Audit a chat-conversation lifecycle event (THERAPY-bhv).

        Per design doc §10.4, the chat primitive follows a two-tier audit
        policy: lifecycle events (create/archive/purge/promote/blocked)
        land here; per-turn forensic detail (content, manifest, token
        counts) lives on the ``chat_messages`` row. Callers must keep
        ``changes`` PHI-free — ids, counts, hashes, enum codes only.
        """
        ip_address, user_agent = extract_request_context(request)
        if changes is not None:
            _assert_changes_phi_free(changes)
        entry = AuditLogEntry(
            user_id=user.id,
            action=_action_value(action),
            resource_type=ResourceType.CHAT_CONVERSATION.value,
            resource_id=conversation_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_patient_document_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        document_id: str,
        patient_id: str,
        mime_type: str | None = None,
        size_bytes: int | None = None,
        category: str | None = None,
    ) -> AuditLogEntry:
        """Audit a patient-document lifecycle event (THERAPY-ak6m.2).

        Payload shape is fixed to: document_id (resource_id),
        patient_id, plus optional ``mime_type``, ``size_bytes``, and
        ``category`` carried under ``changes``. We deliberately
        exclude filename and any extracted text — both are PHI-
        adjacent and the audit table must stay PHI-free per
        guardrail #5.

        Note: the *action* itself is split into chart vs. restricted
        variants by the caller (see ``_read_action_for`` /
        ``download_action_for`` in the route layer). The ``category``
        field on the payload disambiguates therapist_private vs.
        psychotherapy_notes within the restricted action.
        """
        ip_address, user_agent = extract_request_context(request)
        changes: dict[str, Any] = {}
        if mime_type is not None:
            changes["mime_type"] = mime_type
        if size_bytes is not None:
            changes["size_bytes"] = size_bytes
        if category is not None:
            changes["category"] = category
        entry = AuditLogEntry(
            user_id=user.id,
            action=_action_value(action),
            resource_type=ResourceType.PATIENT_DOCUMENT.value,
            resource_id=document_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes or None,
        )
        self._persist(entry)
        return entry

    def log_patient_document_ocr(
        self,
        user: User,
        request: Request,
        document_id: str,
        patient_id: str,
        processor: str,
        outcome: str,
        metadata: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Audit a Document AI OCR invocation.

        ``outcome`` is ``"success"`` or ``"unavailable"`` so dashboards
        can split the success rate without parsing ``metadata``.
        """
        ip_address, user_agent = extract_request_context(request)
        changes: dict[str, Any] = {"processor": processor, "outcome": outcome}
        if metadata is not None:
            changes.update(metadata)
        entry = AuditLogEntry(
            user_id=user.id,
            action=AuditAction.PATIENT_DOCUMENT_OCR_INVOKED.value,
            resource_type=ResourceType.PATIENT_DOCUMENT.value,
            resource_id=document_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_patient_message_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        resource_id: str,
        patient_id: str,
        resource_type: ResourceType = ResourceType.PATIENT_MESSAGE_THREAD,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record a CLINICIAN acting on secure messaging.

        The patient's own side of the same table goes through
        :meth:`log_patient_principal_action`, which scopes the row to them
        as the actor. This one is the clinician, and the patient the
        correspondence belongs to is the subject.

        ``resource_type`` is a parameter because the two things a clinician
        can open are disclosures of different size. A thread is the content
        read, so it is recorded against the thread. The per-patient index is
        not — it says that correspondence exists and when it last moved — so
        it is recorded against the patient, one row per patient rather than
        one per thread. Same axis the chat surface splits on.

        Takes ids rather than a ``Patient`` because nothing on this surface
        loads one — a thread carries the patient's id and the routes have no
        reason to fetch the record behind it just to write a log line.

        ``changes`` is counts and handles. A subject or a body in here would
        put the words in the compliance record as well as the store.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=ACTOR_TYPE_CLINICIAN,
            action=_action_value(action),
            resource_type=resource_type.value,
            resource_id=resource_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_refill_request_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        resource_id: str,
        patient_id: str,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record a CLINICIAN acting on a refill request.

        The patient asking goes through :meth:`log_patient_principal_action`.
        Takes ids for the same reason :meth:`log_patient_message_action` does:
        nothing on this surface loads a ``Patient`` just to write a log line.
        ``changes`` is ids and the decision, never a medication or a note.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=ACTOR_TYPE_CLINICIAN,
            action=_action_value(action),
            resource_type=ResourceType.REFILL_REQUEST.value,
            resource_id=resource_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_inbox_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        resource_id: str,
        patient_id: str | None,
        resource_type: ResourceType = ResourceType.INBOX_ITEM,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record a CLINICIAN reading or acting on their Inbox.

        An item is named as ``kind:source_id``; the list is recorded against
        each patient on it. ``changes`` is counts, kinds and dispositions —
        never a title or a message, which is the item's own content.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=ACTOR_TYPE_CLINICIAN,
            action=_action_value(action),
            resource_type=resource_type.value,
            resource_id=resource_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_waitlist_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request | None,
        entry_id: str,
        patient_id: str,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record a CLINICIAN reading or changing a waitlist entry.

        Recorded against the entry's client. ``changes`` names the operation
        and the fields or place that moved — never the days, times or
        anything else the entry says.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=ACTOR_TYPE_CLINICIAN,
            action=_action_value(action),
            resource_type=ResourceType.WAITLIST_ENTRY.value,
            resource_id=entry_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_appointment_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request | None,
        appointment_id: str,
        patient_id: str | None = None,
        changes: dict[str, Any] | None = None,
        actor_type: str = ACTOR_TYPE_CLINICIAN,
        actor_component: str | None = None,
    ) -> AuditLogEntry:
        """``request`` is None when the system acted off-request (calendar sync)."""
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            actor_type=actor_type,
            actor_component=actor_component,
            action=_action_value(action),
            resource_type=ResourceType.APPOINTMENT.value,
            resource_id=appointment_id,
            patient_id=patient_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def list_for_user(
        self,
        user_id: str,
        since: datetime | None = None,
        limit: int = 100,
        before: AuditCursor | None = None,
    ) -> list[AuditLogEntry]:
        return self._repo.list_for_user(user_id=user_id, since=since, limit=limit, before=before)

    def list_for_patient(
        self,
        patient_id: str,
        limit: int = 100,
        before: AuditCursor | None = None,
    ) -> list[AuditLogEntry]:
        return self._repo.list_for_patient(patient_id=patient_id, limit=limit, before=before)

    def log_onboarding_milestone(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record an onboarding milestone (BAA, MFA, security guide, etc.).

        These are compliance events that must be persisted regardless of
        whether the user has accessed any PHI yet. ``changes`` carries
        non-PHI metadata only — version strings, boolean flags.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            action=_action_value(action),
            resource_type=ResourceType.SELF.value,
            resource_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_account_security_event(
        self,
        action: AuditAction | str,
        user_id: str,
        request: Request | None,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Record an account-security event keyed by ``user_id`` alone.

        For auth surfaces that mint a session without loading a full ``User``
        — notably the usernameless passkey login, where the caller is only
        known after the assertion verifies. Resource is SELF; the payload
        carries no PHI. ``request`` is ``None`` when the request did not come
        from the user's own device, so no address or agent is recorded.
        ``changes`` holds facts about the account or device (an enrollment
        outcome, a platform), never anything about a client.
        """
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user_id,
            action=_action_value(action),
            resource_type=ResourceType.SELF.value,
            resource_id=user_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_self_audit_view(
        self,
        user: User,
        request: Request,
        returned_count: int,
    ) -> AuditLogEntry:
        """Meta-audit: record that the user read their own audit log."""
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            action=AuditAction.SELF_AUDIT_VIEWED.value,
            resource_type=ResourceType.SELF.value,
            resource_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes={"returned_count": returned_count},
        )
        self._persist(entry)
        return entry

    def log_system_action(
        self,
        action: AuditAction | str,
        *,
        scope_user_id: str,
        resource_type: ResourceType,
        resource_id: str,
        actor_component: str,
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        """Log something a job did on its own: no request, nobody signed in.

        ``scope_user_id`` is the principal the row is scoped to, and must be
        the id the write's session is armed with. A job acting on a practice's
        behalf scopes the row to whoever the practice would ask about it.
        """
        entry = AuditLogEntry(
            user_id=scope_user_id,
            actor_type=ACTOR_TYPE_SYSTEM,
            actor_component=actor_component,
            action=_action_value(action),
            resource_type=resource_type.value,
            resource_id=resource_id,
            changes=changes,
        )
        self._persist(entry)
        return entry

    def log_coverage_action(
        self,
        action: AuditAction | str,
        *,
        actor_id: str,
        request: Request | None,
        away_period_id: str,
        patient_ids: Iterable[str] = (),
        changes: dict[str, Any] | None = None,
        only_with_patients: bool = False,
    ) -> None:
        """Record a step in the coverage of an away period (``app.away.coverage``).

        With *patient_ids*, one row per client, about that client — a grant
        made or cut short is a change to who may read their chart. Without,
        one row on the period itself, unless *only_with_patients*, when
        nothing happened to anybody's access and nothing is written. Every
        row names the period. ``actor_id`` is whoever acted, which is also
        who the session is armed as.
        """
        ids = list(patient_ids)
        if only_with_patients and not ids:
            return
        ip_address, user_agent = extract_request_context(request)
        payload = {**(changes or {}), "away_period_id": away_period_id}
        targets: list[tuple[ResourceType, str, str | None]] = (
            [(ResourceType.PATIENT, pid, pid) for pid in ids]
            if ids
            else [(ResourceType.AWAY_PERIOD, away_period_id, None)]
        )
        with self.batched():
            for resource_type, resource_id, patient_id in targets:
                self._persist(
                    AuditLogEntry(
                        user_id=actor_id,
                        action=_action_value(action),
                        resource_type=resource_type.value,
                        resource_id=resource_id,
                        patient_id=patient_id,
                        ip_address=ip_address,
                        user_agent=user_agent,
                        changes=dict(payload),
                    )
                )

    def log_admin_action(
        self,
        action: AuditAction | str,
        user: User,
        request: Request,
        resource_id: str = "",
        changes: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        ip_address, user_agent = extract_request_context(request)
        entry = AuditLogEntry(
            user_id=user.id,
            action=_action_value(action),
            resource_type=ResourceType.SESSION.value,
            resource_id=resource_id,
            ip_address=ip_address,
            user_agent=user_agent,
            changes=changes,
        )
        self._persist(entry)
        return entry


def _assert_changes_phi_free(changes: dict[str, Any]) -> None:
    """Callers must not pass PHI values into the `changes` dict. Enforced here.

    Allowed: ``{"changed_fields": [...]}``, ``{"patient_count": 5}``,
    ``{"quality_rating": {"old": 3, "new": 4}}``, ``{"status": "active"}``.
    Rejected: ``{"first_name": {"old": "John", "new": "Jane"}}`` — the key
    ``first_name`` is a PHI field name; use ``changed_fields`` instead.
    """
    for key in changes:
        if key in PHI_FIELD_NAMES:
            msg = (
                f"Audit 'changes' contains PHI field name {key!r}; pass "
                f"{{'changed_fields': [...]}} instead (names only, no values)."
            )
            raise ValueError(msg)


def get_audit_service() -> AuditService:
    """FastAPI dependency — returns a request-scoped AuditService.

    Uses PostgresAuditRepository when a DB session is available (production).
    Falls back to an in-memory repo for dev/test modes that run without
    Postgres (e.g. the pytest unit suite). In-memory mode intentionally
    loses entries on restart — it is never what production should run.
    """
    try:
        from ..db import get_db_session
        from ..repositories.postgres.audit import PostgresAuditRepository

        return AuditService(PostgresAuditRepository(get_db_session()))
    except RuntimeError:
        return AuditService(InMemoryAuditRepository())
