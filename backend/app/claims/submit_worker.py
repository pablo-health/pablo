# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The outbox: file every ``validated`` claim, once.

Confirming a claim writes ``validated`` and returns. This worker, run on a
schedule, is what sends it: a bounded, oldest-first scan of the claims the
principal owns, one submission call each, and the state advanced only on
the clearinghouse's answer.

The one thing this module exists to get right is filing a claim exactly
once. The submission call is keyed: the caller mints an idempotency key
per attempt, and the vendor answers a repeat of the same key and body with
the original result instead of a second claim. So:

1. The key is minted and written on the claim, with a pending timestamp,
   and **committed** before the call is made. A crash anywhere after that
   leaves a claim whose row says an attempt is in flight. The write is
   conditional on there being no marker yet, so of two overlapping passes
   only the one that wrote it makes the call.
2. The next run finds that claim and reconciles it before touching
   anything else. First it asks the feed whether the claim went out — an
   outbound 837 carrying the claim's control number since the marker was
   written — and if so records the filing without calling submit at all.
   If not, it resends with the **stored** key, which the vendor treats as
   the same attempt: a replay if the first call reached it, a first
   filing if it never did. The key is never re-minted for an attempt in
   flight, and never reused across claims — a corrected claim is a new
   row with its own control number and its own key.
3. A transient failure (timeout, 5xx, rate limit, a 409 for a key still
   being processed) leaves the marker in place for the next run. A refusal
   the vendor documents as permanent — a malformed request, an account
   not provisioned for the payer, a key reused with a different body —
   parks the claim as ``stalled`` with the reason, since sending it again
   unchanged would fail the same way; a person resolves it and files a
   corrected claim.

The synchronous answer is either an accept (the claim becomes
``submitted``, with the vendor's claim id) or an edit rejection (the claim
becomes ``rejected`` with the edits stored on it and announced as a
``rejected`` event, codes only). Nothing else moves a claim here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from ..models.claims import SubmissionFinding
from ..settings import get_settings
from .clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseError,
    ClearinghouseInFlightError,
    ClearinghouseNotProvisionedError,
    ClearinghouseRateLimitedError,
    ClearinghouseRequestChangedError,
    ClearinghouseTransactionSettingError,
    ClearinghouseUnavailableError,
    ClearinghouseValidationError,
    describe_error,
)
from .prefiling import reasons_to_hold
from .receipts import move, owned_by_principal, reject, stall
from .wire import ClaimMappingError, to_submission_request

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from ..models.claims import Claim
    from ..models.claims_transport import ClaimSubmissionRequest, TransactionDocument
    from ..repositories.coverage import PayerRepository
    from .clearinghouse import ClearinghouseClient
    from .receipts import ClaimPipeline

logger = logging.getLogger(__name__)

MAX_SUBMISSIONS_PER_RUN = 50

#: The feed excludes its start instant and buffers the last few seconds, so
#: the reconcile lookup starts a little before the pending marker.
_FEED_LOOKBACK = timedelta(minutes=2)
_FEED_MAX_PAGES = 5
_CLAIM_TRANSACTION_SET = "837"
_CONTROL_NUMBER_ELEMENT = "CLM-01"
_VENDOR_CLAIM_ID_ELEMENT = "BHT-03"

#: A failure the vendor documents as permanent, and the code a person sees.
_PERMANENT_REFUSALS: tuple[tuple[type[ClearinghouseError], str, str], ...] = (
    (ClearinghouseValidationError, "invalid_request", "The clearinghouse refused the request body"),
    (
        ClearinghouseNotProvisionedError,
        "not_provisioned",
        "The account is not enrolled with this payer for claims",
    ),
    (
        ClearinghouseTransactionSettingError,
        "transaction_unsupported",
        "The payer does not accept this transaction",
    ),
    (
        ClearinghouseRequestChangedError,
        "request_changed",
        "The submission key was reused with a different claim",
    ),
    (ClearinghouseAccessDeniedError, "access_denied", "The account's key may not file claims"),
)
_TRANSIENT_FAILURES = (
    ClearinghouseInFlightError,
    ClearinghouseUnavailableError,
    ClearinghouseRateLimitedError,
)


