# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Patient-document repository (THERAPY-ak6m.2).

Access shape (per :class:`app.db.models.PatientDocumentRow` and
:class:`app.models.DocumentCategory`):

* Non-restricted rows (``chart``, ``consent``) follow
  ``has_patient_access(patient_id, user_id)`` — anyone with a
  ``patient_clinicians`` grant sees the doc, same as :class:`NoteRow`.
* ``category IN ('therapist_private', 'psychotherapy_notes')`` rows
  collapse to uploader-only (``user_id`` direct match).

Both layers (app + DB RLS) enforce the same predicate so a regression
in one is caught by the other. The Postgres impl delegates the
patient-access half to the SQL function; the in-memory impl mirrors
it via a ``(patient_id, user_id)`` grant set populated through
:meth:`grant_access`.

The patient's own side of the table has its own methods, named for the
principal asking — ``*_for_patient_principal`` — so neither surface can
be called with the other's notion of who is calling. They are scoped by
the patient id off the authenticated principal and narrowed to the
categories :attr:`app.models.DocumentCategory.is_patient_facing` names;
a clinician's working material is on the same chart and is not on that
surface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from ..models import ExtractionStatus

if TYPE_CHECKING:
    from ..models import PatientDocument
    from .row import Row


@dataclass(frozen=True)
class FinalizedExtraction:
    """Text + provenance + diagnostics passed to ``mark_extraction_complete``."""

    text: str | None
    via: str | None
    metadata: Row | None


