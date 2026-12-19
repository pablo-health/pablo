# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Refusing to start a recording the client's answer does not allow.

When the practice asks its clients about AI-assisted notes (the practice
setting in ``app.routes.practice_ai_notes_consent``) and a client's current
answer is "declined", a recorded session for that client does not start: the
start paths refuse with ``CLIENT_DECLINED_AI_NOTES`` and the day the client
declined, so the caller can say so. With the setting off, nothing is checked.

A client nobody has asked yet depends on where the client is. In person, the
session may start; the web app and the companion offer asking once recording
starts, and an earlier version of either may start without saying so. Over
telehealth, the client may be somewhere every party to a recording has to
agree to it, and the session does not know where that is, so a start with
nothing on file is refused with ``CLIENT_AI_CONSENT_NEEDED`` unless the caller
says the clinician is asking once recording starts, which puts the client's
answer on the recording itself.

The gate sits on the paths that START a recorded session; a decline on file
before the start has to stop the session before it begins. The audio upload
checks one thing only: a decline recorded during the session itself, as when
the client is asked once recording starts. That upload is deleted and never
transcribed (:mod:`app.services.declined_recording`).

A practice can require the client's signed consent form before recording.
Unless it also takes verbal consent (``accept_verbal_ai_notes_consent``), a
start is refused with ``CLIENT_SIGNED_AI_CONSENT_NEEDED`` until a signed form's
"consented" is on the record with no decline after it; a clinician's chart
entry of a spoken answer is not a signed form, and a later spoken yes does not
undo a signed one.

This is not the deployment's recording entitlement (``_gate_recording`` in
``app.routes.sessions``). That one asks whether the practice may record at all;
this one asks whether this client agreed. They stay separate checks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

from fastapi import Depends

from ..api_errors import ForbiddenError
from ..auth.service import TenantContext, get_tenant_context
from ..models.audit import AuditAction
from .client_ai_consent import ai_consent_record

if TYPE_CHECKING:
    from fastapi import Request

    from ..models import Patient, User
    from ..models.client_ai_consent import AiConsentRecord
    from ..repositories.client_ai_consent import ClientAiConsentRepository
    from .audit_service import AuditService

CLIENT_DECLINED_AI_NOTES = "CLIENT_DECLINED_AI_NOTES"
CLIENT_AI_CONSENT_NEEDED = "CLIENT_AI_CONSENT_NEEDED"
CLIENT_SIGNED_AI_CONSENT_NEEDED = "CLIENT_SIGNED_AI_CONSENT_NEEDED"


class RecordingConsentGate:
    """Refuses a recorded session the client's answer does not allow, when the practice asks."""

    def __init__(
        self,
        *,
        asks_clients: bool,
        accepts_verbal: bool,
        consents: ClientAiConsentRepository | None = None,
    ) -> None:
        self.asks_clients = asks_clients
        self.accepts_verbal = accepts_verbal
        self._consents = consents

    def refuse_unless_recordable(
        self,
        patient: Patient,
        user: User,
        request: Request,
        audit: AuditService,
        *,
        telehealth: bool = False,
        asking_on_recording: bool = False,
    ) -> None:
        """Raise when the client's answer does not allow recording this session.

        ``CLIENT_DECLINED_AI_NOTES`` when the client's current answer is no.
        Without verbal consent, ``CLIENT_SIGNED_AI_CONSENT_NEEDED`` unless a
        signed form's yes stands (no decline after it). With it,
        ``CLIENT_AI_CONSENT_NEEDED`` for a *telehealth* session with no answer
        on file, unless the clinician is *asking_on_recording*.

        Takes the :class:`Patient` the caller has already looked up, never a
        bare id: under the row policy a clinician without a grant reads an
        empty consent record, which would look like "not asked yet". Looking
        the client up first turns that into the caller's own 404.

        A refusal tells the clinician what is on the client's record, so it
        is audited as a read of the consent record.
        """
        if not self.asks_clients:
            return
        record = ai_consent_record(patient.id, repo=self._consents)
        current = record.current
        if not self.accepts_verbal and not _signed_yes_stands(record):
            if current is not None and current.decision == "declined":
                self._refuse_declined(
                    current.effective_on.isoformat(), patient, user, request, audit
                )
            self._audit_refusal(patient, user, request, audit)
            # Only an accepted form reaches the record, so a handed-in form
            # may be waiting for review: say what is on file, not "unsigned".
            raise ForbiddenError(
                "No signed AI notes consent form is on file for this client yet.",
                code=CLIENT_SIGNED_AI_CONSENT_NEEDED,
            )
        if current is None:
            if not telehealth or asking_on_recording:
                return
            self._audit_refusal(patient, user, request, audit)
            raise ForbiddenError(
                "Ask this client about AI-assisted notes when recording starts.",
                code=CLIENT_AI_CONSENT_NEEDED,
            )
        if current.decision != "declined":
            return
        self._refuse_declined(current.effective_on.isoformat(), patient, user, request, audit)

    def _refuse_declined(
        self, declined_on: str, patient: Patient, user: User, request: Request, audit: AuditService
    ) -> NoReturn:
        self._audit_refusal(patient, user, request, audit)
        raise ForbiddenError(
            "This client declined AI-assisted notes.",
            {"declined_on": declined_on},
            code=CLIENT_DECLINED_AI_NOTES,
        )

    @staticmethod
    def _audit_refusal(patient: Patient, user: User, request: Request, audit: AuditService) -> None:
        audit.log_patient_action(
            AuditAction.PATIENT_AI_CONSENT_VIEWED,
            user,
            request,
            patient,
            changes={"recording_refused": True},
            coalesce=False,
        )


def _signed_yes_stands(record: AiConsentRecord) -> bool:
    """Whether a signed form's yes is on the record with no decline after it."""
    stands = False
    for entry in record.history:
        if entry.decision == "declined":
            stands = False
        elif entry.source == "intake_form":
            stands = True
    return stands


def get_recording_consent_gate(
    ctx: TenantContext = Depends(get_tenant_context),
) -> RecordingConsentGate:
    """The gate for the caller's practice, reading the same settings its clinicians see."""
    if ctx.practice_id is None:
        return RecordingConsentGate(asks_clients=False, accepts_verbal=False)
    from ..db import get_db_session
    from ..db.platform_models import PracticeRow

    practice = get_db_session().get(PracticeRow, ctx.practice_id)
    if practice is None:
        return RecordingConsentGate(asks_clients=False, accepts_verbal=False)
    return RecordingConsentGate(
        asks_clients=practice.ask_clients_about_ai_notes,
        accepts_verbal=practice.accept_verbal_ai_notes_consent,
    )