@dataclass(frozen=True)
class SubmissionAccount:
    """The per-account values every 837P from this practice carries."""

    usage_indicator: Literal["T", "P"]
    tax_id: str = field(repr=False)
    submitter_identification: str
    receiver_name: str


@dataclass(frozen=True, slots=True)
class HeldClaim:
    """A claim this run held, and the little a queue needs to list it.

    Plain data rather than a callback. ``on_pending`` next door IS a callback
    because it has to fire before the vendor call, and only the caller knows
    the practice; a hold finishes the moment the state moves, so there is
    nothing to order and the caller can read this off the summary afterwards.

    Codes, a control number and the PAYER's name — an insurance company, not a
    person. Nothing here names a client.
    """

    claim_id: str
    control_number: str
    payer_name: str
    reasons: tuple[str, ...]


@dataclass
class SubmitSummary:
    submitted: int = 0
    reconciled: int = 0
    rejected: int = 0
    deferred: int = 0
    stalled: int = 0
    #: Claims this run moved to ``in_review`` instead of filing. Counted so a
    #: pass that files nothing because everything is waiting on a reviewer
    #: reads differently from a pass that had nothing to file.
    held: int = 0
    #: The same claims, for a caller that wants to put them on a list. Not a
    #: count, so it is skipped when this summary is folded into the pipeline's
    #: counters.
    held_claims: list[HeldClaim] = field(default_factory=list)


def mint_idempotency_key(claim: Claim) -> str:
    """One key per filing attempt: the control number, the frequency, a nonce."""
    return f"{claim.control_number}:{claim.frequency_code}:{uuid.uuid4()}"


def submit_pending(  # noqa: PLR0913 — the run's collaborators, keyword-only
    pipeline: ClaimPipeline,
    client: ClearinghouseClient,
    account: SubmissionAccount,
    *,
    payers: PayerRepository,
    practice_user_ids: Collection[str],
    commit: Callable[[], None],
    limit: int = MAX_SUBMISSIONS_PER_RUN,
    on_pending: Callable[[str], None] | None = None,
) -> SubmitSummary:
    """File the principal's ``validated`` claims, oldest first, at most ``limit``.

    ``commit`` makes the pending marker durable before each call; the
    session-owning caller passes its own commit. Claims with a marker
    already on them are reconciled, never re-minted.

    ``on_pending`` is called with the control number of each claim this run is
    about to hand to the vendor. It exists so the caller — which knows WHICH
    PRACTICE this run belongs to, and this worker deliberately does not — can
    record where the claim went, so an acknowledgement arriving later is routed
    by lookup instead of by asking every practice in turn (PABLO-ffw8).

    It fires BEFORE the vendor call, alongside the pending marker and for the
    same reason: the crash that loses an answer is exactly the crash after
    which a webhook arrives for a claim we would otherwise have no record of
    routing. Recording a control number we then fail to file costs one unused
    row and nothing else, which is the cheaper way to be wrong.

    It must not raise. The filing is not conditional on the bookkeeping.
    """
    summary = SubmitSummary()
    for claim in pipeline.claims.list_by_state(("validated",), limit=limit):
        if not owned_by_principal(pipeline, claim, practice_user_ids):
            continue
        # Asked here because here is where every filing path converges. A
        # claim held now has not been touched yet — no idempotency key, no
        # pending marker, nothing recorded with the vendor — so the hold is
        # free to undo, which is what makes `approve` a plain return to
        # `validated` rather than an unwind.
        held = _hold_if_needed(pipeline, claim, payers=payers, summary=summary)
        if held:
            continue
        if on_pending is not None:
            on_pending(claim.control_number)
        if claim.submission_pending_at is not None:
            _reconcile(
                pipeline, client, account, claim, payers=payers, commit=commit, summary=summary
            )
            continue
        key = mint_idempotency_key(claim)
        pending_at = pipeline.now()
        if not pipeline.claims.mark_pending(claim.id, key=key, at=pending_at):
            # Another pass marked it after our scan; that pass files it.
            logger.info(
                "claim_submit_skipped_marked_elsewhere control_number=%s", claim.control_number
            )
            continue
        commit()
        marked = claim.model_copy(
            update={"submission_idempotency_key": key, "submission_pending_at": pending_at}
        )
        _attempt(
            pipeline, client, account, marked, key, payers=payers, commit=commit, summary=summary
        )
    return summary


