# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The one clearinghouse implementation this codebase ships: Stedi.

JSON in, JSON out — no raw X12 assembly and no SFTP drop, because Stedi's
JSON-in/JSON-out API does that translation for us. ``app.claims.clearinghouse``
exists as a ``Protocol`` for portability, not because a second vendor is
planned; this module is the only implementation.

Five hosts, because Stedi splits its healthcare API across them:

* ``healthcare.us.stedi.com`` — eligibility.
* ``payers.us.stedi.com`` — the payer directory search.
* ``core.us.stedi.com`` — the generic transaction-polling API (used to fetch
  the inbound 277CA/835 that follow a submission); the 277CA itself is read
  as JSON from the healthcare host's report endpoint.
* ``enrollments.us.stedi.com`` — provider registration and payer enrollment.
* ``manager.us.stedi.com`` — batch eligibility: submit, batch status, results.

Those five are the default and are what every real deployment talks to. A
deployment that has to be answered by something else — the end-to-end
harness and its stand-in clearinghouse, a recording proxy — says so once, in
the credentials the adapter is constructed with
(``ClearinghouseCredentials.base_url``), and all five are then served from
that one origin under the same version paths. Where to point the adapter is
a property of the deployment's clearinghouse account, which is why it rides
with the credentials rather than on a second configuration path of its own.

Claim submission does not go through the hosts above. It goes to the
vendor's own claim API through its SDK, because that API is the only one
that keeps a per-claim history: a claim filed through the compatibility
endpoint cannot afterwards be asked what happened to it. What comes back is
the vendor's claim id, which stays the same across resubmissions and is what
its acknowledgements and remittances are matched against.

Idempotency: eligibility, payer search, and transaction/enrollment reads are
side-effect-free, so they retry any transient failure (``Idempotency.SAFE``).
Claim submission is deduped server-side by an idempotency key the caller
mints and persists before the call (one per submission attempt), which
travels on the request body. Verified against the vendor 2026-09-09: the
same key with the same claim replays the original answer — the same claim
id, no second claim filed — while the same key with a different claim is
refused. That is what makes a retry after a timeout safe. A repeat while the
original is still in flight surfaces as ``ClearinghouseInFlightError`` and is
deliberately not retried here; the caller decides when to resend. Provider
registration and enrollment creation carry no such key and stay
``Idempotency.UNSAFE``: only a failure that never reached the network (DNS,
connection refused) is retried automatically. A batch eligibility submit is
not retried at all: it carries no key, and a replay is a second batch.

Logging here is limited to what the module docstring for ``app.claims``
allows: claim control numbers, claim/transaction state, payer id, trace id,
and CARC/RARC-style edit codes. Never the API key, never a request or
response body.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Any, NoReturn
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from ..models.eligibility_refresh import BatchCheck
    from .credentials import ClearinghouseCredentials

from ..models.claims_transport import (
    ClaimSubmissionRequest,
    ClaimSubmissionResult,
    DocumentDownload,
    DocumentUpload,
    Enrollment,
    EnrollmentFilters,
    EnrollmentPage,
    EnrollmentRequest,
    Payer,
    ProviderRecord,
    ProviderRegistration,
    TaskCompletion,
    TransactionDocument,
    TransactionPage,
)
from ..models.eligibility_refresh import BatchCheckResult, BatchPoll
from ..models.eligibility_wire import EligibilityRequest, EligibilityResponse
from ..reliability import HTTP_REQUEST, Idempotency, RetryExhaustedError, call_with_retry
from .clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseBatchNotAcceptedError,
    ClearinghouseError,
    ClearinghouseInFlightError,
    ClearinghouseNotFoundError,
    ClearinghouseNotProvisionedError,
    ClearinghouseRateLimitedError,
    ClearinghouseRequestChangedError,
    ClearinghouseTransactionSettingError,
    ClearinghouseUnavailableError,
    ClearinghouseValidationError,
)
from .sdk_runtime import run_on_sdk_loop
from .sdk_submission import (
    rejection_from_validation,
    result_from_sdk,
    submission_error,
    to_sdk_submission,
)
from .stedi_sdk import client_for

