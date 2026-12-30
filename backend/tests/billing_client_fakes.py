# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The billing read of a client, over a fake patient repository."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.billing_access import BillingClient

if TYPE_CHECKING:
    from collections.abc import Callable


def billing_reader_over(patients: Any, user_id: str) -> Callable[[str], BillingClient | None]:
    """What ``get_billing_client_reader`` gives a clinician: the clients they hold a grant on."""

    def read(patient_id: str) -> BillingClient | None:
        patient = patients.get(patient_id, user_id)
        if patient is None:
            return None
        return BillingClient(
            patient_id,
            getattr(patient, "first_name", ""),
            getattr(patient, "last_name", ""),
            getattr(patient, "rate_cents", None),
        )

    return read
