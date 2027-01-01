# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Patient document upload service (THERAPY-ak6m.2).

Two-phase signed-URL upload + PyMuPDF text extraction. The service
layer owns:

* Mime/size validation at init time so an obviously-bad request fails
  before a storage object is reserved.
* Defense-in-depth re-validation at finalize time (the signed URL
  already enforces size+content-type at GCS, but we cross-check the
  blob metadata in case the constraint was tampered or GCS behavior
  shifts).
* PyMuPDF text extraction — off-request. ``finalize_upload`` only
  does the cheap blob validation and enqueues a Cloud Tasks job;
  :meth:`PatientDocumentsService.run_finalize_extraction` is the
  worker body that downloads the blob and runs PyMuPDF (native-text
  PDFs return their text body; scanned PDFs — PyMuPDF returns <100
  chars — fall back to Document AI OCR, or store
  ``extracted_text=NULL`` if OCR isn't configured).

Audit emission lives at the route layer (it needs the FastAPI Request
for IP/UA) — service raises domain errors that the route translates
into 4xx and decides whether to audit the failure.

Both uploaders come through this one service. What is shared is
everything about the file: the accepted types, the size cap, the object
name, the re-check of the stored blob. What differs is who may finish an
upload and which rows they can see afterwards, so the patient's methods
are named for that principal and take a patient id rather than a user id.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NoReturn

from google.api_core.exceptions import AlreadyExists

from ..jobs.task_queue import enqueue
from ..models import DocumentCategory, ExtractionStatus, PatientDocument
from ..repositories.patient_document import FinalizedExtraction
from ..utcnow import utc_now
from .document_ocr_policy import get_document_ocr_policy
from .malware_scan import SCAN_PENDING, require_servable

if TYPE_CHECKING:
    from ..repositories import PatientDocumentRepository
    from ..settings import Settings
    from .document_ai_ocr import DocumentAiOcrClient
    from .file_storage import FileStorageProvider, UploadTarget

logger = logging.getLogger(__name__)

# Whitelist of mime types accepted for patient documents. PDF is the
# primary surface (the PMHNP pilot use case); PNG/JPEG cover scanned
# pages and photos clinicians upload from a phone. Anything else
# (.docx, .exe, .zip, ...) is rejected at init time — we do NOT want
# the chat bundler downstream having to defend against arbitrary
# binaries.
ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/png",
        "image/jpeg",
    }
)

# What each accepted type begins with, and the whole of the byte-level
# check. A file's extension is a name and its content type is a header the
# uploader chose; these are the file. The three are the same three
# ALLOWED_MIME_TYPES names, and a type added there without a signature here
# is refused rather than waved through — see _sniffed_mime_type.
#
# JPEG is matched on three bytes rather than the full four-byte JFIF/Exif
# marker, because the fourth varies by encoder and the first three do not.
_MAGIC_BYTES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)

# Enough for the longest signature above, with room for one that is longer.
_SNIFF_BYTES = 16

# PyMuPDF threshold below which we treat the result as a scanned PDF.
# 100 chars is well below any meaningful body of text and well above
# the 1-2 char artifacts PyMuPDF sometimes returns for image-only
# pages.
_SCANNED_PDF_TEXT_THRESHOLD = 100

# Documents shorter than this don't get a stored summary — the full body
# already fits comfortably in the chat bundle, so a summary would be
# redundant. The chat bundler only falls back to the summary when a doc
# body exceeds its render cap, which a sub-2k-char doc never will.
_SUMMARY_MIN_TEXT_CHARS = 2_000

# Length of the deterministic head-excerpt summary. We deliberately use a
# cheap, dependency-free first-N-chars excerpt rather than an inline LLM
# call: the finalize path is synchronous and idempotent (an early return
# on re-finalize means a failed inline LLM summary would leave the doc
# finalized-without-summary and no retry path), and an LLM call would add
# per-document cost + 1-5s of blocking latency to every upload. The
# excerpt is stored under ``extraction_metadata['summary']`` so the chat
# bundler's render-cap fallback has a faithful head of the document to
# show; a higher-fidelity summarizer can replace this producer later
# without changing the consumer contract.
_SUMMARY_EXCERPT_CHARS = 400