def _hold_if_needed(
    pipeline: ClaimPipeline,
    claim: Claim,
    *,
    payers: PayerRepository,
    summary: SubmitSummary,
) -> bool:
    """Move the claim to ``in_review`` if anything says a person should read it.

    ``True`` when it was held and this run should leave it alone.

    Off unless the deployment asked for it, and read per call rather than
    cached so turning it off releases the next pass rather than needing a
    restart. A deployment that switches it off does NOT have its already-held
    claims released — those are somebody's decision to make, not a setting's.
    """
    if not get_settings().hold_first_claim_to_payer:
        return False
    reasons = reasons_to_hold(
        claim,
        payers.get(claim.payer_id),
        claims=pipeline.claims,
        hold_first_claim=True,
    )
    if not reasons:
        return False
    move(
        pipeline,
        claim,
        "hold_for_review",
        kind="held_for_review",
        # Codes and the payer's name only. A held claim's receipt is read by
        # whoever picks it up, and the reason it is held is about the PAYER,
        # never about the client — so nothing patient-shaped belongs here.
        detail={"reasons": [r.code for r in reasons], "payer": reasons[0].payer_name},
    )
    summary.held += 1
    summary.held_claims.append(
        HeldClaim(
            claim_id=claim.id,
            control_number=claim.control_number,
            payer_name=reasons[0].payer_name,
            reasons=tuple(reason.code for reason in reasons),
        )
    )
    logger.info(
        "claim_held_for_review control_number=%s reasons=%s",
        claim.control_number,
        ",".join(reason.code for reason in reasons),
    )
    return True


def _reconcile(  # noqa: PLR0913 — keyword-only collaborators
    pipeline: ClaimPipeline,
    client: ClearinghouseClient,
    account: SubmissionAccount,
    claim: Claim,
    *,
    payers: PayerRepository,
    commit: Callable[[], None],
    summary: SubmitSummary,
) -> None:
    """A claim whose previous attempt never got its answer written down."""
    pending_at, key = claim.submission_pending_at, claim.submission_idempotency_key
    if pending_at is None or key is None:
        msg = f"claim {claim.control_number} has no pending attempt to reconcile"
        raise ValueError(msg)
    # The caller's scan of `validated` claims left a transaction open, and the
    # feed read below walks up to five pages of vendor HTTP. That is the
    # longest external call in this module and the one most likely to outlive
    # `idle_in_transaction_session_timeout`, so the transaction ends first.
    commit()
    try:
        filed = _filed_in_feed(client, claim, since=pending_at - _FEED_LOOKBACK)
    except ClearinghouseError as exc:
        logger.info(
            "claim_reconcile_deferred control_number=%s %s",
            claim.control_number,
            describe_error(exc),
        )
        summary.deferred += 1
        return
    if filed is not None:
        vendor_claim_ids = filed.identifier_values(_VENDOR_CLAIM_ID_ELEMENT)
        move(
            pipeline,
            claim,
            "submit",
            kind="submitted",
            detail={
                "reconciled": True,
                "correlation_id": vendor_claim_ids[0] if vendor_claim_ids else None,
            },
            vendor_transaction_id=filed.transactionId,
            updates={
                "submission_pending_at": None,
                "vendor_claim_id": vendor_claim_ids[0] if vendor_claim_ids else None,
            },
        )
        logger.info("claim_reconciled_from_feed control_number=%s", claim.control_number)
        summary.reconciled += 1
        return
    _attempt(pipeline, client, account, claim, key, payers=payers, commit=commit, summary=summary)


def _filed_in_feed(
    client: ClearinghouseClient, claim: Claim, *, since: datetime
) -> TransactionDocument | None:
    """The outbound 837 for ``claim`` processed since ``since``, if the vendor has one."""
    wanted = claim.control_number.upper()
    page_token: str | None = None
    for _ in range(_FEED_MAX_PAGES):
        page = client.list_transactions(start=since, page_token=page_token)
        for document in page.items:
            if document.direction != "OUTBOUND":
                continue
            if document.transaction_set != _CLAIM_TRANSACTION_SET:
                continue
            if wanted in {v.upper() for v in document.identifier_values(_CONTROL_NUMBER_ELEMENT)}:
                return document
        if not page.nextPageToken or not page.items:
            break
        page_token = page.nextPageToken
    return None


