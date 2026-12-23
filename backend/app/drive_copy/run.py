# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The weekly copy of one practice into its connected Google Drive.

The archive is the one Settings > Export downloads, built as the administrator
who connected the Drive. Rule for anyone editing this: no database session is
open across a call to Google. Every read and write opens its own short
``tenant_db_session`` and closes it before the next network call.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from sqlalchemy import select

from ..auth.service import TenantContext
from ..db.drive_copy_models import PracticeDriveCopyRow
from ..db.platform_models import PracticeRow
from ..db.tenant_session import tenant_db_session
from ..models.export import ExportOptions
from ..portal.clinicians import practice_clinicians
from ..problems.dependencies import get_problem_repository
from ..repositories import get_user_repository
from ..routes.admin import _every_patient, chart_archive_builder, record_practice_export
from ..routes.claim_access import _practice_timezone
from ..routes.patient_documents import (
    get_patient_document_repository,
    get_patient_documents_service,
)
from ..routes.patient_intake_assignments import (
    get_clinician_intake_assignment_service,
    get_clinician_patient_document_repository,
)
from ..routes.patient_intake_export import (
    get_clinician_intake_artifact_repository,
    get_clinician_intake_document_repository,
    get_intake_export_service,
    get_intake_form_files,
)
from ..routes.patient_intake_review import (
    get_clinician_signature_repository,
    get_intake_review_service,
    get_practice_name,
)
from ..routes.patients import (
    get_billing_record_source,
    get_clinical_record_source,
    get_export_service,
    get_notes_repository,
    get_patient_repository,
    get_therapy_session_repository,
)
from ..routes.users import _is_practice_admin
from ..services import get_audit_service
from ..services.email_sender import OutboundEmail
from ..services.practice_export_service import PracticeExportState, stream_practice_archive
from ..services.tenant_export_service import audit_log_csv
from ..settings import get_settings
from ..utcnow import utc_now
from .google_drive import FOLDER_NOT_FOUND, DriveError
from .store import CONNECTOR_NOT_ADMIN, RECONNECT_ERROR_CODES, TOKEN_UNREADABLE
from .token_crypto import read_refresh_token
from .upload import ResumableUpload

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, tzinfo

    from sqlalchemy.orm import Session

    from ..models import Patient, User
    from ..services import ExportService
    from ..services.email_sender import EmailSender
    from .google_drive import GoogleDriveClient

logger = logging.getLogger(__name__)

KEEP_COPIES = 4
TELL_AT_FAILURES = 2
"""Administrators hear at once of a needed reconnect, and of other failures at the second."""
RUN_LOCK = timedelta(hours=1)
"""A run started this recently and not yet succeeded holds the practice's copy."""

EMAIL_SUBJECT = "Your practice copy to Google Drive didn't finish"
EMAIL_TEXT = (
    "This week's copy of your practice to Google Drive didn't finish. "
    "Open Settings > Export to check it."
)


class RunOutcome(NamedTuple):
    status: Literal["copied", "skipped", "failed"]
    code: str | None = None


class _Claimed(NamedTuple):
    row_id: str
    connector_id: str
    refresh_token: str
    """Empty when the stored token will not open under the Drive key."""
    folder_id: str
    kept_file_ids: list[str]
    prior_code: str | None
    prior_failures: int


def run_drive_copy(
    schema: str,
    practice_id: str,
    *,
    client: GoogleDriveClient,
    email_sender: EmailSender,
    sleep: Callable[[float], None] = time.sleep,
) -> RunOutcome:
    """Copy the practice into its Drive, keeping the newest four; record and tell on failure."""
    now = utc_now()
    claimed = _claim(schema, now)
    if claimed is None:
        return RunOutcome("skipped")
    try:
        if not claimed.refresh_token:
            raise DriveError(TOKEN_UNREADABLE)
        found = _connector(schema, claimed.connector_id)
        if found is None:
            raise DriveError(CONNECTOR_NOT_ADMIN)
        admin, tz = found
        ctx = TenantContext(user_id=admin.id, practice_id=practice_id, practice_schema=schema)
        _copy(ctx, admin, claimed, client, sleep, now, tz)
    except DriveError as exc:
        _record_failure(schema, claimed, exc.code, email_sender)
        return RunOutcome("failed", exc.code)
    except Exception as exc:
        logger.warning("drive_copy_build_failed error=%s", type(exc).__name__)
        _record_failure(schema, claimed, "COPY_FAILED", email_sender)
        return RunOutcome("failed", "COPY_FAILED")
    return RunOutcome("copied")


