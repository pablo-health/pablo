# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Appointment type domain model — what an appointment is and when it may be offered."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, TypedDict

from ...money import DollarAmount, cents_to_dollars, dollars_to_cents, format_money

Audience = Literal["new", "existing", "both"]
HorizonUnit = Literal["business", "days"]
Modality = Literal["in_person", "video"]
#: Where a service can happen. ``either`` never narrows a clinician's blocks.
WhereOffered = Literal["in_person", "video", "either"]
#: The place-of-service codes a type remembers from its last booking: office
#: (11), telehealth other than home (02), and telehealth in the client's home
#: (10). Any other code says something more specific than where the session
#: happens, and a type does not learn it.
RememberedPlace = Literal["11", "02", "10"]
REMEMBERED_PLACES: frozenset[str] = frozenset({"11", "02", "10"})


class SeedAppointmentType(TypedDict, total=False):
    """The fields a seeded type may set. ``cpt`` is absent on purpose.

    A seed that named a service code would be us choosing a billing code for a
    clinician we have never met — "Intake" is not always 90791 and a 50-minute
    session is not always 90834. Leaving it out means the type arrives with no
    code and mypy rejects anyone adding one to a seed without reading this.
    """

    name: str
    default_fee_cents: int | None
    duration_minutes: int
    audience: Audience
    min_notice_hours: int | None
    earliest_offer_business_days: int
    horizon: int
    horizon_unit: HorizonUnit


#: What a brand-new practice's appointment types look like, and what a
#: practice that already had types gains alongside them. Order matters only
#: for created_at ordering on first creation.
SEED_APPOINTMENT_TYPES: tuple[SeedAppointmentType, ...] = (
    {
        "name": "Session",
        "duration_minutes": 50,
        "audience": "existing",
        "min_notice_hours": 24,
        "earliest_offer_business_days": 0,
        "horizon": 10,
        "horizon_unit": "days",
    },
    {
        "name": "Consultation",
        "default_fee_cents": 0,
        "duration_minutes": 15,
        "audience": "new",
        "min_notice_hours": 24,
        "earliest_offer_business_days": 0,
        "horizon": 5,
        "horizon_unit": "days",
    },
    {
        "name": "Intake",
        "duration_minutes": 60,
        "audience": "new",
        "min_notice_hours": 72,
        "earliest_offer_business_days": 0,
        "horizon": 21,
        "horizon_unit": "days",
    },
)


@dataclass
class AppointmentType:
    """A kind of appointment, with its own length and its own booking window.

    A fifteen-minute consultation and a sixty-minute intake do not want the
    same notice, lead time or horizon, which is why these live per type rather
    than practice-wide.

    ``default_fee_cents`` is the fee absent a per-patient override. Stored in
    minor units; ``None`` means unset, not free — see
    :mod:`app.scheduling_engine.services.rate_resolver`.

    ``cpt`` is the service code a session of this type bills as, typed by the
    practice. It is never derived from ``duration_minutes``: the psychotherapy
    codes band by session length, but the bands have edges and practices bill
    differently, so choosing one on a clinician's behalf is not ours to do.

    ``min_notice_hours`` is ``None`` when the type defers to the practice
    default. That is a different statement from ``0``, which means this type
    needs no notice at all, so do not collapse them.
    """

    id: str
    user_id: str
    name: str
    default_fee_cents: int | None = None
    duration_minutes: int = 50
    #: The service code this type bills as. ``None`` means the practice has
    #: not set one, and nothing derives it — see the class docstring.
    cpt: str | None = None
    audience: Audience = "existing"
    min_notice_hours: int | None = None
    earliest_offer_business_days: int = 0
    horizon: int = 10
    horizon_unit: HorizonUnit = "days"
    self_bookable: bool = False
    offerable: bool = True
    #: The place of service this type was last booked with, the clinician's
    #: own code, learned from bookings rather than set by anyone. ``None``
    #: means never booked with one. See :attr:`modality`.
    last_place_of_service: RememberedPlace | None = None
    where_offered: WhereOffered = "either"
    created_at: datetime | None = None
    updated_at: datetime | None = None

    _FIELDS = (
        "id",
        "user_id",
        "name",
        "default_fee_cents",
        "duration_minutes",
        "cpt",
        "audience",
        "min_notice_hours",
        "earliest_offer_business_days",
        "horizon",
        "horizon_unit",
        "self_bookable",
        "offerable",
        "last_place_of_service",
        "where_offered",
        "created_at",
        "updated_at",
    )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppointmentType:
        """Create AppointmentType from dictionary.

        Absent keys fall back to the dataclass defaults, so a row written
        before the scheduling fields existed reads as today's behaviour rather
        than as nulls.
        """
        known = {k: data[k] for k in cls._FIELDS if k in data and data[k] is not None}
        # min_notice_hours is meaningfully nullable, so it bypasses the filter
        # above: "defer to the practice" must survive a round trip.
        if "min_notice_hours" in data:
            known["min_notice_hours"] = data["min_notice_hours"]
        if "default_fee_cents" in data:
            known["default_fee_cents"] = data["default_fee_cents"]
        return cls(**known)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for storage."""
        return {name: getattr(self, name) for name in self._FIELDS}

    @property
    def modality(self) -> Modality | None:
        """Where this type was last booked, read from its remembered place.

        ``in_person`` for 11, ``video`` for 02 or 10, ``None`` if never booked
        with one. Derived, so it cannot disagree with the code it stands for.
        """
        if self.last_place_of_service is None:
            return None
        return "in_person" if self.last_place_of_service == "11" else "video"

    # --- Money, at the human boundary -------------------------------------
    #
    # The column is cents; people type and read dollars. Going through these
    # rather than touching ``default_fee_cents`` directly is what keeps a
    # hundred-fold error out of a fee field — see :mod:`app.money`.

    @property
    def fee_dollars(self) -> Decimal | None:
        """The fee as an exact dollar amount, for an editable field.

        ``None`` means no fee has been set, which is not the same as free.
        """
        return cents_to_dollars(self.default_fee_cents)

    @fee_dollars.setter
    def fee_dollars(self, amount: DollarAmount | None) -> None:
        """Set the fee from a dollar amount someone typed."""
        self.default_fee_cents = dollars_to_cents(amount)

    @property
    def fee_display(self) -> str:
        """The fee as it reads on screen: ``$160``, ``Free``, or blank."""
        return format_money(self.default_fee_cents)

    @property
    def duration_display(self) -> str:
        """The length as it reads on screen: ``50 min``."""
        return f"{self.duration_minutes} min"

    @property
    def summary(self) -> str:
        """The one-line summary a list row shows: ``50 min · $160``.

        Falls back to just the length when no fee is set, rather than showing
        a dangling separator.
        """
        fee = self.fee_display
        return f"{self.duration_display} · {fee}" if fee else self.duration_display