logger = logging.getLogger(__name__)

HEALTHCARE_API_BASE = "https://healthcare.us.stedi.com/2024-04-01"
PAYERS_API_BASE = "https://payers.us.stedi.com/2024-04-01"
CORE_API_BASE = "https://core.us.stedi.com/2023-08-01"
ENROLLMENTS_API_BASE = "https://enrollments.us.stedi.com/2024-09-01"
MANAGER_API_BASE = "https://manager.us.stedi.com/2024-04-01"


@dataclass(frozen=True, slots=True)
class ApiBases:
    """The bases one adapter instance sends to, one per vendor host."""

    healthcare: str
    payers: str
    core: str
    enrollments: str
    manager: str

    @classmethod
    def resolve(cls, base_url: str | None) -> ApiBases:
        """The vendor's own hosts, or all five served from ``base_url``.

        A configured base URL replaces the hostname only: the version
        segment is part of the API's identity rather than of the host, so a
        stand-in that answers for all five (as the end-to-end harness's
        does) is still addressed at ``/2024-04-01/payers/search`` and
        friends.
        """
        if not base_url:
            return DEFAULT_API_BASES
        root = base_url.rstrip("/")
        return cls(
            healthcare=root + urlsplit(HEALTHCARE_API_BASE).path,
            payers=root + urlsplit(PAYERS_API_BASE).path,
            core=root + urlsplit(CORE_API_BASE).path,
            enrollments=root + urlsplit(ENROLLMENTS_API_BASE).path,
            manager=root + urlsplit(MANAGER_API_BASE).path,
        )


#: What an adapter targets when the deployment configures no base URL.
DEFAULT_API_BASES = ApiBases(
    healthcare=HEALTHCARE_API_BASE,
    payers=PAYERS_API_BASE,
    core=CORE_API_BASE,
    enrollments=ENROLLMENTS_API_BASE,
    manager=MANAGER_API_BASE,
)

_REQUEST_TIMEOUT_SECONDS = 20.0

#: Uploading a PDF is a bigger body over a slower hop than an API call.
_UPLOAD_TIMEOUT_SECONDS = 60.0

#: Comfortably inside the vendor's accepted 10-100 range (below 10 is a 400).
_DEFAULT_PAYER_SEARCH_PAGE_SIZE = 25

_HTTP_TOO_MANY_REQUESTS = 429
_HTTP_BAD_REQUEST = 400
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_NOT_FOUND = 404
_HTTP_CONFLICT = 409
_HTTP_UNPROCESSABLE = 422

#: The feed's page size; the vendor allows up to 500.
_TRANSACTION_PAGE_SIZE = 100
#: Above 20 the vendor wants gzip asked for; 20 keeps a page well under its 6 MB cap.
_BATCH_PAGE_SIZE = 20
#: Batch states after which no check of the batch will change.
_BATCH_SETTLED = frozenset({"COMPLETED", "COMPLETED_WITH_ERRORS", "VALIDATION_FAILED"})
#: ``BatchCheckResult.failure`` for a poll item that carries no 271 to read.
BATCH_ITEM_UNREADABLE = "vendor_error"

#: Error codes the vendor's JSON error envelope (``{"code": ..., "message": ...}``)
#: uses for the failure modes this adapter has typed exceptions for.
_INVALID_REQUEST_BODY = "INVALID_REQUEST_BODY"
_ACCOUNT_NOT_PROVISIONED = "ACCOUNT_NOT_PROVISIONED"
_REQUEST_CHANGED = "REQUEST_CHANGED"

