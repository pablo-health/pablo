# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The Good Faith Estimate a self-pay client reads and signs in the intake packet.

Runs on the patient's session. A patient cannot read appointment types or clinician
profiles, or write estimates, so those steps run as the booking's clinician
(:func:`~app.repositories.postgres.patient_clinicians.acting_as`). The estimate is
regenerated when shown and again at signing; signing refuses unless the two digests agree.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date  # noqa: TC003 — dataclass fields read at runtime
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from ..db.good_faith_estimate_models import GoodFaithEstimateRow
from ..db.models import PatientRow
from ..intake.answers import PAYMENT_METHODS
from ..repositories.postgres.appointment_type import PostgresAppointmentTypeRepository
from ..repositories.postgres.clinician_profile import PostgresClinicianProfileRepository
from ..repositories.postgres.patient import _row_to_patient
from ..repositories.postgres.patient_clinicians import acting_as
from ..scheduling_engine.services.business_days import local_date
from ..services.practice_billing_profile import load_billing_profile, load_billing_tax_id
from .assembly import billing_snapshot, client_snapshot
from .good_faith_estimate import (
    EstimateDocument,
    EstimateLine,
    Quote,
    lines_total,
    provider_snapshot,
    render_estimate_pdf,
    twelve_months_from,
)
from .good_faith_estimate_records import (
    DraftFields,
    create_draft,
    issue,
    quote_booking,
    upcoming_bookings,
)
from .superbill import ProviderBlock, provider_block

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, tzinfo

    from sqlalchemy.orm import Session

    from ..models.claims import PersonSnapshot
    from ..repositories.user import UserRepository
    from ..scheduling_engine.models.appointment import Appointment