class PatientDocumentError(Exception):
    """Base class for patient-document service errors."""


class UnsupportedMimeTypeError(PatientDocumentError):
    def __init__(self, mime_type: str) -> None:
        super().__init__(f"Unsupported mime type: {mime_type!r}")
        self.mime_type = mime_type


class FileTooLargeError(PatientDocumentError):
    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        super().__init__(f"File too large: {size_bytes} bytes (max {max_bytes} bytes)")
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes


class DocumentsBucketNotConfiguredError(PatientDocumentError):
    """Raised when patient_documents_gcs_bucket is unset.

    Surface returns 503 so self-hosters who haven't provisioned a
    bucket get a clear configuration message instead of an opaque
    500 from the GCS SDK.
    """


class UploadNotCompleteError(PatientDocumentError):
    """Finalize was called but the storage object isn't there yet."""


class DocumentExtractionFailedError(PatientDocumentError):
    """The finalize worker durably marked the document ``failed``.

    Raised for a deterministic error (e.g. PyMuPDF can't open a corrupt
    PDF — retrying would fail identically) or a transient error on the
    queue's last delivery attempt. The row is already committed as
    ``extraction_status='failed'`` by the time this is raised; the caller
    should answer non-retryably (200), mirroring
    ``SOAPGenerationFailedError``.
    """


class TransientDocumentExtractionError(PatientDocumentError):
    """A transient extraction error on a non-final delivery attempt.

    The document is left ``pending``; the caller should answer 5xx so
    Cloud Tasks retries with backoff.
    """


@dataclass(frozen=True)
class InitUploadResult:
    document: PatientDocument
    # Self-describing upload recipe (url/method/headers/fields); the
    # signed content-type and size constraints live inside it.
    upload: UploadTarget
    # Surfaced for client-side pre-flight UX (reject an oversized file
    # before uploading); enforcement happens at the storage layer.
    max_bytes: int