class PatientDocumentRepository(ABC):
    """Abstract base class for patient-document data access.

    Methods follow the prevailing convention:

    * Reads return ``None`` / empty when the row is absent or the
      caller doesn't have access — never raise. This avoids an
      existence oracle.
    * Writes return the persisted row; ``soft_delete`` returns a
      bool so the service layer can distinguish "already gone" from
      "not accessible".
    """

    @abstractmethod
    def add(self, document: PatientDocument) -> PatientDocument:
        """Insert a placeholder row in pre-finalize state."""

    @abstractmethod
    def mark_pending(
        self,
        document_id: str,
        user_id: str,
        *,
        size_bytes: int,
        finalized_at: datetime,
    ) -> PatientDocument | None:
        """Stamp ``finalized_at`` + size and set ``extraction_status='pending'``.

        This is the cheap, synchronous half of finalize: the blob has been
        verified but text extraction hasn't run yet — that happens off-
        request via :meth:`mark_extraction_complete` /
        :meth:`mark_extraction_failed`. Restricted to the uploader
        regardless of ``category`` — a co-treater cannot finalize someone
        else's upload, because they don't know the placeholder ID until it
        appears in the list (which only happens after finalize). Returns
        the updated row, or ``None`` if not accessible.
        """

    @abstractmethod
    def mark_extraction_complete(
        self,
        document_id: str,
        user_id: str,
        *,
        extraction: FinalizedExtraction,
    ) -> PatientDocument | None:
        """Stamp the extraction result and set ``extraction_status='complete'``.

        Called by the finalize worker once GCS download + PyMuPDF + Document
        AI have run. A ``None`` ``extraction.text`` is a valid, non-failure
        outcome (scanned PDF, OCR unavailable). Returns the updated row, or
        ``None`` if not accessible.
        """

    @abstractmethod
    def mark_extraction_failed(
        self,
        document_id: str,
        user_id: str,
    ) -> PatientDocument | None:
        """Set ``extraction_status='failed'`` after a non-retryable extraction error.

        Used for a deterministic failure (e.g. a corrupt PDF PyMuPDF can't
        open) or a transient failure on the queue's last delivery attempt.
        Returns the updated row, or ``None`` if not accessible.
        """

    @abstractmethod
    def get(self, document_id: str, user_id: str) -> PatientDocument | None:
        """Fetch a document by id with the combined access predicate.

        Returns ``None`` for deleted rows and for rows the caller
        cannot see (no existence oracle).
        """

    @abstractmethod
    def get_many(self, document_ids: list[str], user_id: str) -> list[PatientDocument]:
        """Bulk-fetch documents by id under the combined access predicate.

        Single query for a set of ids — replaces a per-id fetch loop on
        the chat hot path. Same access semantics as :meth:`get` (chart
        rows need a grant, restricted rows need uploader match), so ids
        the caller cannot see or that are deleted are silently omitted —
        no existence oracle. Order is unspecified; callers that need the
        request order must re-sort.
        """

    @abstractmethod
    def list_for_patient(self, patient_id: str, user_id: str) -> list[PatientDocument]:
        """List documents for a patient the caller can see, newest first.

        Filters ``finalized_at IS NOT NULL`` so abandoned init rows
        never show up in the UI. Combined access predicate matches
        :meth:`get`.
        """

    @abstractmethod
    def soft_delete(self, document_id: str, user_id: str, deleted_at: datetime) -> bool:
        """Tombstone a document. Returns True if a row was updated.

        Delete is restricted to the uploader — even a co-treater with
        read access cannot delete another clinician's upload. Mirrors
        the convention that destructive actions stay with the row's
        owner.
        """

    # --- the patient's own side ---------------------------------------

    @abstractmethod
    def mark_finalized_for_patient_principal(
        self,
        document_id: str,
        patient_id: str,
        *,
        size_bytes: int,
        finalized_at: datetime,
        scan_status: str | None = None,
    ) -> PatientDocument | None:
        """Stamp size, ``finalized_at`` and ``scan_status`` on the patient's own upload.

        Scoped to ``uploaded_by_patient_id`` rather than to ``patient_id``,
        so finishing an upload reaches only a row this patient started —
        not a clinician's row on the same chart.

        Unlike the clinician path this leaves ``extraction_status`` at
        ``complete``: see
        :meth:`app.services.PatientDocumentsService.finalize_patient_upload`
        for why no extraction job is queued. Returns the updated row, or
        ``None`` if there is no such row to update.
        """

    @abstractmethod
    def get_for_patient_principal(
        self, document_id: str, patient_id: str
    ) -> PatientDocument | None:
        """One document off the calling patient's own chart.

        ``None`` for a deleted row, a row belonging to another patient, and
        a row in a category this surface does not carry — all three
        indistinguishable, so nothing here says whether a document exists.
        """

    @abstractmethod
    def list_for_patient_principal(self, patient_id: str) -> list[PatientDocument]:
        """The calling patient's own documents, newest first.

        Finalized rows only, so an abandoned upload never appears, and the
        patient-facing categories only, for the reason
        :meth:`get_for_patient_principal` gives.
        """

    @abstractmethod
    def soft_delete_for_patient_principal(
        self, document_id: str, patient_id: str, deleted_at: datetime
    ) -> bool:
        """Tombstone one of the calling patient's OWN uploads.

        Narrower than it looks, and deliberately the only delete on this
        surface. Scoped to ``uploaded_by_patient_id``, so it can reach a
        file the patient sent and never one a clinician filed on the same
        chart. The general patient document surface offers no route to it
        at all — a file sent to a practice is the practice's record of what
        arrived. What calls this is the artifact route, where the file has
        not been sent yet: it is attached to a form still being filled in,
        and taking a photograph again means the first one goes.

        Returns whether a row was tombstoned.
        """

    @abstractmethod
    def record_scan_verdict(
        self, document_id: str, patient_id: str, verdict: str, *, gcs_path: str | None
    ) -> bool:
        """Replace ``pending`` with the scanner's verdict on the patient's own upload.

        ``gcs_path``, when given, points the row at the copy that was scanned.
        Returns whether a pending row was updated, so a second delivery of
        the same scan writes nothing.
        """


