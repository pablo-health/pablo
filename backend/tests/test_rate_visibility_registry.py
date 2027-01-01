# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every route that answers with a client's amounts applies VIEW_RATES, or says why not.

A route is found by its response model carrying a ``*_cents`` field, plus the
document routes listed in ``RATE_CHECKED`` whose PDF or CSV carries amounts. A new
one fails here until it is placed in one of the two tables below. The role
behaviour itself is tested on Postgres in
``tests_integration/api/test_rate_visibility_routes.py``.
"""

from __future__ import annotations

import inspect
import typing

from app.main import app
from app.route_introspection import iter_api_routes
from pydantic import BaseModel

if typing.TYPE_CHECKING:
    from collections.abc import Callable

#: Each applies the check: 403 per client, the client left out or its rate blanked on a list.
RATE_CHECKED: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/patients"),
        ("GET", "/api/patients/{patient_id}"),
        ("PATCH", "/api/patients/{patient_id}"),
        ("POST", "/api/patients/{patient_id}/restore"),
        ("POST", "/api/patients/{patient_id}/close-chart"),
        ("POST", "/api/patients/{patient_id}/reopen-chart"),
        ("PUT", "/api/patients/{patient_id}/allergies"),
        ("GET", "/api/patients/{patient_id}/charge-amount"),
        ("GET", "/api/patients/{patient_id}/charges"),
        ("GET", "/api/patients/{patient_id}/balance"),
        ("GET", "/api/patients/{patient_id}/superbill"),
        ("GET", "/api/patients/{patient_id}/statement"),
        ("GET", "/api/patients/{patient_id}/good-faith-estimates"),
        ("POST", "/api/patients/{patient_id}/good-faith-estimates"),
        ("GET", "/api/patients/{patient_id}/good-faith-estimates/{estimate_id}"),
        ("PATCH", "/api/patients/{patient_id}/good-faith-estimates/{estimate_id}"),
        ("POST", "/api/patients/{patient_id}/good-faith-estimates/{estimate_id}/issue"),
        ("POST", "/api/patients/{patient_id}/good-faith-estimates/{estimate_id}/void"),
        ("GET", "/api/patients/{patient_id}/good-faith-estimates/{estimate_id}/pdf"),
        ("GET", "/api/good-faith-estimates/drafts"),
        ("GET", "/api/billing/unbilled-sessions"),
        ("GET", "/api/billing/balances"),
        ("GET", "/api/billing/report"),
        ("GET", "/api/billing/reports/balance-adjustments"),
        ("GET", "/api/billing/export"),
        # The claim routes: a claim is shown by ``claim_access.ClaimAccess``.
        ("POST", "/api/claims/{claim_id}/status"),
        ("POST", "/api/claims/from-session/{appointment_id}"),
        ("GET", "/api/claims"),
        ("GET", "/api/claims/holds"),
        ("POST", "/api/claims/holds/{hold_id}/acknowledge"),
        ("POST", "/api/claims/holds/{hold_id}/resolve"),
        ("GET", "/api/claims/{claim_id}"),
        ("POST", "/api/claims/{claim_id}/validate"),
        ("POST", "/api/claims/{claim_id}/correct"),
        ("POST", "/api/claims/{claim_id}/void"),
        ("GET", "/api/patients/{patient_id}/claims"),
        # No response model, so only this list names them: a CSV, a PDF, the chart archive.
        ("GET", "/api/claims/export.csv"),
        ("GET", "/api/claims/{claim_id}/cms1500.pdf"),
        ("GET", "/api/patients/{patient_id}/export"),
    }
)

_OWN_ENTRY = "the caller's own ledger entry; a covering clinician takes payments"
_PAYER_TERMS = "copay and deductible are the payer's terms, open to every clinician on the client"

#: Amounts that are not the client's rate, or that the caller wrote themselves.
NOT_A_RATE: typing.Mapping[tuple[str, str], str] = {
    ("POST", "/api/patients"): "the clinician who adds a client is its primary",
    ("POST", "/api/patients/{patient_id}/charges"): _OWN_ENTRY,
    ("POST", "/api/patients/{patient_id}/charge-balance"): _OWN_ENTRY,
    ("POST", "/api/patients/{patient_id}/write-offs"): _OWN_ENTRY,
    ("POST", "/api/patients/{patient_id}/payments"): _OWN_ENTRY,
    ("GET", "/api/patients/{patient_id}/coverage"): _PAYER_TERMS,
    ("POST", "/api/patients/{patient_id}/coverage"): _PAYER_TERMS,
    ("PATCH", "/api/patients/{patient_id}/coverage"): _PAYER_TERMS,
    ("POST", "/api/patients/{patient_id}/coverage/verify"): _PAYER_TERMS,
    ("GET", "/api/eligibility/refresh-runs/{run_id}/report"): _PAYER_TERMS,
    ("GET", "/api/practice/billing-profile"): "a practice setting, no client's figure",
    ("PATCH", "/api/practice/billing-profile"): "a practice setting, no client's figure",
    ("GET", "/api/appointment-types"): "the practice's list fees, not one client's rate",
    ("POST", "/api/appointment-types"): "the practice's list fees, not one client's rate",
    ("PATCH", "/api/appointment-types/{appointment_type_id}"): "the practice's list fees",
    ("GET", "/api/practice/services"): "the practice's list fees, for its owner and admins",
    ("POST", "/api/practice/services"): "the practice's list fees, for its owner and admins",
    ("PATCH", "/api/practice/services"): "the practice's list fees, for its owner and admins",
    ("PUT", "/api/practice/services/clinicians"): "the practice's list fees",
    ("PUT", "/api/practice/services/when"): "the practice's list fees",
    ("GET", "/api/patient/good-faith-estimates"): "the client's own, in the portal",
    ("GET", "/api/patient/intake/assignments/{assignment_id}/items/{item_id}/estimate"): (
        "the client's own estimate, in their intake packet"
    ),
    (
        "POST",
        "/api/patient/intake/assignments/{assignment_id}/items/{item_id}/estimate/signature",
    ): ("the client's own estimate, in their intake packet"),
    ("POST", "/api/patient/good-faith-estimates/{estimate_id}/acknowledge"): "the client's own",
    ("GET", "/api/practice/summary"): "totals per clinician, for the owner and admins, who bill",
    ("POST", "/api/admin/tenant-export"): "every chart archive, for the owner and admins, who bill",
    **dict.fromkeys(
        [
            ("GET", "/api/groups"),
            ("POST", "/api/groups"),
            ("GET", "/api/groups/{group_id}"),
            ("PATCH", "/api/groups/{group_id}"),
            ("POST", "/api/groups/{group_id}/end"),
            ("POST", "/api/groups/{group_id}/members"),
            ("DELETE", "/api/groups/{group_id}/members/{patient_id}"),
        ],
        "the group's list fee, the same for every member, not one client's rate",
    ),
}

_MARKERS = (
    "ClinicianAction.VIEW_RATES",
    "rate_visible(",
    "_as_seen_by(",
    "ShownClaims",
    "sees_amounts(",
)


def _has_cents(tp: object, seen: set[type]) -> bool:
    if any(_has_cents(arg, seen) for arg in typing.get_args(tp)):
        return True
    if not (isinstance(tp, type) and issubclass(tp, BaseModel)) or tp in seen:
        return False
    seen.add(tp)
    return any(
        name.endswith("_cents") or _has_cents(field.annotation, seen)
        for name, field in tp.model_fields.items()
    )


def _routes() -> dict[tuple[str, str], Callable[..., object]]:
    return {
        (method, path): route.endpoint
        for path, route in iter_api_routes(app)
        for method in route.methods
    }


def _routes_with_amounts() -> set[tuple[str, str]]:
    return {
        (method, path)
        for path, route in iter_api_routes(app)
        for method in route.methods
        if _has_cents(route.response_model, set())
    }


def test_every_route_with_amounts_is_placed() -> None:
    placed = RATE_CHECKED | NOT_A_RATE.keys()
    assert sorted(_routes_with_amounts() - placed) == []


def test_every_placed_route_still_exists() -> None:
    routes = _routes()
    placed = RATE_CHECKED | NOT_A_RATE.keys()
    assert sorted(placed - routes.keys()) == []


def test_the_tables_do_not_overlap() -> None:
    assert not RATE_CHECKED & NOT_A_RATE.keys()


def test_every_checked_route_applies_the_rate_check() -> None:
    routes = _routes()
    unchecked = [
        key
        for key in sorted(RATE_CHECKED)
        if not any(marker in inspect.getsource(routes[key]) for marker in _MARKERS)
    ]
    assert unchecked == []
