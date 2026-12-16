# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What a refused intake signature answers: a status and a sentence the signer can act on."""

from __future__ import annotations

from ..api_errors import APIError, ConflictError, NotFoundError, UnprocessableEntityError
from ..services.patient_intake_signature_service import (
    AlreadySignedError,
    AssignmentClosedError,
    NotAffirmedError,
    NotASignableItemError,
    SignerRoleNotAskedError,
    StaleDocumentVersionError,
    TypedNameError,
    UnsignableDocumentError,
)

#: What each refused signature answers, with a sentence the signer can act on.
_REFUSALS: dict[type[Exception], tuple[type[APIError], str]] = {
    NotASignableItemError: (NotFoundError, "Document not found"),
    NotAffirmedError: (UnprocessableEntityError, "Tick the box to confirm this is your signature."),
    TypedNameError: (UnprocessableEntityError, "Type your name to sign this."),
    SignerRoleNotAskedError: (
        UnprocessableEntityError,
        "This document does not ask for that signature.",
    ),
    AlreadySignedError: (ConflictError, "This has already been signed."),
    StaleDocumentVersionError: (
        ConflictError,
        "There is a newer version of this document to read and sign.",
    ),
    # A form published pointing at a draft, a missing version, or text whose digest no longer
    # matches: nothing the patient can fix, so it says who can.
    UnsignableDocumentError: (
        ConflictError,
        "This document isn't ready to sign. Your practice can sort this out.",
    ),
}

#: Everything the signature service refuses with.
SIGNING_REFUSALS: tuple[type[Exception], ...] = (*_REFUSALS, AssignmentClosedError)


def signing_refused(exc: Exception, assignment_id: str, item_id: str) -> Exception:
    """The API error for a refused signature."""
    if isinstance(exc, AssignmentClosedError):
        return ConflictError(
            "This form is no longer open for changes.", {"assignment_id": assignment_id}
        )
    kind, message = _REFUSALS[type(exc)]
    return kind(message, {"item_id": item_id})
