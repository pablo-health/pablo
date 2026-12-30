# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice's services, read and changed across every clinician who offers them.

A service is each clinician's own appointment type of one name and length
(:func:`service_key`). A change is written to every copy; adding a clinician
copies the service to them and taking one off deletes their copy. Each
clinician's rows are visible only to them, so every read and write runs as
that clinician (``acting``). The caller wraps a write in one savepoint, so a
refusal part-way leaves every copy as it was.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ..api_errors import ConflictError, NotFoundError, UnprocessableEntityError
from ..scheduling_engine.models.appointment_type import AppointmentType
from ..scheduling_engine.models.availability import AvailabilityRule
from ..scheduling_engine.services.service_identity import ServiceKey, service_key, service_name
from ..scheduling_engine.services.service_when import ServiceWhen, plan_when, read_when

if TYPE_CHECKING:
    import contextlib
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository
    from ..scheduling_engine.repositories.availability_rule import AvailabilityRuleRepository

#: The fields an owner or admin sets once for every clinician who offers a service.
SHARED_FIELDS = (
    "default_fee_cents",
    "cpt",
    "audience",
    "min_notice_hours",
    "earliest_offer_business_days",
    "horizon",
    "horizon_unit",
    "self_bookable",
    "offerable",
    "where_offered",
)
#: What a colleague's visits are charged at: never made the same silently.
_BILLED = frozenset({"default_fee_cents", "cpt"})
NAME_TAKEN = "A clinician already offers a service with that name."


@dataclass(frozen=True)
class Copy:
    """One clinician's type of a service, and when it is offered for them."""

    type: AppointmentType
    when: ServiceWhen


@dataclass(frozen=True)
class Service:
    key: ServiceKey
    copies: tuple[Copy, ...]

    def value(self, field: str) -> Any:
        """The field's one value, or ``None`` when the copies disagree."""
        values = {getattr(c.type, field) for c in self.copies}
        return values.pop() if len(values) == 1 else None

    def varies(self) -> list[str]:
        return [f for f in SHARED_FIELDS if len({getattr(c.type, f) for c in self.copies}) > 1]

    def when(self) -> ServiceWhen | None:
        whens = {c.when for c in self.copies}
        return whens.pop() if len(whens) == 1 else None