#: The row is not row-scoped, so reading it needs a schema but no clinician.
_NO_PRINCIPAL = ""


def _claim(schema: str, now: datetime) -> _Claimed | None:
    """Take the practice's row for this run, or None when there is none or a run holds it."""
    with tenant_db_session(schema, _NO_PRINCIPAL) as session:
        row = session.scalars(select(PracticeDriveCopyRow).limit(1).with_for_update()).first()
        if row is None or not row.enabled:
            return None
        running = (
            row.last_run_at is not None
            and row.last_run_at > now - RUN_LOCK
            and (row.last_success_at is None or row.last_success_at < row.last_run_at)
        )
        if running:
            logger.info("drive_copy_skipped reason=run_in_progress")
            return None
        row.last_run_at = now
        return _Claimed(
            row_id=row.id,
            connector_id=row.connected_by_user_id,
            refresh_token=read_refresh_token(row.refresh_token) or "",
            folder_id=row.folder_id,
            kept_file_ids=list(row.kept_file_ids),
            prior_code=row.last_error_code,
            prior_failures=row.consecutive_failures,
        )


def _practice(session: Session, schema: str) -> PracticeRow | None:
    return session.scalars(select(PracticeRow).where(PracticeRow.schema_name == schema)).first()


def _administers(practice: PracticeRow | None, user: User | None) -> bool:
    # What require_practice_export_admin checks, minus the hardware key: nobody is at the keyboard.
    return (
        practice is not None
        and user is not None
        and user.status != "disabled"
        and _is_practice_admin(practice, user)
    )


def _connector(schema: str, user_id: str) -> tuple[User, tzinfo] | None:
    """The connecting owner or admin and their calendar timezone, while they still administer."""
    with tenant_db_session(schema, user_id) as session:
        users = get_user_repository()
        user = users.get(user_id)
        if user_id not in practice_clinicians(session, schema):
            return None
        if user is None or not _administers(_practice(session, schema), user):
            return None
        return user, _practice_timezone(users, user_id)


def _export_service(ctx: TenantContext, user: User) -> ExportService:
    """The chart export, wired from the same dependencies the export routes resolve."""
    settings = get_settings()
    assignments = get_clinician_intake_assignment_service(ctx)
    exports = get_intake_export_service(
        assignments,
        get_intake_review_service(ctx),
        get_clinician_signature_repository(ctx),
        get_clinician_intake_document_repository(ctx),
        get_clinician_intake_artifact_repository(ctx),
        get_clinician_patient_document_repository(ctx),
    )
    users = get_user_repository()
    forms = get_intake_form_files(
        assignments,
        exports,
        get_practice_name(ctx),
        _practice_timezone(users, user.id),
        # No request to take an address from, so the configured one or the app's.
        (settings.backend_base_url.strip() or settings.app_url).rstrip("/"),
    )
    return get_export_service(
        get_patient_repository(ctx),
        get_therapy_session_repository(ctx),
        get_notes_repository(ctx),
        get_patient_documents_service(ctx, get_patient_document_repository(ctx), settings),
        forms,
        get_clinical_record_source(ctx),
        get_billing_record_source(ctx),
        get_problem_repository(ctx),
    )


def _patients(ctx: TenantContext) -> list[Patient]:
    with tenant_db_session(_schema(ctx), ctx.user_id):
        return list(_every_patient(get_patient_repository(ctx), ctx.user_id))


def _schema(ctx: TenantContext) -> str:
    assert ctx.practice_schema is not None  # noqa: S101 — run_drive_copy always sets it
    return ctx.practice_schema


