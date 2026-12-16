# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Eligibility on the stand-in clearinghouse: payer search, real-time and batch checks.

Mounted by ``fake_clearinghouse.py``. Every answer is a recorded 271 from the
fixtures, or one with only fields it already carries changed, chosen by the
check's member id: :data:`SCENARIOS` maps a prefix to an answer, longest
prefix first, so a test may append a per-run tag. An id matching no prefix
answers active. The payer echoes the subscriber that was sent, except where
a scenario says the payer has them differently.

A batch takes two status reads to settle: the first answers ``IN_PROGRESS``
and the second ``COMPLETED``; results are served once it has settled.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

#: Vendor API version prefixes for the hosts this module answers for.
PAYERS = "/2024-04-01"
HEALTHCARE = "/2024-04-01"
MANAGER = "/2024-04-01"

#: The behavioral administrator a CARVEOUT 271 names, and its payer id.
ADMINISTRATOR = "EXAMPLE BEHAVIORAL HEALTH"
ADMINISTRATOR_PAYER_ID = "EXBH1"
#: The administrator a CARVEOUTNOADMIN 271 names, which payer search does not list.
UNLISTED_ADMINISTRATOR = "UNLISTED BEHAVIORAL HEALTH"
#: Status reads before a batch settles: one in progress, then complete.
_READS_TO_SETTLE = 2

_ACTIVE = "eligibility_271_active.json"
_PLAN_ON_THE_PAYERS_SIDE = "Silver Plan PPO"


def _carveout(load: Callable[[str], Any], name: str, member_id: str | None) -> dict[str, Any]:
    """The carve-out 271 naming ``name`` with no payer id, and the client's id there if given."""
    body = load("eligibility_271_carveout_behavioral.json")
    for line in body["benefitsInformation"]:
        if line["code"] != "U":
            continue
        line.pop("benefitsRelatedEntity", None)
        for entity in line.get("benefitsRelatedEntities", []):
            entity["entityName"] = name
            entity.pop("entityIdentification", None)
            entity.pop("entityIdentificationValue", None)
            if member_id:
                entity["entityIdentification"] = "MI"
                entity["entityIdentificationValue"] = member_id
    return body


#: The copay the ACTIVECOPAY client's plan charges per mental health visit.
COPAY_DOLLARS = "15"


def _active_copay(load: Callable[[str], Any], _member_id: str) -> dict[str, Any]:
    """The active 271, with its in-network per-visit $15 copay also scoped to MH.

    The recording prints that copay for other service types only, which the
    summary rightly never reads, so without this no copay would reach a report.
    """
    body = load(_ACTIVE)
    for line in body["benefitsInformation"]:
        if (
            line["code"] == "B"
            and line.get("benefitAmount") == COPAY_DOLLARS
            and line.get("inPlanNetworkIndicatorCode") == "Y"
        ):
            line["serviceTypeCodes"] = [*line["serviceTypeCodes"], "MH"]
            line["serviceTypes"] = [*line.get("serviceTypes", []), "Mental Health"]
            break
    return body


def _thin(load: Callable[[str], Any], _member_id: str) -> dict[str, Any]:
    body = load(_ACTIVE)
    body["benefitsInformation"] = [
        b for b in body["benefitsInformation"] if b["code"] not in ("A", "B", "C")
    ]
    return body


def _plan_changed(load: Callable[[str], Any], _member_id: str) -> dict[str, Any]:
    """The active 271 for another plan, keeping the recording's own member id."""
    body = load(_ACTIVE)
    for status in body["planStatus"]:
        status["planDetails"] = _PLAN_ON_THE_PAYERS_SIDE
    for line in body["benefitsInformation"]:
        if "planCoverage" in line:
            line["planCoverage"] = _PLAN_ON_THE_PAYERS_SIDE
    return body


def _prior_auth(load: Callable[[str], Any], _member_id: str) -> dict[str, Any]:
    body = load(_ACTIVE)
    for line in body["benefitsInformation"]:
        if "MH" in line.get("serviceTypeCodes", []):
            line["authOrCertIndicator"] = "Y"
    return body


#: Member id prefix → (what the payer answers, the 271 it answers with).
#: The one list the batch proof names.
SCENARIOS: dict[str, tuple[str, Callable[[Callable[[str], Any], str], dict[str, Any]]]] = {
    "ACTIVECOPAY": ("active, with a $15 mental health copay", _active_copay),
    "INACTIVE": ("coverage ended", lambda load, _m: load("eligibility_271_inactive.json")),
    "PLANCHANGED": ("active, but the payer's member id and plan differ", _plan_changed),
    "AAA72": (
        "the payer refused the check: invalid member id",
        lambda load, _m: load("eligibility_271_aaa_invalid_member_id.json"),
    ),
    "CARVEOUT": (
        "behavioral benefits with an administrator payer search finds; its pass answers",
        lambda load, m: _carveout(load, ADMINISTRATOR, f"BH{m}"),
    ),
    "CARVEOUTNOADMIN": (
        "behavioral benefits with an administrator payer search does not find",
        lambda load, _m: _carveout(load, UNLISTED_ADMINISTRATOR, None),
    ),
    "THINMH": ("active with no copay, coinsurance or deductible until the A6 pass", _thin),
    "PRIORAUTH": ("active, with prior authorization on the mental health line", _prior_auth),
}


def scenario_for(member_id: str) -> str | None:
    """The longest prefix in :data:`SCENARIOS` the member id starts with."""
    hits = [p for p in SCENARIOS if member_id.startswith(p)]
    return max(hits, key=len) if hits else None