@dataclass
class PracticeServices:
    """The practice's clinicians, and how to read and write as each of them."""

    clinicians: list[str]
    acting: Callable[[str], contextlib.AbstractContextManager[object]]
    types: AppointmentTypeRepository
    rules: AvailabilityRuleRepository
    #: How many upcoming appointments a type id has, counted as its clinician.
    upcoming: Callable[[str], int]
    now: datetime

    def all(self) -> list[Service]:
        """Every service, in order of first creation; seeds nobody's types.

        A clinician's younger type with the same key as an older one (names
        differing only in letter case) is listed as a service of its own.
        """
        grouped: dict[ServiceKey, list[Copy]] = {}
        alone: list[Service] = []
        for user_id in self.clinicians:
            seen: set[ServiceKey] = set()
            with self.acting(user_id):
                rules = self.rules.list_by_user(user_id)
                types = self.types.list_by_user(user_id)
            for t in types:
                key = service_key(t.name, t.duration_minutes)
                copy = Copy(t, read_when(rules, t.id))
                if key in seen:
                    alone.append(Service(key, (copy,)))
                else:
                    seen.add(key)
                    grouped.setdefault(key, []).append(copy)
        services = [
            Service(key, tuple(sorted(copies, key=self._age))) for key, copies in grouped.items()
        ]
        return sorted([*services, *alone], key=lambda s: self._age(s.copies[0]))

    def _age(self, copy: Copy) -> datetime:
        return copy.type.created_at or self.now

    def get(self, name: str, minutes: int) -> Service:
        key = service_key(name, minutes)
        for service in self.all():
            if service.key == key:
                return service
        raise NotFoundError("No service with that name and length", code="SERVICE_NOT_FOUND")

    def check_clinicians(self, user_ids: Iterable[str]) -> None:
        outside = sorted(set(user_ids) - set(self.clinicians))
        if outside:
            raise UnprocessableEntityError(
                "Not a clinician of this practice", {"user_ids": outside}, code="NOT_A_CLINICIAN"
            )

    def create(self, fields: dict[str, Any], user_ids: list[str]) -> Service:
        self.check_clinicians(user_ids)
        self._add_copies(list(dict.fromkeys(user_ids)), fields, None)
        return self.get(fields["name"], fields["duration_minutes"])

    def update(self, service: Service, changes: dict[str, Any], *, confirm: bool) -> Service:
        """Write the sent fields to every copy; a fee or code that differs needs ``confirm``."""
        if not confirm and _BILLED & set(changes) and _BILLED & set(service.varies()):
            raise ConflictError(
                "Clinicians charge different fees or codes for this service",
                {
                    "copies": [
                        {
                            "user_id": c.type.user_id,
                            "default_fee_cents": c.type.default_fee_cents,
                            "cpt": c.type.cpt,
                        }
                        for c in service.copies
                    ]
                },
                code="FEE_VARIES",
            )
        if "name" in changes:
            for copy in service.copies:
                self._check_name_free(copy.type.user_id, changes["name"], copy.type.id)
        for copy in service.copies:
            with self.acting(copy.type.user_id):
                self.types.update(replace(copy.type, **changes, updated_at=self.now))
        first = service.copies[0].type
        return self.get(
            changes.get("name", first.name),
            changes.get("duration_minutes", first.duration_minutes),
        )

    def set_clinicians(self, service: Service, user_ids: list[str], upcoming: str | None) -> None:
        """Copy the service to clinicians newly named and delete the copies of those left out.

        A new copy takes its fields and its week from the oldest copy; that
        clinician's own limits for it are not copied.
        """
        self.check_clinicians(user_ids)
        offering = {c.type.user_id: c for c in service.copies}
        added = [u for u in dict.fromkeys(user_ids) if u not in offering]
        source = service.copies[0]
        for user_id in added:
            self._check_name_free(user_id, source.type.name, None)
        self.remove([offering[u] for u in offering if u not in user_ids], upcoming)
        fields = {f: getattr(source.type, f) for f in ("name", "duration_minutes", *SHARED_FIELDS)}
        self._add_copies(added, fields, source.when)

    def set_when(self, service: Service, when: ServiceWhen) -> None:
        self._lock_weeks(c.type.user_id for c in service.copies)
        for copy in service.copies:
            self._write_when(copy.type.user_id, copy.type.id, when)

    def remove(self, copies: Iterable[Copy], upcoming: str | None) -> None:
        """Delete these copies; 409 with the count when any has upcoming appointments.

        ``upcoming="keep"`` leaves those appointments booked, with their label.
        """
        copies = list(copies)
        counts: dict[str, int] = {}
        for copy in copies:
            with self.acting(copy.type.user_id):
                count = self.upcoming(copy.type.id)
            if count:
                counts[copy.type.user_id] = count
        if counts and upcoming != "keep":
            raise ConflictError(
                "Clients have upcoming appointments of this service",
                {"count": sum(counts.values()), "by_clinician": counts},
                code="UPCOMING_APPOINTMENTS",
            )
        for copy in copies:
            with self.acting(copy.type.user_id):
                self.types.delete(copy.type.id, copy.type.user_id)

    def _check_name_free(self, user_id: str, name: str, keep_id: str | None) -> None:
        with self.acting(user_id):
            names = [t.name for t in self.types.list_by_user(user_id) if t.id != keep_id]
        if any(service_name(n) == service_name(name) for n in names):
            raise ConflictError(NAME_TAKEN, {"user_id": user_id}, code="SERVICE_NAME_TAKEN")

    def _add_copies(
        self, user_ids: list[str], fields: dict[str, Any], when: ServiceWhen | None
    ) -> None:
        for user_id in user_ids:
            self._check_name_free(user_id, fields["name"], None)
        if when is not None:
            self._lock_weeks(user_ids)
        for user_id in user_ids:
            new = AppointmentType(
                id=str(uuid.uuid4()),
                user_id=user_id,
                created_at=self.now,
                updated_at=self.now,
                **fields,
            )
            with self.acting(user_id):
                self.types.create(new)
            if when is not None:
                self._write_when(user_id, new.id, when)

    def _lock_weeks(self, user_ids: Iterable[str]) -> None:
        """Lock the clinicians' weeks in one order, so two saves never wait on each other."""
        for user_id in sorted(set(user_ids)):
            with self.acting(user_id):
                self.rules.lock_week(user_id)

    def _write_when(self, user_id: str, type_id: str, when: ServiceWhen) -> None:
        with self.acting(user_id):
            write_when(self.rules, user_id, type_id, when, self.now)


def write_when(
    rules: AvailabilityRuleRepository,
    user_id: str,
    appointment_type_id: str,
    when: ServiceWhen,
    now: datetime,
) -> None:
    """Replace one service's own hours and closed days with *when*; its other rules stay."""
    rules.lock_week(user_id)
    delete_ids, new_rules = plan_when(rules.list_by_user(user_id), appointment_type_id, when)
    for rule_id in delete_ids:
        rules.delete(rule_id, user_id)
    for rule in new_rules:
        rules.create(
            AvailabilityRule(
                id=str(uuid.uuid4()),
                user_id=user_id,
                rule_type=rule.rule_type,
                enforcement=rule.enforcement,
                params=rule.params,
                appointment_type_id=appointment_type_id,
                allow_other_types=rule.allow_other_types,
                created_at=now,
                updated_at=now,
            )
        )