class PatientDocumentsService:
    """Orchestrates signed-URL upload, finalize/extraction, and read paths."""

    def __init__(
        self,
        *,
        repo: PatientDocumentRepository,
        settings: Settings,
        storage: FileStorageProvider | None = None,
        tenant_id: str | None = None,
        ocr_client: DocumentAiOcrClient | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._storage_provider = storage
        self._tenant_id = tenant_id
        # None = OCR fallback disabled. When set, the client's own
        # is_configured check short-circuits if no processor id.
        self._ocr = ocr_client

    # --- storage plumbing --------------------------------------------

    def _storage(self) -> FileStorageProvider:
        """Lazy provider construction. Tests inject a fake provider."""
        if self._storage_provider is None:
            from .file_storage import file_storage_from_settings

            self._storage_provider = file_storage_from_settings(self._settings)
        return self._storage_provider

    def store_uploaded_bytes(
        self, document: PatientDocument, data: bytes, content_type: str
    ) -> None:
        """Write a document's bytes to its reserved object, server side.

        The browser path PUTs to the signed URL ``init_upload`` minted; a
        server that already holds the bytes (an import landing a client's
        file) writes them to the same object instead, then runs the same
        ``finalize_upload`` checks. Same bucket, same object name, same
        verification — only the writer differs.
        """
        bucket = self._settings.patient_documents_gcs_bucket
        if not bucket:
            # init_upload already refuses without a bucket; this keeps the
            # server-side writer from reaching storage on a misconfigured stack.
            raise RuntimeError("Patient document storage is not configured")
        self._storage().upload_bytes(
            bucket=bucket,
            object_name=document.gcs_path,
            data=data,
            content_type=content_type,
        )

    @property
    def configured(self) -> bool:
        """Whether this deployment stores documents at all."""
        return bool(self._settings.patient_documents_gcs_bucket)

    def store_imported_file(
        self,
        *,
        patient_id: str,
        user_id: str,
        filename: str,
        mime_type: str,
        data: bytes,
        extracted_text: str,
    ) -> PatientDocument:
        """Write the file an imported note was read from; return its unsaved row.

        The import has already read the file and checked it against its own
        limits (PDF, Word or text, up to the import's size cap), so the row
        lands finished, carrying the text the import extracted. Only storage
        is touched here, so it can run off the event loop and a failure
        leaves nothing in the database; :meth:`record_imported_file` writes
        the row once the import is going ahead.
        """
        document_id = str(uuid.uuid4())
        object_name = self._object_name(document_id, DocumentCategory.CHART)
        self._storage().upload_bytes(
            bucket=self._bucket(),
            object_name=object_name,
            data=data,
            content_type=mime_type,
        )
        now = utc_now()
        return PatientDocument(
            id=document_id,
            patient_id=patient_id,
            user_id=user_id,
            filename=filename,
            mime_type=mime_type,
            gcs_path=object_name,
            size_bytes=len(data),
            category=DocumentCategory.CHART,
            created_at=now,
            finalized_at=now,
            extracted_text=extracted_text,
        )

    def record_imported_file(self, document: PatientDocument) -> PatientDocument:
        """Add the row for a file :meth:`store_imported_file` wrote."""
        return self._repo.add(document)

    def _bucket(self) -> str:
        bucket = self._settings.patient_documents_gcs_bucket
        if not bucket:
            raise DocumentsBucketNotConfiguredError(
                "patient_documents_gcs_bucket is not configured"
            )
        return bucket

    def _object_name(self, document_id: str, category: DocumentCategory) -> str:
        # Layout: gs://<bucket>/<tenant>/<category>/<uuid>.
        # * Tenant in the path so a bucket-policy review can confirm
        #   tenant isolation at the storage layer too (defense in
        #   depth against any future RLS regression).
        # * Category in the path so the GCS-level access audit (e.g.
        #   `gsutil ls`, log forensics) can grep for restricted-
        #   category traffic without a DB join, and so a future
        #   bucket split (e.g. move psychotherapy_notes to a
        #   stricter-IAM bucket) is a path-prefix migration rather
        #   than a content scan.
        # When tenant_id is None (single-tenant deploys), fall back to
        # a fixed "default" prefix so the path shape stays predictable.
        prefix = self._tenant_id or "default"
        return f"{prefix}/{category.value}/{document_id}"

    # --- init / finalize ---------------------------------------------

    def init_upload(
        self,
        *,
        patient_id: str,
        filename: str,
        mime_type: str,
        size_bytes: int,
        category: DocumentCategory = DocumentCategory.CHART,
        user_id: str | None = None,
        uploaded_by_patient_id: str | None = None,
    ) -> InitUploadResult:
        """Mint a signed PUT URL + insert a placeholder row.

        Validates mime + size before any GCS round-trip so a bad
        request fails fast and never reserves a path. ``size_bytes``
        is the client-claimed size; the real check happens at
        finalize against the live blob metadata.

        Exactly one of ``user_id`` and ``uploaded_by_patient_id`` says who
        is uploading — the clinician, or the patient the chart is about.
        Passing both or neither is a programming error rather than a bad
        request, and raises before anything is written; the table's CHECK
        says the same thing one layer down.

        ``category`` defaults to :attr:`DocumentCategory.CHART` —
        the doc is part of the patient record and visible to co-
        treating clinicians via patient_clinicians grants. Pass
        :attr:`DocumentCategory.THERAPIST_PRIVATE` or
        :attr:`DocumentCategory.PSYCHOTHERAPY_NOTES` to restrict to
        the uploader; see the enum docstring for the regulatory
        difference between those two values. Category is immutable
        after init.
        """
        if (user_id is None) == (uploaded_by_patient_id is None):
            raise ValueError(
                "init_upload needs exactly one uploader: user_id or uploaded_by_patient_id"
            )
        if mime_type not in ALLOWED_MIME_TYPES:
            raise UnsupportedMimeTypeError(mime_type)
        max_bytes = self._settings.patient_documents_max_bytes
        if size_bytes > max_bytes:
            raise FileTooLargeError(size_bytes, max_bytes)
        if size_bytes <= 0:
            raise FileTooLargeError(size_bytes, max_bytes)

        document_id = str(uuid.uuid4())
        object_name = self._object_name(document_id, category)
        bucket = self._bucket()

        upload = self._storage().make_upload_target(
            bucket=bucket,
            object_name=object_name,
            content_type=mime_type,
            max_bytes=max_bytes,
            ttl_seconds=self._settings.patient_documents_upload_url_ttl_seconds,
        )

        document = PatientDocument(
            id=document_id,
            patient_id=patient_id,
            user_id=user_id,
            filename=filename,
            mime_type=mime_type,
            gcs_path=object_name,
            size_bytes=0,  # filled in by finalize
            category=category,
            created_at=utc_now(),
            uploaded_by_patient_id=uploaded_by_patient_id,
        )
        self._repo.add(document)

        return InitUploadResult(
            document=document,
            upload=upload,
            max_bytes=max_bytes,
        )

    def finalize_upload(
        self,
        *,
        document_id: str,
        user_id: str,
    ) -> PatientDocument:
        """Verify the uploaded object and enqueue off-request text extraction.

        Only the cheap, synchronous half of finalize runs here: the GCS
        blob is checked against the same constraints the signed URL
        enforced (defense-in-depth against a tampered or bypassed
        upload). The heavy part — GCS download, PyMuPDF, Document AI —
        runs on a Cloud Tasks worker; see :meth:`run_finalize_extraction`.

        Returns the updated PatientDocument with ``finalized_at`` set and
        ``extraction_status='pending'``. Raises if:

        * the document doesn't exist or belongs to another user
        * the storage object isn't there yet (browser never uploaded)
        * the blob is bigger than the configured cap or carries a
          mime type outside the whitelist (signed-URL bypass attempt)
        """
        document = self._repo.get(document_id, user_id)
        if document is None:
            return _raise_not_found()
        if document.finalized_at is not None:
            return document  # idempotent: re-finalize is a no-op

        size_bytes = self._verify_uploaded_object(document)

        updated = self._repo.mark_pending(
            document_id=document_id,
            user_id=user_id,
            size_bytes=size_bytes,
            finalized_at=utc_now(),
        )
        if updated is None:
            return _raise_not_found()

        try:
            enqueue(
                self._settings.document_finalize_task_queue,
                "/api/internal/jobs/finalize-document",
                {"document_id": document_id, "user_id": user_id},
                dedup_key=document_id,
            )
        except AlreadyExists:
            # A finalize job for this document is already queued (double
            # finalize, or a client retry inside the dedup window) — the
            # worker will pick it up. Don't revert the pending row.
            logger.info("finalize-document already enqueued for document %s (dedup)", document_id)

        return updated

    def _verify_uploaded_object(self, document: PatientDocument) -> int:
        """Re-check the stored blob against the rules the signed URL carried.

        The signed URL already pinned content type and size at the storage
        layer; this asks the object itself, so a constraint that was
        tampered with or a provider whose behaviour shifted is caught before
        the row is stamped finalized. Returns the object's real size in
        bytes — which is what gets written, rather than the size the client
        claimed at init.

        Shared by both uploaders, deliberately: whether a clinician or a
        patient sent the file changes who may finish the upload, and changes
        nothing about what the file is allowed to be.
        """
        metadata = self._storage().fetch_metadata(
            bucket=self._bucket(),
            object_name=document.gcs_path,
        )
        if metadata is None:
            raise UploadNotCompleteError("storage object not found")
        size_bytes, content_type = metadata
        max_bytes = self._settings.patient_documents_max_bytes
        if size_bytes > max_bytes:
            raise FileTooLargeError(size_bytes, max_bytes)
        if content_type and content_type not in ALLOWED_MIME_TYPES:
            raise UnsupportedMimeTypeError(content_type)
        return size_bytes

    def _verify_uploaded_bytes(self, document: PatientDocument) -> None:
        """Read the stored object's first bytes and refuse a file that lied.

        Everything up to here has trusted something the uploader wrote. The
        signed URL pinned a content type the browser declared; the blob
        recheck asks the storage service, which is repeating that same
        declaration back. A text file renamed ``.png`` and uploaded as
        ``image/png`` passes both and is on the chart.

        So this asks the file. It is the cheapest possible version of the
        question — the first sixteen bytes against three fixed signatures —
        and it is on the patient's half of the surface because that is the
        half where the file comes from outside the practice. A clinician
        uploading from their own machine is inside the trust boundary the
        rest of the system already draws.

        Not a malware scan: that runs after finalize (``malware_scan``) and
        asks whether the contents are safe, not what kind of file this is.
        """
        head = self._storage().download_head(
            bucket=self._bucket(),
            object_name=document.gcs_path,
            length=_SNIFF_BYTES,
        )
        actual = _sniffed_mime_type(head)
        if actual != document.mime_type:
            raise UnsupportedMimeTypeError(document.mime_type)

    def finalize_patient_upload(
        self,
        *,
        document_id: str,
        patient_id: str,
    ) -> PatientDocument:
        """Verify the object a patient uploaded and stamp the row finalized.

        The same blob validation the clinician path runs, plus one the
        clinician path does not: the stored bytes have to begin the way the
        declared type begins (see :meth:`_verify_uploaded_bytes`). With a
        scanner configured the row lands ``scan_status='pending'`` and the
        route schedules the scan. No text extraction job is queued:

        * Nothing reads it. An insurance card and a message attachment are
          shown to a person, not fed to the chat bundler, so the text would
          be extracted and never asked for.
        * The worker resolves its tenant from the uploading clinician's
          user id (``document_finalize_worker.run_document_finalize_job``),
          and a patient upload has no clinician. Queueing one would mean a
          second tenant-resolution path on a surface that has just accepted
          a file from outside the practice, which is a larger change than
          extraction is worth here.

        So the row lands ``extraction_status='complete'`` with no text, the
        state a scanned PDF reaches when OCR is unavailable.

        Idempotent: re-calling on an already-finalized row returns it
        unchanged, so a retry after a flaky network is not a second upload.
        """
        document = self._repo.get_for_patient_principal(document_id, patient_id)
        if document is None:
            return _raise_not_found()
        if document.finalized_at is not None:
            return document

        size_bytes = self._verify_uploaded_object(document)
        self._verify_uploaded_bytes(document)
        updated = self._repo.mark_finalized_for_patient_principal(
            document_id=document_id,
            patient_id=patient_id,
            size_bytes=size_bytes,
            finalized_at=utc_now(),
            scan_status=SCAN_PENDING if self._settings.malware_scanner != "none" else None,
        )
        if updated is None:
            return _raise_not_found()
        return updated

    def list_for_patient_principal(self, patient_id: str) -> list[PatientDocument]:
        """The calling patient's own documents, newest first."""
        return self._repo.list_for_patient_principal(patient_id)

    def signed_download_url_for_patient(
        self,
        document_id: str,
        patient_id: str,
        *,
        disposition: Literal["attachment", "inline"] = "attachment",
    ) -> tuple[PatientDocument, str] | None:
        """A short-lived signed GET URL for one of the patient's own documents.

        ``None`` when there is no such document on this patient's own
        surface — the caller turns that into the same 404 an id that never
        existed gets. A file the scan rule holds back raises (``require_servable``).
        """
        document = self._repo.get_for_patient_principal(document_id, patient_id)
        if document is None or document.finalized_at is None:
            return None
        require_servable(document, self._settings)
        return document, self._download_url(document, disposition)

    def run_finalize_extraction(
        self,
        *,
        document_id: str,
        user_id: str,
        transient_is_terminal: bool = False,
        tenant_schema: str | None = None,
    ) -> PatientDocument:
        """Worker body: download the blob and run PyMuPDF / Document AI.

        Invoked off-request by the Cloud Tasks worker for a document
        left ``pending`` by :meth:`finalize_upload`. Idempotent against
        duplicate deliveries: if the row is no longer ``pending`` (an
        earlier delivery already completed it), this is a no-op that
        returns the current row.

        Raises :class:`DocumentExtractionFailedError` once the row has
        been durably marked ``failed`` — a deterministic PyMuPDF error,
        or a transient error (e.g. a GCS hiccup) on ``transient_is_terminal``
        (the queue's last delivery attempt). Raises
        :class:`TransientDocumentExtractionError` for a transient error
        on any earlier attempt, so the caller can answer 5xx and let the
        queue retry with backoff. Document AI failures never raise —
        :meth:`DocumentAiOcrClient.extract` already maps every failure
        mode to ``None`` (extracted_via='unavailable'), which is a
        successful completion with no text, not an extraction failure.

        ``tenant_schema`` is the practice the job runs for. The registered
        :class:`~.document_ocr_policy.DocumentOcrPolicy` is asked about it
        only when a scanned PDF needs the OCR fallback; a declined practice's
        scan lands as if OCR were not configured (no text, ``extracted_via``
        unset).
        """
        document = self._repo.get(document_id, user_id)
        if document is None:
            return _raise_not_found()
        if document.extraction_status != ExtractionStatus.PENDING:
            return document  # already processed by an earlier delivery

        # Text extraction is PDF-only. PNG/JPEG land in the bundle as
        # images and skip both PyMuPDF and the OCR fallback.
        extracted_text: str | None = None
        extracted_via: str | None = None
        extraction_metadata: dict[str, object] | None = None

        if document.mime_type == "application/pdf":
            storage = self._storage()
            bucket = self._bucket()
            try:
                raw = storage.download_bytes(
                    bucket=bucket,
                    object_name=document.gcs_path,
                )
            except Exception as exc:
                if transient_is_terminal:
                    self._mark_failed_or_raise_not_found(document_id, user_id, exc)
                raise TransientDocumentExtractionError(str(exc)) from exc

            try:
                extracted_text = _extract_pdf_text(raw)
            except Exception as exc:
                # A corrupt/malformed PDF fails the same way on every retry —
                # deterministic, so don't wait for the queue to exhaust attempts.
                self._mark_failed_or_raise_not_found(document_id, user_id, exc)

            if extracted_text is not None:
                extracted_via = "pymupdf"
            elif (
                self._ocr is not None
                and self._ocr.is_configured
                and get_document_ocr_policy().offers_ocr(tenant_schema)
            ):
                # PyMuPDF saw fewer than the scanned-doc threshold —
                # fall back to Document AI. Any failure is soft.
                ocr_result = self._ocr.extract(
                    pdf_bytes=raw,
                    mime_type=document.mime_type,
                )
                if ocr_result is not None:
                    extracted_text = ocr_result.text
                    extracted_via = "document_ai"
                    extraction_metadata = {
                        "page_count": ocr_result.page_count,
                        "avg_confidence": ocr_result.avg_confidence,
                        "low_confidence_pages": list(ocr_result.low_confidence_pages),
                        "latency_ms": ocr_result.latency_ms,
                    }
                else:
                    extracted_via = "unavailable"

        # Best-effort document summary for the chat bundler's render-cap
        # fallback. Soft: never blocks completion.
        extraction_metadata = _with_summary(extraction_metadata, extracted_text)

        updated = self._repo.mark_extraction_complete(
            document_id=document_id,
            user_id=user_id,
            extraction=FinalizedExtraction(
                text=extracted_text,
                via=extracted_via,
                metadata=extraction_metadata,
            ),
        )
        if updated is None:
            return _raise_not_found()
        return updated

    def _mark_failed_or_raise_not_found(
        self,
        document_id: str,
        user_id: str,
        cause: Exception,
    ) -> NoReturn:
        """Durably mark ``failed`` then raise :class:`DocumentExtractionFailedError`.

        Shared by both the deterministic-PyMuPDF-error and
        exhausted-retries paths in :meth:`run_finalize_extraction`. Always
        raises — either :class:`PatientDocumentError` (the row vanished)
        or :class:`DocumentExtractionFailedError`.
        """
        failed = self._repo.mark_extraction_failed(document_id=document_id, user_id=user_id)
        if failed is None:
            _raise_not_found()
        raise DocumentExtractionFailedError(str(cause)) from cause

    # --- reads --------------------------------------------------------

    def get(self, document_id: str, user_id: str) -> PatientDocument | None:
        doc = self._repo.get(document_id, user_id)
        if doc is None or doc.finalized_at is None:
            return None
        return doc

    def list_for_patient(self, patient_id: str, user_id: str) -> list[PatientDocument]:
        return self._repo.list_for_patient(patient_id, user_id)

    def read_file(self, document: PatientDocument) -> bytes:
        """The stored file's bytes, for a document the caller already read.

        Access was decided by the read that produced ``document``; this
        only fetches what that row points at, from whichever store the
        deployment runs.
        """
        return self._storage().download_bytes(
            bucket=self._bucket(),
            object_name=document.gcs_path,
        )

    def signed_download_url(
        self,
        document_id: str,
        user_id: str,
        *,
        disposition: Literal["attachment", "inline"] = "attachment",
    ) -> tuple[PatientDocument, str] | None:
        document = self.get(document_id, user_id)
        if document is None:
            return None
        require_servable(document, self._settings)
        return document, self._download_url(document, disposition)

    def _download_url(
        self,
        document: PatientDocument,
        disposition: Literal["attachment", "inline"],
    ) -> str:
        """Mint the signed GET URL. Access was decided before we got here.

        ``inline`` lets the in-app viewer render PDFs and images in place;
        ``attachment`` forces a download with a friendly filename.
        """
        return self._storage().make_download_url(
            bucket=self._bucket(),
            object_name=document.gcs_path,
            ttl_seconds=self._settings.patient_documents_download_url_ttl_seconds,
            response_disposition=(
                f'{disposition}; filename="{_sanitize_filename(document.filename)}"'
            ),
        )

    # --- writes -------------------------------------------------------

    def soft_delete(self, document_id: str, user_id: str) -> PatientDocument | None:
        """Tombstone the row; GCS-object cleanup is ak6m.2.1."""
        document = self._repo.get(document_id, user_id)
        if document is None:
            return None
        deleted = self._repo.soft_delete(document_id, user_id, utc_now())
        if not deleted:
            return None
        document.deleted_at = utc_now()
        return document


def _raise_not_found() -> PatientDocument:
    raise PatientDocumentError("document not found")


def _sniffed_mime_type(head: bytes) -> str | None:
    """Which accepted type these opening bytes are, or ``None`` for no match.

    ``None`` is the answer for an empty read and for anything outside the
    three, and both mean the same thing to the caller: this is not a file
    this surface takes. Pure, so the whole rule is testable without a
    storage backend.
    """
    for signature, mime_type in _MAGIC_BYTES:
        if head.startswith(signature):
            return mime_type
    return None


def _extract_pdf_text(data: bytes) -> str | None:
    """Run PyMuPDF on a PDF byte string.

    Returns the joined text if the result is meaningfully long;
    ``None`` for scanned PDFs (treated as <100 chars). PyMuPDF
    exceptions bubble — a malformed PDF that PyMuPDF can't open fails the
    same way on every retry, so the caller (``run_finalize_extraction``)
    treats it as a deterministic, non-retryable extraction failure.
    """
    import pymupdf

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        pages: list[str] = []
        for page in doc:
            pages.append(page.get_text())
    body = "".join(pages).strip()
    if len(body) < _SCANNED_PDF_TEXT_THRESHOLD:
        return None
    return body


def _with_summary(
    metadata: dict[str, object] | None,
    extracted_text: str | None,
) -> dict[str, object] | None:
    """Return ``metadata`` augmented with a ``summary`` key when warranted.

    Returns the input unchanged (possibly ``None``) when there is nothing
    to summarize, so the caller's metadata handling stays a single line.
    """
    summary = _summarize_extracted_text(extracted_text)
    if summary is None:
        return metadata
    merged = dict(metadata) if metadata is not None else {}
    merged["summary"] = summary
    return merged


def _summarize_extracted_text(extracted_text: str | None) -> str | None:
    """Produce a short, stored summary of an extracted document body.

    Returns ``None`` when there is nothing worth summarizing (no text,
    or a body short enough that the bundler will render it whole). The
    summary is a deterministic head-excerpt — cheap, never fails, never
    blocks finalize. It is PHI (derived from chart content): callers
    persist it to the DB alongside ``extracted_text``; it must never be
    logged. See ``_SUMMARY_EXCERPT_CHARS`` for the producer rationale.
    """
    if extracted_text is None:
        return None
    body = extracted_text.strip()
    if len(body) <= _SUMMARY_MIN_TEXT_CHARS:
        return None
    excerpt = " ".join(body[:_SUMMARY_EXCERPT_CHARS].split())
    return f"{excerpt} […]"


def _sanitize_filename(name: str) -> str:
    # Strip CR/LF and quotes so a malicious filename can't smuggle a
    # header break into Content-Disposition. We don't try to do full
    # MIME encoding here — the GCS signed URL handles the heavy
    # lifting and the browser receives a UTF-8 string.
    return name.replace("\r", "").replace("\n", "").replace('"', "").strip() or "document"
