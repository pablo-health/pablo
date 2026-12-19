# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which payer each refresh check goes to, and what a run learns about payers.

A carve-out's administrator is found from the 271 or by name; a payer's
profile changes how the run asks, and a finished pass adds to it.

Keyed by the payer id a check is sent to, so an administrator's answers build
the administrator's profile. Nothing here logs or keeps a client field.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..db.eligibility_refresh_models import EligibilityRefreshItemRow, EligibilityRefreshRunRow
from ..db.models import PatientCoverageRow
from ..models.eligibility import EligibilitySummary
from .clearinghouse import (
    ClearinghouseError,
    ClearinghouseRateLimitedError,
    ClearinghouseUnavailableError,
    describe_error,
)
from .eligibility import routing_payer_id
from .eligibility_refresh_plan import is_thin
from .payer_profiles import (
    count_answer,
    count_follow_up,
    known_carveout,
    lead_service_type,
    skipped_follow_ups,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from sqlalchemy.orm import Session

    from ..db.eligibility_refresh_models import EligibilityRefreshPassRow
    from ..models.eligibility_wire import EligibilityResponse
    from .eligibility import EligibilityDeps
    from .eligibility_refresh_plan import PassState
    from .payer_profiles import PayerProfile, PayerProfileProvider


logger = logging.getLogger(__name__)

_PAYER_ID_QUALIFIER = "PI"
_PRIMARY = "primary"
_FOLLOW_UP = "service_type"
_CARVEOUT = "carveout"


def card_payer_ids(session: Session, deps: EligibilityDeps, run_id: str) -> dict[str, str]:
    """Item id -> the payer id on the client's card, for items whose payer has one."""
    payers = {p.id: p for p in deps.payers.list()}
    found: dict[str, str] = {}
    for item_id, payer_row_id in session.execute(
        select(EligibilityRefreshItemRow.id, PatientCoverageRow.payer_id)
        .join(PatientCoverageRow, PatientCoverageRow.id == EligibilityRefreshItemRow.coverage_id)
        .where(EligibilityRefreshItemRow.run_id == run_id)
    ):
        payer = payers.get(str(payer_row_id))
        payer_id = routing_payer_id(payer) if payer else None
        if payer_id:
            found[str(item_id)] = payer_id
    return found


def sent_to(item: EligibilityRefreshItemRow, card: dict[str, str]) -> str | None:
    """The payer id a check for ``item`` goes to: its administrator's, else its card's."""
    return item.carveout_payer_id or card.get(item.id)


def fall_back_to_card(pass_kind: str, item: EligibilityRefreshItemRow, *, answered: bool) -> bool:
    """A known carve-out the administrator did not answer waits for its card's payer instead.

    So a direct route saves checks but never fails a client, and the card payer's
    answer keeps the profile measured. Returns whether the route was dropped.
    """
    if pass_kind != _CARVEOUT or item.status != "pending" or answered:
        return False
    item.carveout_name = item.carveout_payer_id = item.carveout_member_id = None
    return True


def _last_carveouts(session: Session, run_id: str, coverage_ids: Iterable[str]) -> dict[str, str]:
    """Coverage id -> the administrator's payer id its last answer, in an earlier run, named."""
    rows = session.execute(
        select(EligibilityRefreshItemRow.coverage_id, EligibilityRefreshItemRow.carveout_payer_id)
        .join(
            EligibilityRefreshRunRow,
            EligibilityRefreshRunRow.id == EligibilityRefreshItemRow.run_id,
        )
        .where(
            EligibilityRefreshItemRow.run_id != run_id,
            EligibilityRefreshItemRow.status == "done",
            EligibilityRefreshItemRow.coverage_id.in_(list(coverage_ids)),
        )
        .order_by(EligibilityRefreshRunRow.started_at.desc())
    )
    last: dict[str, str | None] = {}
    for coverage_id, payer_id in rows:
        last.setdefault(str(coverage_id), payer_id)
    return {c: p for c, p in last.items() if p}


def route_known_carveouts(
    session: Session,
    items: Iterable[EligibilityRefreshItemRow],
    card: dict[str, str],
    profiles: PayerProfileProvider,
) -> None:
    """Send a client straight to the administrator their payer is known to carve out to.

    Only when the client's own last answer, on the same coverage, named that
    administrator: other practices' counts can stop a route, never start one.
    """
    pending = [i for i in items if i.status == "pending" and i.id in card]
    if not pending:
        return
    learned = profiles.read({card[i.id] for i in pending})
    last = _last_carveouts(session, pending[0].run_id, {i.coverage_id for i in pending})
    for item in pending:
        carveout = known_carveout(learned.get(card[item.id]))
        if carveout is not None and carveout.administrator_payer_id == last.get(item.coverage_id):
            item.carveout_name = carveout.administrator
            item.carveout_payer_id = carveout.administrator_payer_id


def _may_follow_up(item: EligibilityRefreshItemRow, followed: frozenset[str]) -> bool:
    """Whether a follow-up could still ask about ``item``: thin, or already following up."""
    if item.status != "done" or not item.summary:
        return False
    summary = EligibilitySummary.model_validate(item.summary)
    if summary.carveout_administrator is not None and item.carveout_payer_id is None:
        return False
    return is_thin(summary) or item.id in followed


def hints(
    items: Iterable[EligibilityRefreshItemRow],
    card: dict[str, str],
    profiles: PayerProfileProvider,
    passes: Iterable[PassState] = (),
) -> dict[str, tuple[str, frozenset[str]]]:
    """Item id -> (service type to lead with, follow-ups to skip), from its payer's profile.

    Per payer, the first client a follow-up could ask skips nothing, so each run
    still tests a skip, and one that starts finding benefits lifts.
    """
    items = list(items)
    followed = frozenset().union(*(p.item_ids for p in passes if p.kind == "service_type"))
    payer_of = {i.id: sent_to(i, card) for i in items}
    learned = profiles.read({p for p in payer_of.values() if p})
    tester: dict[str, str] = {}
    for item in sorted(items, key=lambda i: i.id):
        payer_id = payer_of[item.id]
        if payer_id and _may_follow_up(item, followed):
            tester.setdefault(payer_id, item.id)
    out: dict[str, tuple[str, frozenset[str]]] = {}
    for item_id, payer_id in payer_of.items():
        profile = learned.get(payer_id) if payer_id else None
        tested = payer_id is not None and tester.get(payer_id) == item_id
        out[item_id] = (
            lead_service_type(profile),
            frozenset() if tested else skipped_follow_ups(profile),
        )
    return out


def count_pass_end(
    deltas: dict[str, PayerProfile],
    pass_row: EligibilityRefreshPassRow,
    items: Iterable[EligibilityRefreshItemRow],
    card: dict[str, str],
) -> None:
    """What a finished pass teaches.

    Which administrator a first check named, and whether a follow-up found anything.
    """
    found_by_payer: dict[str, bool] = {}
    for item in items:
        # A first check went to the card's payer; its answer may since have named an administrator.
        primary = pass_row.pass_kind == _PRIMARY
        payer_id = card.get(item.id) if primary else sent_to(item, card)
        if payer_id is None:
            continue
        if pass_row.pass_kind in (_PRIMARY, "recheck") and item.status == "done":
            summary = EligibilitySummary.model_validate(item.summary) if item.summary else None
            named = summary.carveout_administrator if summary else None
            count_answer(
                deltas,
                payer_id,
                named.name if named else None,
                item.carveout_payer_id if named else None,
            )
        found = item.answered_by_pass_id == pass_row.id
        found_by_payer[payer_id] = found_by_payer.get(payer_id, False) or found
    if pass_row.pass_kind == _FOLLOW_UP:
        for payer_id, found in found_by_payer.items():
            count_follow_up(deltas, payer_id, pass_row.service_type, found=found)


def administrator_member_id(response: EligibilityResponse, name: str) -> str | None:
    """The client's member id with the administrator, when the 271 gave one."""
    for line in response.benefitsInformation:
        for entity in [*line.benefitsRelatedEntities, line.benefitsRelatedEntity]:
            if (
                entity is not None
                and entity.entityName == name
                and entity.entityIdentification != _PAYER_ID_QUALIFIER
                and entity.entityIdentificationValue
            ):
                return entity.entityIdentificationValue
    return None


def resolve_carveout_payers(
    deps: EligibilityDeps,
    items: dict[str, EligibilityRefreshItemRow],
    commit: Callable[[], None],
) -> None:
    """Find the administrator's payer id by name, for carve-outs the 271 gave no id for.

    ``commit`` ends the step's transaction before the searches.
    """
    assert deps.client is not None  # noqa: S101 — _require_can_ask ran first
    wanting = [
        (item, name)
        for item in items.values()
        if (name := item.carveout_name) is not None
        and item.carveout_payer_id is None
        and item.status == "done"
    ]
    names = list(dict.fromkeys(name for _, name in wanting))
    if not names:
        return
    commit()
    found: dict[str, str | None] = {}
    for name in names:
        try:
            hits = deps.client.search_payers(name)
        except (ClearinghouseUnavailableError, ClearinghouseRateLimitedError):
            raise
        except ClearinghouseError as exc:
            # The administrator was not found: reported like a carve-out with no payer listed.
            logger.warning("eligibility_refresh_payer_search_failed %s", describe_error(exc))
            hits = []
        found[name] = next(
            (
                hit.primaryPayerId
                for hit in hits
                if hit.transactionSupport.get("eligibilityCheck") != "NOT_SUPPORTED"
            ),
            None,
        )
    for item, name in wanting:
        item.carveout_payer_id = found[name]