class InMemoryPatientDocumentRepository(PatientDocumentRepository):
    """In-memory repository for unit tests.

    Tracks ``(patient_id, user_id)`` access grants in a side set
    populated via :meth:`grant_access`. Combined access logic mirrors
    Postgres: a caller sees a non-private doc iff they have a grant,
    and sees a private doc iff they are the uploader.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, PatientDocument] = {}
        self._access: set[tuple[str, str]] = set()

    # --- access helpers (mirror has_patient_access) -------------------

    def grant_access(self, patient_id: str, user_id: str) -> None:
        self._access.add((patient_id, user_id))

    def _can_read(self, doc: PatientDocument, user_id: str) -> bool:
        if doc.deleted_at is not None:
            return False
        if doc.category.is_restricted:
            return doc.user_id == user_id
        return (doc.patient_id, user_id) in self._access

    # --- writes -------------------------------------------------------

    def add(self, document: PatientDocument) -> PatientDocument:
        self._by_id[document.id] = document
        return document

    def mark_pending(
        self,
        document_id: str,
        user_id: str,
        *,
        size_bytes: int,
        finalized_at: datetime,
    ) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or doc.user_id != user_id or doc.deleted_at is not None:
            return None
        doc.size_bytes = size_bytes
        doc.finalized_at = finalized_at
        doc.extraction_status = ExtractionStatus.PENDING
        return doc

    def mark_extraction_complete(
        self,
        document_id: str,
        user_id: str,
        *,
        extraction: FinalizedExtraction,
    ) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or doc.user_id != user_id or doc.deleted_at is not None:
            return None
        doc.extracted_text = extraction.text
        doc.extracted_via = extraction.via
        doc.extraction_metadata = extraction.metadata
        doc.extraction_status = ExtractionStatus.COMPLETE
        return doc

    def mark_extraction_failed(
        self,
        document_id: str,
        user_id: str,
    ) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or doc.user_id != user_id or doc.deleted_at is not None:
            return None
        doc.extraction_status = ExtractionStatus.FAILED
        return doc

    def soft_delete(self, document_id: str, user_id: str, deleted_at: datetime) -> bool:
        doc = self._by_id.get(document_id)
        if doc is None or doc.user_id != user_id or doc.deleted_at is not None:
            return False
        doc.deleted_at = deleted_at
        return True

    # --- reads --------------------------------------------------------

    def get(self, document_id: str, user_id: str) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or not self._can_read(doc, user_id):
            return None
        return doc

    def get_many(self, document_ids: list[str], user_id: str) -> list[PatientDocument]:
        wanted = set(document_ids)
        return [d for d in self._by_id.values() if d.id in wanted and self._can_read(d, user_id)]

    def list_for_patient(self, patient_id: str, user_id: str) -> list[PatientDocument]:
        rows = [
            d
            for d in self._by_id.values()
            if d.patient_id == patient_id
            and d.finalized_at is not None
            and self._can_read(d, user_id)
        ]
        rows.sort(key=lambda d: d.created_at, reverse=True)
        return rows

    # --- the patient's own side ---------------------------------------

    def mark_finalized_for_patient_principal(
        self,
        document_id: str,
        patient_id: str,
        *,
        size_bytes: int,
        finalized_at: datetime,
        scan_status: str | None = None,
    ) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or doc.uploaded_by_patient_id != patient_id or doc.deleted_at is not None:
            return None
        doc.size_bytes = size_bytes
        doc.finalized_at = finalized_at
        doc.scan_status = scan_status
        return doc

    def get_for_patient_principal(
        self, document_id: str, patient_id: str
    ) -> PatientDocument | None:
        doc = self._by_id.get(document_id)
        if doc is None or not self._patient_can_read(doc, patient_id):
            return None
        return doc

    def list_for_patient_principal(self, patient_id: str) -> list[PatientDocument]:
        rows = [
            d
            for d in self._by_id.values()
            if d.finalized_at is not None and self._patient_can_read(d, patient_id)
        ]
        rows.sort(key=lambda d: d.created_at, reverse=True)
        return rows

    def soft_delete_for_patient_principal(
        self, document_id: str, patient_id: str, deleted_at: datetime
    ) -> bool:
        doc = self._by_id.get(document_id)
        if doc is None or doc.uploaded_by_patient_id != patient_id or doc.deleted_at is not None:
            return False
        doc.deleted_at = deleted_at
        return True

    def record_scan_verdict(
        self, document_id: str, patient_id: str, verdict: str, *, gcs_path: str | None
    ) -> bool:
        doc = self._by_id.get(document_id)
        if doc is None or doc.uploaded_by_patient_id != patient_id or doc.scan_status != "pending":
            return False
        doc.scan_status = verdict
        if gcs_path is not None:
            doc.gcs_path = gcs_path
        return True

    def _patient_can_read(self, doc: PatientDocument, patient_id: str) -> bool:
        """Mirror of the ``rls_patient_self_read`` predicate: own chart, own surface."""
        return (
            doc.deleted_at is None
            and doc.patient_id == patient_id
            and doc.category.is_patient_facing
        )