@dataclass(frozen=True)
class PacketEstimate:
    """One estimate as the packet shows it, and everything needed to issue it unchanged.

    ``quotes`` holds every booking and series in the period, soonest first, so the estimate
    the signature issues holds all of them and supersedes nothing it does not re-quote.
    """

    patient_id: str
    clinician_id: str
    quotes: tuple[Quote, ...]
    block: ProviderBlock
    tax_id: str
    client: PersonSnapshot
    tz: tzinfo

    @property
    def lines(self) -> list[EstimateLine]:
        return [q.line for q in self.quotes]

    @property
    def period_start(self) -> date:
        return self.quotes[0].period_start

    @property
    def period_end(self) -> date:
        end = max(q.period_end for q in self.quotes)
        return min(end, twelve_months_from(self.period_start))

    @property
    def client_name(self) -> str:
        return " ".join(p for p in (self.client.first_name, self.client.last_name) if p)

    @property
    def total_cents(self) -> int:
        return lines_total(self.lines)

    def content(self) -> dict[str, object]:
        """What the client is shown, and what the digest is taken over."""
        return {
            "client": {
                "name": self.client_name,
                "date_of_birth": _iso(self.client.date_of_birth),
            },
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "line_items": [line.as_json() for line in self.lines],
            "total_cents": self.total_cents,
            "provider": provider_snapshot(self.block),
        }

    @property
    def digest(self) -> str:
        payload = json.dumps(
            self.content(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def record_payment_answer(session: Session, patient_id: str, value: object) -> None:
    """Set the client's self-pay flag from their packet answer (a clinician edit can change it)."""
    key = value.get("key") if isinstance(value, dict) else None
    if key in PAYMENT_METHODS:
        session.execute(
            update(PatientRow)
            .where(PatientRow.id == patient_id)
            .values(pays_without_insurance=PAYMENT_METHODS[str(key)])
        )


def packet_estimate(
    session: Session,
    patient_id: str,
    *,
    users: UserRepository,
    tz_for: Callable[[str], tzinfo],
    now: datetime,
) -> PacketEstimate | None:
    """The estimate to offer, or ``None``: not self-pay, nothing booked, a booking with no fee,
    or no provider. It quotes every booking starting within 12 months of the soonest; the
    soonest booking's clinician is the provider.

    ``None`` means no page; the deadline job drafts one for the clinician instead.
    """
    row = session.get(PatientRow, patient_id)
    if row is None or row.pays_without_insurance is not True:
        return None
    series = upcoming_bookings(session, patient_id, now)
    quotes = _priced_quotes(session, series, row.rate_cents, tz_for)
    clinician = users.get(series[0][0].user_id) if quotes else None
    if quotes is None or clinician is None:
        return None
    tz = tz_for(clinician.id)
    with acting_as(session, clinician.id):
        profiles = PostgresClinicianProfileRepository(session)
        block = provider_block(
            billing_snapshot(load_billing_profile(session), profiles.get(clinician.id), clinician),
            load_billing_tax_id(session),
            profiles.get,
        )
    snapshot = provider_snapshot(block)
    if not block.tax_id or not snapshot["name"] or not snapshot["npi"]:
        return None
    return PacketEstimate(
        patient_id=patient_id,
        clinician_id=clinician.id,
        quotes=quotes,
        block=block,
        tax_id=block.tax_id,
        client=client_snapshot(_row_to_patient(row)),
        tz=tz,
    )


def _priced_quotes(
    session: Session,
    series: list[list[Appointment]],
    rate_cents: int | None,
    tz_for: Callable[[str], tzinfo],
) -> tuple[Quote, ...] | None:
    """A quote per series starting within 12 months of the first, each read as its clinician.

    ``None`` when nothing is booked or any of them has no fee.
    """
    quotes: list[Quote] = []
    for booked in series:
        user_id = booked[0].user_id
        with acting_as(session, user_id):
            quoted = quote_booking(
                PostgresAppointmentTypeRepository(session), booked, rate_cents, tz_for(user_id)
            )
        if quotes and quoted and quoted.period_start > twelve_months_from(quotes[0].period_start):
            break
        if quoted is None or not quoted.priced:
            return None
        quotes.append(quoted)
    return tuple(quotes) or None


def estimate_for_signature(session: Session, signature_id: str) -> GoodFaithEstimateRow | None:
    return session.execute(
        select(GoodFaithEstimateRow).where(GoodFaithEstimateRow.signature_id == signature_id)
    ).scalar_one_or_none()


def issue_packet_estimate(
    session: Session,
    estimate: PacketEstimate,
    *,
    signature_id: str,
    upload: Callable[[str, bytes], str],
    now: datetime,
) -> GoodFaithEstimateRow:
    """Store the signed estimate as issued, with its PDF; nobody on the practice side issued it.

    ``upload(estimate_id, pdf)`` stores the PDF and returns its object key.
    """
    soonest = estimate.quotes[0]

    def store(frozen: GoodFaithEstimateRow) -> tuple[bytes, str]:
        pdf = render_estimate_pdf(
            EstimateDocument(
                provider=estimate.block,
                patient=estimate.client,
                lines=tuple(estimate.lines),
                diagnosis_codes=(),
                period_start=frozen.period_start,
                period_end=frozen.period_end,
                issued_on=local_date(now, estimate.tz),
            )
        )
        return pdf, upload(frozen.id, pdf)

    with acting_as(session, estimate.clinician_id):
        estimate_id = create_draft(
            session,
            DraftFields(
                patient_id=estimate.patient_id,
                trigger="packet",
                period_start=estimate.period_start,
                period_end=estimate.period_end,
                lines=estimate.lines,
                appointment_id=soonest.appointment_id,
                appointment_type_id=soonest.appointment_type_id,
            ),
            now,
        )
        row = session.get(GoodFaithEstimateRow, estimate_id)
        assert row is not None  # noqa: S101 — inserted just above, in this transaction
        issue(
            session,
            row,
            provider=provider_snapshot(estimate.block),
            tax_id=estimate.tax_id,
            issued_by=None,
            delivered_via="packet_signature",
            signature_id=signature_id,
            store_pdf=store,
            now=now,
        )
        row.content_digest = estimate.digest
    return row