def answer_271(load: Callable[[str], Any], check: dict[str, Any]) -> dict[str, Any]:
    """The 271 the payer gives one check, in the real-time response's shape."""
    subscriber = check.get("subscriber") or {}
    member_id = str(subscriber.get("memberId") or "")
    service_type = ((check.get("encounter") or {}).get("serviceTypeCodes") or ["30"])[0]
    scenario = scenario_for(member_id)
    to_administrator = check.get("tradingPartnerServiceId") == ADMINISTRATOR_PAYER_ID
    if scenario is None or to_administrator or (scenario == "THINMH" and service_type == "A6"):
        body = load(_ACTIVE)
    else:
        body = SCENARIOS[scenario][1](load, member_id)
    returned = body.setdefault("subscriber", {})
    for field in ("firstName", "lastName", "dateOfBirth"):
        if subscriber.get(field):
            returned[field] = subscriber[field]
    if scenario != "PLANCHANGED" or to_administrator:
        returned["memberId"] = member_id
    body["tradingPartnerServiceId"] = check.get("tradingPartnerServiceId")
    body["id"] = f"ec_{uuid.uuid4()}"
    return body


class _Batches:
    def __init__(self) -> None:
        #: batch id → {"name", "submittedAt", "items": [poll item], "reads": int}
        self.batches: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        self.batches.clear()


batches = _Batches()


def _refused(message: str, path: str) -> JSONResponse:
    """The vendor's 400 for a batch it refuses whole."""
    return JSONResponse(
        {"message": message, "fieldList": [{"message": message, "path": path}]}, status_code=400
    )


def eligibility_router(
    record: Callable[[Request], Awaitable[Any]], load: Callable[[str], Any]
) -> APIRouter:
    """The eligibility routes, logging each request through the main fake's ``record``."""
    router = APIRouter()

    @router.get(f"{PAYERS}/payers/search")
    async def search_payers(request: Request) -> Any:
        await record(request)
        query = request.query_params.get("query", "").upper()
        if query == UNLISTED_ADMINISTRATOR:
            return {"items": []}
        body = load("payer_search_test_payer.json")
        if query == ADMINISTRATOR:
            body["items"] = body["items"][:1]
            payer = body["items"][0]["payer"]
            payer["displayName"], payer["primaryPayerId"] = ADMINISTRATOR, ADMINISTRATOR_PAYER_ID
        return body

    @router.post(f"{HEALTHCARE}/change/medicalnetwork/eligibility/v3")
    async def check_eligibility(request: Request) -> Any:
        body = await record(request)
        if not isinstance(body, dict) or not body.get("subscriber", {}).get("memberId"):
            return JSONResponse(
                {"code": "INVALID_REQUEST_BODY", "message": "subscriber.memberId is required"},
                status_code=400,
            )
        return answer_271(load, body)

    @router.post(f"{MANAGER}/eligibility-manager/batch-eligibility")
    async def submit_batch(request: Request) -> Any:
        body = await record(request)
        items = body.get("items") if isinstance(body, dict) else None
        if not isinstance(items, list) or not items:
            return _refused("items is required", "items")
        seen: set[str] = set()
        for n, item in enumerate(items):
            ident = str(item.get("submitterTransactionIdentifier") or "")
            if not ident or ident in seen:
                return _refused("unique id required", f"items.{n}.submitterTransactionIdentifier")
            if not (item.get("subscriber") or {}).get("memberId"):
                return _refused("memberId is required", f"items.{n}.subscriber.memberId")
            seen.add(ident)
        envelope = load("eligibility_batch_submit_envelope_doc.json")
        batch_id = str(uuid.uuid4())
        envelope["batchId"] = batch_id
        envelope["submittedAt"] = datetime.now(UTC).isoformat()
        template = load("eligibility_batch_poll_envelope_doc.json")["items"][0]
        batches.batches[batch_id] = {
            "name": body.get("name") or batch_id,
            "submittedAt": envelope["submittedAt"],
            "reads": 0,
            "items": [
                answer_271(load, item)
                | template
                | {
                    "batchId": batch_id,
                    "submitterTransactionIdentifier": item["submitterTransactionIdentifier"],
                }
                for item in items
            ],
        }
        return envelope

    @router.get(f"{MANAGER}/eligibility-manager/batch/{{batch_id}}")
    async def batch_status(batch_id: str, request: Request) -> Any:
        await record(request)
        batch = batches.batches.get(batch_id)
        if batch is None:
            return JSONResponse({"message": "batch not found"}, status_code=404)
        batch["reads"] += 1
        done = batch["reads"] >= _READS_TO_SETTLE
        total = len(batch["items"])
        status = load("eligibility_batch_status_envelope_doc.json")
        status.update(
            id=batch_id,
            name=batch["name"],
            status="COMPLETED" if done else "IN_PROGRESS",
            totalCount=total,
            successCount=total if done else 0,
            inProgressCount=0 if done else total,
            validatedCount=total,
            createdAt=batch["submittedAt"],
            updatedAt=datetime.now(UTC).isoformat(),
        )
        return status

    @router.get(f"{MANAGER}/eligibility-manager/polling/batch-eligibility")
    async def poll_batch(request: Request) -> Any:
        await record(request)
        params = request.query_params
        batch = batches.batches.get(params.get("batchId", ""))
        settled = batch["items"] if batch and batch["reads"] >= _READS_TO_SETTLE else []
        start = int(params.get("pageToken") or 0)
        size = int(params.get("pageSize") or 10)
        page: dict[str, Any] = {"items": copy.deepcopy(settled[start : start + size])}
        if start + size < len(settled):
            page["nextPageToken"] = str(start + size)
        return page

    return router
