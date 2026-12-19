# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What eligibility refreshes learn about each payer, and the rules the next run takes from it.

A profile is payer-level counts only: never a member id, a name, a date of
birth, a client or a practice. The engine reaches profiles only through a
:class:`PayerProfileProvider`; :func:`payer_profile_provider` returns the one
installed with :func:`register_payer_profile_provider`, else the table in the
shared schema, so a deployment can supply profiles from elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db.payer_profile_models import EligibilityPayerProfileRow
from ..models.eligibility_refresh import CarveoutCount, PayerProfile, ServiceTypeCount
from .eligibility_refresh_plan import PRIMARY_SERVICE_TYPE, SERVICE_TYPES

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping
    from datetime import datetime

    from sqlalchemy.orm import Session

#: Answers a rule needs before it changes how a run asks.
MIN_EVIDENCE = 3
#: Share of answered checks that must name the administrator to route straight to it.
_CARVEOUT_SHARE = 0.9
#: Runs in a row a follow-up service type found nothing before it is skipped.
FOLLOW_UP_RUNS = 3
_RESPONSE_SAMPLES = 50


def merged(profile: PayerProfile, delta: PayerProfile) -> PayerProfile:
    """``profile`` with ``delta``'s counts added and its samples appended."""
    out = profile.model_copy(deep=True)
    out.answered += delta.answered
    out.responses += delta.responses
    for code, count in delta.service_types.items():
        mine = out.service_types.setdefault(code, ServiceTypeCount())
        mine.checks += count.checks
        mine.answered += count.answered
    for new in delta.carveouts:
        _carveout(out, new.administrator, new.administrator_payer_id).count += new.count
    for key, n in delta.pass_checks.items():
        out.pass_checks[key] = out.pass_checks.get(key, 0) + n
    for key, n in delta.reject_codes.items():
        out.reject_codes[key] = out.reject_codes.get(key, 0) + n
    for key, found in delta.follow_ups.items():
        out.follow_ups[key] = [*out.follow_ups.get(key, []), *found][-FOLLOW_UP_RUNS:]
    out.response_seconds = [*out.response_seconds, *delta.response_seconds][-_RESPONSE_SAMPLES:]
    return out


def _carveout(profile: PayerProfile, name: str, payer_id: str | None) -> CarveoutCount:
    for entry in profile.carveouts:
        if (entry.administrator, entry.administrator_payer_id) == (name, payer_id):
            return entry
    entry = CarveoutCount(administrator=name, administrator_payer_id=payer_id)
    profile.carveouts.append(entry)
    return entry


# ---------------------------------------------------------------------------
# Counting a run as it goes. ``deltas`` is payer id -> the counts not yet recorded.
# ---------------------------------------------------------------------------


def _delta(deltas: dict[str, PayerProfile], payer_id: str) -> PayerProfile:
    return deltas.setdefault(payer_id, PayerProfile(payer_id=payer_id))


def count_check(  # noqa: PLR0913 — one check's payer-level facts
    deltas: dict[str, PayerProfile],
    payer_id: str,
    pass_kind: str,
    service_type: str,
    *,
    responded: bool,
    found: bool,
    reject_codes: Collection[str],
    seconds: int | None,
) -> None:
    """One check came back (or never will): what it was asked as, and what it found.

    ``responded``: the payer answered it without a rejection, whatever it found.
    """
    delta = _delta(deltas, payer_id)
    delta.responses += int(responded)
    count = delta.service_types.setdefault(service_type, ServiceTypeCount())
    count.checks += 1
    count.answered += int(found)
    delta.pass_checks[pass_kind] = delta.pass_checks.get(pass_kind, 0) + 1
    for code in reject_codes:
        delta.reject_codes[code] = delta.reject_codes.get(code, 0) + 1
    if seconds is not None:
        delta.response_seconds.append(seconds)


def count_answer(
    deltas: dict[str, PayerProfile],
    payer_id: str,
    administrator: str | None,
    administrator_payer_id: str | None,
) -> None:
    """A first check the payer answered, and the administrator it named, if any."""
    delta = _delta(deltas, payer_id)
    delta.answered += 1
    if administrator is not None:
        _carveout(delta, administrator, administrator_payer_id).count += 1


def count_follow_up(
    deltas: dict[str, PayerProfile], payer_id: str, service_type: str, *, found: bool
) -> None:
    """A follow-up pass at ``service_type`` ended; whether it found any client's benefits."""
    _delta(deltas, payer_id).follow_ups.setdefault(service_type, []).append(found)