#: The submitter loop of an 837P names the sender; Stedi assigns no
#: submitter id of its own and echoes whatever is sent (the recorded
#: ``837p_request_test_payer.json`` and its X12 carry this value), and the
#: receiver is always the clearinghouse itself.
SUBMITTER_IDENTIFICATION = "0000001"
RECEIVER_NAME = "Stedi"


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """The vendor's ``Retry-After`` hint, seconds only (the HTTP-date form is not used)."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _raise_for_error_envelope(response: httpx.Response) -> NoReturn:
    """Translate a non-2xx response into one of this module's typed exceptions.

    Claim submission does not reach this function at all: it goes through
    the vendor's SDK rather than over ``httpx``, and its errors are
    translated in ``app.claims.sdk_submission``.

    Only a 5xx (or a status this function has no name for) becomes
    ``ClearinghouseUnavailableError``; every 4xx the vendor documents has its
    own type so a caller can tell "fix the request" from "wait" from "this
    key can't do that".
    """
    if response.status_code == _HTTP_TOO_MANY_REQUESTS:
        raise ClearinghouseRateLimitedError(f"rate limited: {response.status_code}")

    body: dict[str, Any] | None = None
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            body = parsed
    except ValueError:
        body = None

    raw_code = body.get("code") if body else None
    code = str(raw_code) if isinstance(raw_code, str) and raw_code else None
    message = str(body.get("message", "")) if body else ""

    if code == _ACCOUNT_NOT_PROVISIONED:
        raise ClearinghouseNotProvisionedError(message or "account not provisioned", code=code)
    if code == _INVALID_REQUEST_BODY:
        raise ClearinghouseValidationError(message or "invalid request body", code=code)
    if response.status_code == _HTTP_UNPROCESSABLE or code == _REQUEST_CHANGED:
        raise ClearinghouseRequestChangedError(
            message or "idempotency key reused with a different request", code=code
        )
    if response.status_code == _HTTP_FORBIDDEN:
        raise ClearinghouseAccessDeniedError(message or "access denied", code=code)
    if response.status_code == _HTTP_NOT_FOUND:
        raise ClearinghouseNotFoundError(message or "not found", code=code)
    if response.status_code == _HTTP_CONFLICT:
        raise ClearinghouseInFlightError(
            message or "a request with this idempotency key is still in flight",
            retry_after=_retry_after_seconds(response),
            code=code,
        )
    if response.status_code == _HTTP_BAD_REQUEST and "transaction setting" in message.lower():
        raise ClearinghouseTransactionSettingError(message, code=code)
    if response.status_code == _HTTP_BAD_REQUEST:
        raise ClearinghouseValidationError(message or "bad request", code=code)

    raise ClearinghouseUnavailableError(
        f"unexpected clearinghouse response: {response.status_code}", code=code
    )


def _batch_result(item: dict[str, Any]) -> BatchCheckResult:
    """One poll item: a 271 with the batch's fields beside it, or the vendor's error."""
    check_id = str(item.get("submitterTransactionIdentifier") or "")
    if item.get("status") and not item.get("errors") and not item.get("planStatus"):
        return BatchCheckResult(check_id=check_id, failure=BATCH_ITEM_UNREADABLE)
    try:
        response = EligibilityResponse.model_validate(item)
    except ValidationError:
        return BatchCheckResult(check_id=check_id, failure=BATCH_ITEM_UNREADABLE)
    return BatchCheckResult(check_id=check_id, response=response)


class StediClearinghouseClient:
    """``ClearinghouseClient`` backed by Stedi's JSON healthcare API.

    ``client`` is an injectable ``httpx.Client`` so tests can swap in
    ``httpx.MockTransport`` — no network in this module's own test suite.
    The default client is built once per instance, not per call, so
    connection reuse works the same way it would in production.

    Where the calls go is read off ``credentials.base_url`` once here: unset
    (the ordinary case) means the vendor's own five hosts.
    """

    def __init__(
        self,
        credentials: ClearinghouseCredentials,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self._credentials = credentials
        self._bases = ApiBases.resolve(credentials.base_url)
        self._client = client or httpx.Client(timeout=_REQUEST_TIMEOUT_SECONDS)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Key {self._credentials.api_key}"}

    def _send(
        self, do_call: Callable[[], httpx.Response], *, idempotency: Idempotency, url: str
    ) -> httpx.Response:
        """Run one request through the retry engine.

        Always returns a ``Response`` — a 2xx from a call that succeeded (on
        the first attempt or a retry), or the final non-2xx response from a
        call that exhausted its retry budget or hit a status the policy
        doesn't retry (a 400 is never retried). Callers inspect
        ``status_code`` themselves rather than this helper deciding what
        counts as failure, because a 400 means different things on different
        endpoints (see ``submit_claim``'s edit-rejection handling).
        """

        def _call() -> httpx.Response:
            response = do_call()
            response.raise_for_status()
            return response

        try:
            return call_with_retry(_call, policy=HTTP_REQUEST, idempotency=idempotency)
        except RetryExhaustedError as exc:
            if isinstance(exc.last_exc, httpx.HTTPStatusError):
                return exc.last_exc.response
            logger.error("clearinghouse_unreachable url=%s err=%s", url, exc.last_exc)
            raise ClearinghouseUnavailableError(str(exc.last_exc)) from exc
        except httpx.HTTPStatusError as exc:
            return exc.response
        except httpx.RequestError as exc:
            logger.error("clearinghouse_request_failed url=%s err=%s", url, exc)
            raise ClearinghouseUnavailableError(str(exc)) from exc

    def _get(self, url: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        return self._send(
            lambda: self._client.get(url, params=params, headers=self._headers()),
            idempotency=Idempotency.SAFE,
            url=url,
        )

    def _post(
        self,
        url: str,
        *,
        json: dict[str, Any],
        idempotency: Idempotency,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        merged = {**self._headers(), **(headers or {})}
        return self._send(
            lambda: self._client.post(url, json=json, headers=merged),
            idempotency=idempotency,
            url=url,
        )

    def search_payers(self, query: str) -> list[Payer]:
        response = self._get(
            f"{self._bases.payers}/payers/search",
            params={"query": query, "pageSize": _DEFAULT_PAYER_SEARCH_PAGE_SIZE},
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        body = response.json()
        return [Payer.model_validate(item["payer"]) for item in body.get("items", [])]

    def check_eligibility(self, req: EligibilityRequest) -> EligibilityResponse:
        response = self._post(
            f"{self._bases.healthcare}/change/medicalnetwork/eligibility/v3",
            json=req.model_dump(exclude_none=True),
            idempotency=Idempotency.SAFE,
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        logger.info(
            "clearinghouse_eligibility_checked payer_id=%s",
            req.tradingPartnerServiceId,
        )
        return EligibilityResponse.model_validate(response.json())

    def submit_eligibility_batch(self, checks: list[BatchCheck], *, name: str) -> str:
        """POST the batch once, outside the retry engine: a replay would be a second batch.

        The vendor's reference says a 400 refuses the whole batch, and a
        connection that never opened sent nothing; those two are
        :class:`ClearinghouseBatchNotAcceptedError`. A 401 or 403 never got past
        authentication and will not change on a resend:
        :class:`ClearinghouseAccessDeniedError`. It says nothing of a 429 or any
        other answer, so those may have been taken.
        """
        url = f"{self._bases.manager}/eligibility-manager/batch-eligibility"
        body = {
            "name": name,
            "items": [
                {
                    "submitterTransactionIdentifier": c.check_id,
                    **c.request.model_dump(exclude_none=True),
                }
                for c in checks
            ],
        }
        try:
            response = self._client.post(url, json=body, headers=self._headers())
        except httpx.ConnectError as exc:
            raise ClearinghouseBatchNotAcceptedError("could not connect") from exc
        except httpx.RequestError as exc:
            raise ClearinghouseUnavailableError(type(exc).__name__) from exc
        if response.status_code == _HTTP_BAD_REQUEST:
            raise ClearinghouseBatchNotAcceptedError("the vendor refused the batch")
        if response.status_code in (_HTTP_UNAUTHORIZED, _HTTP_FORBIDDEN):
            raise ClearinghouseAccessDeniedError(
                f"the vendor refused the key: {response.status_code}"
            )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        batch_id = response.json().get("batchId")
        if not isinstance(batch_id, str) or not batch_id:
            raise ClearinghouseUnavailableError("the batch answer carried no batchId")
        logger.info("clearinghouse_batch_submitted batch_id=%s checks=%d", batch_id, len(checks))
        return batch_id

    def poll_eligibility_batch(self, batch_id: str) -> BatchPoll:
        """The batch's results once the vendor says it is settled; nothing before.

        Results are read only when the batch status is settled, so a pass is
        not paged through again on every poll. Finished also needs every
        check's result to have appeared, which the vendor says can lag.
        """
        response = self._get(f"{self._bases.manager}/eligibility-manager/batch/{batch_id}")
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        status = response.json()
        if status.get("status") not in _BATCH_SETTLED:
            return BatchPoll(results=[], finished=False)
        results: list[BatchCheckResult] = []
        params: dict[str, Any] = {"batchId": batch_id, "pageSize": _BATCH_PAGE_SIZE}
        while True:
            page = self._get(
                f"{self._bases.manager}/eligibility-manager/polling/batch-eligibility",
                params=params,
            )
            if page.status_code != httpx.codes.OK:
                _raise_for_error_envelope(page)
            body = page.json()
            results += [_batch_result(item) for item in body.get("items", [])]
            token = body.get("nextPageToken")
            if not token:
                break
            params = {**params, "pageToken": token}
        finished = len(results) >= int(status.get("totalCount") or 0)
        logger.info(
            "clearinghouse_batch_polled batch_id=%s status=%s results=%d",
            batch_id,
            status.get("status"),
            len(results),
        )
        return BatchPoll(results=results, finished=finished)

    def submit_claim(
        self, req: ClaimSubmissionRequest, *, idempotency_key: str
    ) -> ClaimSubmissionResult:
        """File ``req`` on the vendor's own claim API.

        This is the one write in the adapter, and it goes through the native
        endpoint rather than the X12 compatibility shim for a reason that is
        not cosmetic: the claim-lifecycle API only knows claims filed here.
        A claim submitted through the shim has no timeline, so nothing can
        ever read its acknowledgements or its payments.

        The retry engine is not in this path. Replay safety is the vendor's
        job here — ``idempotency_key`` travels on the body, and the vendor
        answers a repeat with the original claim — and the SDK does its own
        retrying underneath.
        """

        async def file() -> Any:
            client = await client_for(self._credentials)
            return await client.create_professional_claim_submission(
                to_sdk_submission(req, idempotency_key=idempotency_key)
            )

        try:
            output = run_on_sdk_loop(file())
        except ClearinghouseError:
            raise
        except Exception as exc:
            # A claim the vendor could not read is a rejection with field
            # names on it, not a transport failure — see
            # ``rejection_from_validation``.
            rejected = rejection_from_validation(exc, req=req)
            if rejected is None:
                raise submission_error(exc) from exc
            result = rejected
        else:
            result = result_from_sdk(output, req=req)
        logger.info(
            "clearinghouse_claim_submitted status=%s control_number=%s payer_id=%s",
            result.status,
            result.controlNumber,
            result.payer.payerId,
        )
        return result

    def get_transaction(self, transaction_id: str) -> TransactionDocument:
        response = self._get(f"{self._bases.core}/transactions/{transaction_id}")
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return TransactionDocument.model_validate(response.json())

    def list_transactions(
        self, *, start: datetime | None = None, page_token: str | None = None
    ) -> TransactionPage:
        params: dict[str, Any] = {"pageSize": _TRANSACTION_PAGE_SIZE}
        if page_token:
            params["pageToken"] = page_token
        elif start is not None:
            params["startDateTime"] = start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        response = self._get(f"{self._bases.core}/polling/transactions", params=params)
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return TransactionPage.model_validate(response.json())

    def get_claim_acknowledgment(self, transaction_id: str) -> dict[str, Any]:
        response = self._get(
            f"{self._bases.healthcare}/change/medicalnetwork/reports/v2/{transaction_id}/277"
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        body = response.json()
        return body if isinstance(body, dict) else {}

    def get_remittance_report(self, transaction_id: str) -> dict[str, Any]:
        """The 835 behind ``transaction_id``, as the vendor's JSON.

        The only place service-line detail can be had. The vendor's claim
        API reports payment at claim level — one CLP loop — so a practice
        that needs to know which session was denied has to come here.
        """
        response = self._get(
            f"{self._bases.healthcare}/change/medicalnetwork/reports/v2/{transaction_id}/835"
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        body = response.json()
        return body if isinstance(body, dict) else {}

    def create_provider(self, provider: ProviderRegistration) -> ProviderRecord:
        response = self._post(
            f"{self._bases.enrollments}/providers",
            json=provider.model_dump(exclude_none=True),
            idempotency=Idempotency.UNSAFE,
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return ProviderRecord.model_validate(response.json())

    def create_enrollment(self, enrollment: EnrollmentRequest) -> Enrollment:
        response = self._post(
            f"{self._bases.enrollments}/enrollments",
            json=enrollment.model_dump(exclude_none=True),
            idempotency=Idempotency.UNSAFE,
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return Enrollment.model_validate(response.json())

    def get_enrollment(self, enrollment_id: str) -> Enrollment:
        response = self._get(f"{self._bases.enrollments}/enrollments/{enrollment_id}")
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return Enrollment.model_validate(response.json())

    def upload_enrollment_document(
        self, enrollment_id: str, *, name: str, task_id: str
    ) -> DocumentUpload:
        response = self._post(
            f"{self._bases.enrollments}/enrollments/{enrollment_id}/documents",
            json={"name": name, "taskId": task_id},
            idempotency=Idempotency.UNSAFE,
        )
        if response.status_code not in (httpx.codes.OK, httpx.codes.CREATED):
            _raise_for_error_envelope(response)
        return DocumentUpload.model_validate(response.json())

    def put_document(self, upload_url: str, content: bytes) -> None:
        """Write the PDF to the pre-signed URL the vendor handed back.

        Not routed through ``_post``: this goes to the vendor's storage
        provider rather than its API, so it carries no ``Authorization``
        header — presenting one makes the signed request invalid — and it is
        not addressed relative to the configured base URL.
        """
        response = self._client.put(
            upload_url,
            content=content,
            headers={"Content-Type": "application/pdf"},
            timeout=_UPLOAD_TIMEOUT_SECONDS,
        )
        if response.status_code not in (httpx.codes.OK, httpx.codes.NO_CONTENT):
            logger.warning("clearinghouse_document_upload_failed status=%d", response.status_code)
            raise ClearinghouseUnavailableError(
                f"the document store refused the upload ({response.status_code})"
            )

    def download_enrollment_document(self, document_id: str) -> DocumentDownload:
        response = self._get(f"{self._bases.enrollments}/documents/{document_id}/download")
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return DocumentDownload.model_validate(response.json())

    def hosts_enrollment_documents(self, url: str) -> bool:
        """Matched against the *configured* base, not the vendor's public host.

        The end-to-end harness serves the same API from somewhere else
        entirely, and a hard-coded ``enrollments.us.stedi.com`` would make
        every link there look external — which is exactly the case that
        cannot then be tested.
        """
        return url.startswith(f"{self._bases.enrollments}/")

    def resolve_enrollment_link(self, url: str) -> DocumentDownload:
        if not self.hosts_enrollment_documents(url):
            # The account key goes to the clearinghouse and nowhere else. The
            # URL arrived inside a payer's task, which is not a place we
            # control, so this is checked here as well as at the route.
            msg = "refusing to send the account key to a host the clearinghouse does not own"
            raise ClearinghouseError(msg)
        response = self._get(url)
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return DocumentDownload.model_validate(response.json())

    def complete_enrollment_task(self, task_id: str, completion: TaskCompletion) -> None:
        response = self._post(
            f"{self._bases.enrollments}/tasks/{task_id}",
            json=completion.model_dump(exclude_none=True),
            idempotency=Idempotency.UNSAFE,
        )
        if response.status_code not in (httpx.codes.OK, httpx.codes.NO_CONTENT):
            _raise_for_error_envelope(response)

    def list_enrollments(self, filters: EnrollmentFilters) -> EnrollmentPage:
        response = self._get(
            f"{self._bases.enrollments}/enrollments", params=filters.query_params()
        )
        if response.status_code != httpx.codes.OK:
            _raise_for_error_envelope(response)
        return EnrollmentPage.model_validate(response.json())