def _copy(  # noqa: PLR0913 — one run's inputs, passed once
    ctx: TenantContext,
    admin: User,
    claimed: _Claimed,
    client: GoogleDriveClient,
    sleep: Callable[[float], None],
    now: datetime,
    tz: tzinfo,
) -> None:
    access = client.refresh_access_token(claimed.refresh_token)
    name = f"Pablo practice copy {now.astimezone(tz).date().isoformat()}.zip"
    try:
        session_uri = client.start_upload(access, name=name, folder_id=claimed.folder_id)
    except DriveError as exc:
        if exc.code != FOLDER_NOT_FOUND:
            raise
        folder_id = client.create_folder(access)
        _update_row(_schema(ctx), ctx.user_id, claimed.row_id, folder_id=folder_id)
        session_uri = client.start_upload(access, name=name, folder_id=folder_id)

    options = ExportOptions()
    state = PracticeExportState()

    def build(patient_id: str) -> dict[str, Any]:
        with tenant_db_session(_schema(ctx), admin.id):
            return chart_archive_builder(_export_service(ctx, admin), admin.id, options)(patient_id)

    def audit_log() -> bytes:
        with tenant_db_session(_schema(ctx), admin.id) as session:
            return audit_log_csv(session)

    with ResumableUpload(
        session_uri,
        access,
        refresh=lambda: client.refresh_access_token(claimed.refresh_token),
        transport=client.transport,
        sleep=sleep,
    ) as upload:
        for chunk in stream_practice_archive(
            patients=_patients(ctx),
            build=build,
            audit_log=audit_log,
            options=options,
            exported_at=now,
            state=state,
        ):
            upload.write(chunk)
            # The chart's bytes are in the ZIP now; the audit rows need only what it listed.
            if state.exported:
                state.exported[-1][1].pop("content", None)
        file_id = upload.finish()
        access = upload.access_token
    summary = state.summary
    if summary is None:  # pragma: no cover - the stream sets it once it has run out
        raise DriveError("COPY_FAILED")

    # Every copy is listed before any is deleted, so a failed write strands none in Drive.
    kept = [file_id, *claimed.kept_file_ids]
    with tenant_db_session(_schema(ctx), admin.id) as session:
        _set(
            session,
            claimed.row_id,
            last_success_at=now,
            last_error_code=None,
            consecutive_failures=0,
            kept_file_ids=kept,
        )
        record_practice_export(
            get_audit_service(),
            admin,
            None,
            state,
            summary,
            destination="google_drive",
            file_id=file_id,
        )
    logger.info("drive_copy_copied patients=%d size_bytes=%d", summary.patients, summary.size_bytes)
    _delete_beyond_newest(ctx, claimed.row_id, client, access, kept)


def _delete_beyond_newest(
    ctx: TenantContext, row_id: str, client: GoogleDriveClient, access: str, kept: list[str]
) -> None:
    """Delete the copies past the newest four; one Google would not delete stays listed."""
    if len(kept) <= KEEP_COPIES:
        return
    left = kept[:KEEP_COPIES] + [
        old for old in kept[KEEP_COPIES:] if not _delete(client, access, old)
    ]
    try:
        _update_row(_schema(ctx), ctx.user_id, row_id, kept_file_ids=left)
    except Exception as exc:
        # The copy is saved; the next run deletes again, and Drive's 404 counts as deleted.
        logger.warning("drive_copy_trim_failed error=%s", type(exc).__name__)


def _delete(client: GoogleDriveClient, access: str, file_id: str) -> bool:
    try:
        client.delete_file(access, file_id)
    except DriveError as exc:
        logger.warning("drive_copy_delete_failed code=%s", exc.code)
        return False
    return True


def _set(session: Session, row_id: str, **values: object) -> bool:
    row = session.get(PracticeDriveCopyRow, row_id)
    if row is None:  # disconnected while the run was going
        return False
    for key, value in values.items():
        setattr(row, key, value)
    return True


def _update_row(schema: str, user_id: str, row_id: str, **values: object) -> None:
    with tenant_db_session(schema, user_id) as session:
        _set(session, row_id, **values)


def _record_failure(schema: str, claimed: _Claimed, code: str, sender: EmailSender) -> None:
    """Count the failure; tell the practice's administrators once per run of failures."""
    failures = claimed.prior_failures + 1
    told = claimed.prior_failures >= TELL_AT_FAILURES or claimed.prior_code in RECONNECT_ERROR_CODES
    tell = not told and (code in RECONNECT_ERROR_CODES or failures >= TELL_AT_FAILURES)
    with tenant_db_session(schema, claimed.connector_id) as session:
        found = _set(session, claimed.row_id, last_error_code=code, consecutive_failures=failures)
        recipients = _admin_addresses(session, schema) if found and tell else []
    sent = 0
    for address in recipients:
        try:
            sender.send(
                OutboundEmail(to=address, subject=EMAIL_SUBJECT, text=EMAIL_TEXT, kind="drive_copy")
            )
            sent += 1
        except Exception as exc:
            logger.warning("drive_copy_email_failed error=%s", type(exc).__name__)
    logger.warning("drive_copy_failed code=%s failures=%d emailed=%d", code, failures, sent)


def _admin_addresses(session: Session, schema: str) -> list[str]:
    practice = _practice(session, schema)
    users = get_user_repository()
    found = (users.get(user_id) for user_id in practice_clinicians(session, schema))
    return [user.email for user in found if user is not None and _administers(practice, user)]