# ---------------------------------------------------------------------------
# What the next run takes from a profile
# ---------------------------------------------------------------------------


def lead_service_type(profile: PayerProfile | None) -> str:
    """The service type that found benefits most often, once it has :data:`MIN_EVIDENCE`."""
    if profile is None:
        return PRIMARY_SERVICE_TYPE
    best = max(
        SERVICE_TYPES, key=lambda st: profile.service_types.get(st, ServiceTypeCount()).answered
    )
    answered = profile.service_types.get(best, ServiceTypeCount()).answered
    return best if answered >= MIN_EVIDENCE else PRIMARY_SERVICE_TYPE


def known_carveout(profile: PayerProfile | None) -> CarveoutCount | None:
    """The administrator nearly every answer names, when it has a payer id to send to."""
    if profile is None:
        return None
    for entry in sorted(profile.carveouts, key=lambda c: -c.count):
        if (
            entry.administrator_payer_id
            and entry.count >= MIN_EVIDENCE
            and entry.count >= _CARVEOUT_SHARE * profile.answered
        ):
            return entry
    return None


def skipped_follow_ups(profile: PayerProfile | None) -> frozenset[str]:
    """Follow-up service types that found nothing in each of the last :data:`FOLLOW_UP_RUNS`."""
    if profile is None:
        return frozenset()
    return frozenset(
        st
        for st, found in profile.follow_ups.items()
        if len(found) >= FOLLOW_UP_RUNS and not any(found[-FOLLOW_UP_RUNS:])
    )


# ---------------------------------------------------------------------------
# The provider seam
# ---------------------------------------------------------------------------


class PayerProfileProvider(Protocol):
    def read(self, payer_ids: Collection[str]) -> dict[str, PayerProfile]:
        """The profiles held for these payer ids; a payer with none is left out."""
        ...

    def record(self, deltas: Mapping[str, PayerProfile], now: datetime) -> None:
        """Add a run's newly finished counts to each payer's profile."""
        ...


def _answered(delta: PayerProfile) -> bool:
    return delta.answered > 0 or delta.responses > 0


def _stored(profile: PayerProfile) -> dict:
    return profile.model_dump(mode="json", exclude={"median_response_seconds"})


@dataclass(frozen=True, slots=True)
class TablePayerProfileProvider:
    """Profiles in ``platform.eligibility_payer_profiles``, written in the caller's transaction.

    So a collect step that rolls back takes its counts with it, and a retried
    step does not count twice. Each row is locked while it is updated.
    """

    session: Session

    def read(self, payer_ids: Collection[str]) -> dict[str, PayerProfile]:
        rows = self.session.scalars(
            select(EligibilityPayerProfileRow).where(
                EligibilityPayerProfileRow.payer_id.in_(list(payer_ids))
            )
        )
        return {r.payer_id: PayerProfile.model_validate(r.profile) for r in rows}

    def record(self, deltas: Mapping[str, PayerProfile], now: datetime) -> None:
        """A payer id gets a row only once it answers, so a mistyped one is never kept."""
        known = set(self.read(deltas))
        for payer_id in sorted(deltas):  # one lock order, so two runs cannot deadlock
            if payer_id not in known and not _answered(deltas[payer_id]):
                continue
            self.session.execute(
                pg_insert(EligibilityPayerProfileRow)
                .values(
                    payer_id=payer_id,
                    profile=_stored(PayerProfile(payer_id=payer_id)),
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["payer_id"])
            )
            row = self.session.scalars(
                select(EligibilityPayerProfileRow)
                .where(EligibilityPayerProfileRow.payer_id == payer_id)
                .with_for_update()
            ).one()
            profile = merged(PayerProfile.model_validate(row.profile), deltas[payer_id])
            row.profile, row.updated_at = _stored(profile), now
        self.session.flush()


type ProviderFactory = Callable[[Session], PayerProfileProvider]


@dataclass
class _Registry:
    factory: ProviderFactory | None = None


_registry = _Registry()


def register_payer_profile_provider(factory: ProviderFactory | None) -> None:
    """Install a factory for the deployment's provider at startup; ``None`` restores the table."""
    _registry.factory = factory


def payer_profile_provider(session: Session) -> PayerProfileProvider:
    """The installed provider for this session, or :class:`TablePayerProfileProvider`."""
    return (_registry.factory or TablePayerProfileProvider)(session)