def _request_for(
    pipeline: ClaimPipeline, claim: Claim, account: SubmissionAccount, payers: PayerRepository
) -> ClaimSubmissionRequest:
    payer = payers.get(claim.payer_id)
    if payer is None:
        raise ClaimMappingError(["payer"])
    payer_claim_number = claim.payer_claim_number
    if payer_claim_number is None and claim.parent_claim_id is not None:
        parent = pipeline.claims.get(claim.parent_claim_id)
        payer_claim_number = parent.payer_claim_number if parent is not None else None
    return to_submission_request(
        claim,
        trading_partner_service_id=payer.clearinghouse_payer_id or payer.payer_id,
        usage_indicator=account.usage_indicator,
        tax_id=account.tax_id,
        submitter_identification=account.submitter_identification,
        receiver_name=account.receiver_name,
        payer_claim_number=payer_claim_number,
    )


def _attempt(  # noqa: PLR0913 — keyword-only collaborators
    pipeline: ClaimPipeline,
    client: ClearinghouseClient,
    account: SubmissionAccount,
    claim: Claim,
    key: str,
    *,
    payers: PayerRepository,
    commit: Callable[[], None],
    summary: SubmitSummary,
) -> None:
    """One submission call under ``key``; the claim moves on the answer."""
    try:
        request = _request_for(pipeline, claim, account, payers)
    except ClaimMappingError as exc:
        stall(pipeline, claim, code="claim_incomplete", description=str(exc), filing_refused=True)
        summary.stalled += 1
        return

    # Building the request read the payer and possibly the parent claim, which
    # opened a transaction. End it before the vendor call: the engine sets
    # `idle_in_transaction_session_timeout` (30s by default) precisely to catch
    # a transaction held across a slow external call, so holding one here is
    # how a submission turns into `SSL connection has been closed
    # unexpectedly` on the next statement — reported as a database fault when
    # the cause is the clearinghouse taking its time.
    #
    # Committing rather than rolling back: both end the transaction, commit is
    # what the rest of this module does, and there is nothing pending to
    # discard — the idempotency marker was already committed by the caller
    # before we got here, deliberately (see the module docstring).
    commit()

    try:
        result = client.submit_claim(request, idempotency_key=key)
    except _TRANSIENT_FAILURES as exc:
        logger.info(
            "claim_submit_deferred control_number=%s %s",
            claim.control_number,
            describe_error(exc),
        )
        summary.deferred += 1
        return
    except ClearinghouseError as exc:
        code, description = _refusal(exc)
        # Our refusal code says what the practice must do; the vendor's says
        # which of the several answers behind one of our classes this was.
        logger.warning(
            "claim_submit_refused control_number=%s code=%s %s",
            claim.control_number,
            code,
            describe_error(exc),
        )
        stall(pipeline, claim, code=code, description=description, filing_refused=True)
        summary.stalled += 1
        return

    reference = result.claimReference
    if result.status == "SUCCESS":
        move(
            pipeline,
            claim,
            "submit",
            kind="submitted",
            detail={
                "reconciled": False,
                "correlation_id": reference.correlationId if reference else None,
                "trace_id": result.meta.traceId,
            },
            updates={
                "submission_pending_at": None,
                "submission_findings": [],
                "vendor_claim_id": reference.correlationId if reference else None,
            },
        )
        summary.submitted += 1
        return

    findings = [
        SubmissionFinding(
            source="edit",
            code=error.code,
            description=error.description,
            followup_action=error.followupAction,
        )
        for error in result.errors
    ]
    reject(pipeline, claim, findings)
    logger.info(
        "claim_submit_rejected control_number=%s edit_codes=%s",
        claim.control_number,
        sorted({f.code for f in findings}),
    )
    summary.rejected += 1


def _refusal(exc: ClearinghouseError) -> tuple[str, str]:
    for kind, code, description in _PERMANENT_REFUSALS:
        if isinstance(exc, kind):
            return code, description
    return "clearinghouse_refused", "The clearinghouse refused the submission"
