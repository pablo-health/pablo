# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Turning a session into a draft claim.

The appointment carries the visit codes, the client and the appointment
type carry the rate, the coverage carries the plan, the billing profile and
the clinician's profile carry who is filing. :func:`build_claim_from_session`
reads all of them once and writes a ``draft`` claim that copies every value
it needs — a snapshot, so a later edit to any source leaves the claim as it
was. The correction path (:func:`build_corrected_claim`) is the same
assembly run again against the sources as they stand now, producing a
child claim that names its parent; a void (:func:`build_void_claim`) copies
the parent instead, since a void must restate the claim being cancelled.

Nothing here validates. The assembly writes what is on file, including a
zero charge when no rate is set and an empty diagnosis list when none was
recorded; :mod:`app.claims.scrub` is where those become findings.

The charge resolves exactly the way the charge action and the unbilled
queue resolve it — ``resolve_rate_cents`` over the client's override and
the appointment type's default — so the claim, the receipt and the queue
never disagree about the fee.
"""

from __future__ import annotations

import dataclasses
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

from ..billing_access import ClaimSource
from ..models.claims import (
    AddOnService,
    BillingProviderSnapshot,
    BillingSnapshot,
    Claim,
    ClaimLine,
    PersonSnapshot,
    RenderingProviderSnapshot,
    SubscriberSnapshot,
)
from ..utcnow import utc_now
from .validation import MAX_DX_POINTERS_PER_LINE

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import tzinfo

    from ..models import User
    from ..models.claims import FrequencyCode
    from ..models.coverage import PatientCoverage, Payer, SubscriberRelationship
    from ..models.patient import Patient
    from ..repositories.clinician_profile import ClinicianProfile, ClinicianProfileRepository
    from ..repositories.coverage import PatientCoverageRepository, PayerRepository
    from ..repositories.patient import PatientRepository
    from ..repositories.user import UserRepository
    from ..scheduling_engine.models.appointment import Appointment
    from ..scheduling_engine.models.appointment_type import AppointmentType
    from ..scheduling_engine.repositories.appointment import AppointmentRepository
    from ..scheduling_engine.repositories.appointment_type import AppointmentTypeRepository
    from .reviewed_codes import ReviewedCodes


class ClaimBuildError(Exception):
    """The claim cannot be built from what is on file."""

    #: What a route tells the clinician when it refuses the build with a 422.
    detail = "The claim cannot be built from what is on file."


class AppointmentNotFoundError(ClaimBuildError):
    """No such appointment, or not one this clinician can see."""


class ClientNotFoundError(ClaimBuildError):
    """The appointment's client is absent or not granted to this clinician."""


class NoActiveCoverageError(ClaimBuildError):
    """The client has no active coverage on file to build the claim against."""

    detail = "The client has no active coverage on file."


class RenderingClinicianNotFoundError(ClaimBuildError):
    """The clinician who held the session has no user record."""

    detail = "The clinician who held this session is no longer on file."


class StaffRenderingProviderError(ClaimBuildError):
    """The visit names a staff member, who can't be a claim's rendering provider."""

    detail = "This visit is under a staff member, who can't be the rendering provider on a claim."


class RenderingProfileUnreadableError(ClaimBuildError):
    """The builder cannot read the profile of the colleague who held the session.

    Building anyway would file the claim under the practice's NPI instead of theirs.
    """

    detail = (
        "This session is a colleague's, so the practice owner or an admin needs to build its claim."
    )


class PayerNotFoundError(ClaimBuildError):
    """The coverage names a payer that is no longer on the practice's list."""

    detail = "The client's coverage names a payer that is no longer on file."


#: Crockford's base32 alphabet: digits and upper-case letters with the four
#: easily-confused letters (I, L, O, U) left out. Every character is in the
#: X12 basic character set.
_CONTROL_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CONTROL_RANDOM_LENGTH = 6

#: Line 1 is always the visit's own service; line 2, when present, is the
#: psychotherapy add-on delivered alongside it.
_VISIT_LINE_NUMBER = 1
_ADD_ON_LINE_NUMBER = 2


def new_control_number(now: datetime | None = None) -> str:
    """A fresh claim control number (CLM01).

    Two parts: the build instant in base32, so numbers sort by when the
    claim was made, then six random characters, so they are not guessable
    and two claims built in the same second do not collide. Thirteen
    characters, inside the 17 the clearinghouse allows, never reused —
    the ``claims.control_number`` unique constraint is the backstop.
    """
    stamp = int((now or utc_now()).timestamp())
    prefix = ""
    while stamp:
        prefix = _CONTROL_ALPHABET[stamp % len(_CONTROL_ALPHABET)] + prefix
        stamp //= len(_CONTROL_ALPHABET)
    suffix = "".join(secrets.choice(_CONTROL_ALPHABET) for _ in range(_CONTROL_RANDOM_LENGTH))
    return f"{prefix}{suffix}"


def line_control_number(control_number: str, line_number: int) -> str:
    """The line's own control number (REF*6R), derived from the claim's."""
    return f"{control_number}L{line_number}"


@dataclass(frozen=True)
class ClaimSources:
    """Everything the assembly reads from, all scoped to the request's tenant.

    ``billing_profile`` is a callable rather than a value so the singleton
    row is read only when a claim is actually built. ``timezone`` is the
    practice's: the service date on a claim is the local calendar date the
    visit happened, not the UTC date of its start instant.
    """

    appointments: AppointmentRepository
    appointment_types: AppointmentTypeRepository
    patients: PatientRepository
    coverage: PatientCoverageRepository
    payers: PayerRepository
    clinician_profiles: ClinicianProfileRepository
    users: UserRepository
    billing_profile: Callable[[], Mapping[str, object]]
    #: Whether a member is staff (``app.permissions.practice_roles``), who never renders a visit.
    is_staff: Callable[[str], bool]
    timezone: tzinfo
    #: The billing read (``billing_access.read_claim_source``) when the builder
    #: may bill the practice; ``None`` keeps the build to the builder's grants.
    claim_source: Callable[[str], ClaimSource | None] | None = None
    #: The codes the visit's note review gives (``app.claims.reviewed_codes``), by appointment id.
    reviewed_codes: Callable[[str], ReviewedCodes | None] | None = None


def build_claim_from_session(
    appointment_id: str,
    user: User,
    sources: ClaimSources,
    *,
    add_on: AddOnService | None = None,
    now: datetime | None = None,
) -> Claim:
    """A ``draft`` claim for the visit ``appointment_id`` was.

    Reads the appointment, its client, the client's active coverage and its
    payer, the appointment type (for the rate), the profile of the clinician
    who held the session (the rendering provider, whoever builds the claim)
    and the practice's billing
    profile, and snapshots them into one claim with one line — two when
    ``add_on`` names a psychotherapy add-on delivered alongside the visit.
    When the visit's note has an MDM review, line 1 bills its E/M code and,
    unless ``add_on`` is given, line 2 its add-on.

    Raises a :class:`ClaimBuildError` subclass naming what is missing.
    """
    return _build(appointment_id, user, sources, add_on=add_on, now=now)


def build_corrected_claim(
    parent: Claim,
    user: User,
    sources: ClaimSources,
    *,
    now: datetime | None = None,
) -> Claim:
    """A replacement (frequency ``7``) for ``parent``, rebuilt from today's sources.

    The point of a correction is to pick up what was fixed on the
    appointment, the coverage or the billing profile since the parent was
    built, so this is the original assembly run again — not a copy of the
    parent — with the parent named as lineage. When the note's review gives
    codes, both lines follow it; otherwise the parent's add-on is carried.
    """
    original = next((line for line in parent.lines if line.line_number == _VISIT_LINE_NUMBER), None)
    if original is None or original.appointment_id is None:
        msg = "The parent claim does not name the appointment it was built from."
        raise AppointmentNotFoundError(msg)
    return _build(
        original.appointment_id,
        user,
        sources,
        add_on=None,
        carried_add_on=_add_on_from(parent),
        now=now,
        frequency_code="7",
        parent_claim_id=parent.id,
    )


def build_void_claim(parent: Claim, *, now: datetime | None = None) -> Claim:
    """A void (frequency ``8``) of ``parent``: the same claim, restated to cancel it.

    A void tells the payer to reverse a claim, so it must carry the claim
    being reversed as it was filed — the parent's snapshots and lines,
    copied, under a new control number and a fresh ``draft`` state.
    """
    built_at = now or utc_now()
    claim_id = str(uuid.uuid4())
    control = new_control_number(built_at)
    lines = [
        line.model_copy(
            update={
                "id": str(uuid.uuid4()),
                "claim_id": claim_id,
                "line_control_number": line_control_number(control, line.line_number),
                "allowed_cents": None,
                "paid_cents": 0,
                "patient_resp_cents": None,
                "adjustments": None,
                "created_at": built_at,
            }
        )
        for line in parent.lines
    ]
    return parent.model_copy(
        update={
            "id": claim_id,
            "control_number": control,
            "state": "draft",
            "frequency_code": "8",
            "parent_claim_id": parent.id,
            "total_paid_cents": 0,
            "submitted_at": None,
            "payer_accepted_at": None,
            "adjudicated_at": None,
            "created_at": built_at,
            "updated_at": built_at,
            "lines": lines,
        }
    )


def _add_on_from(parent: Claim) -> AddOnService | None:
    second = next((line for line in parent.lines if line.line_number == _ADD_ON_LINE_NUMBER), None)
    if second is None:
        return None
    return AddOnService(cpt=second.cpt, charge_cents=second.charge_cents)


def _build(  # noqa: PLR0913 — the loader's inputs, keyword-only past the id
    appointment_id: str,
    user: User,
    sources: ClaimSources,
    *,
    add_on: AddOnService | None,
    now: datetime | None,
    carried_add_on: AddOnService | None = None,
    frequency_code: FrequencyCode = "1",
    parent_claim_id: str | None = None,
) -> Claim:
    if sources.claim_source is not None:
        source = sources.claim_source(appointment_id)
        if source is None:
            raise AppointmentNotFoundError(appointment_id)
        clinician = _rendering_clinician(source.clinician_id, user, sources)
    else:
        source, clinician = _granted_source(appointment_id, user, sources)
    coverage_id, member_id = source.coverage_id, source.member_id
    if coverage_id is None or member_id is None or source.payer_id is None:
        raise NoActiveCoverageError(source.patient_id)
    payer = sources.payers.get(source.payer_id)
    if payer is None:
        raise PayerNotFoundError(source.payer_id)
    reviewed = sources.reviewed_codes(appointment_id) if sources.reviewed_codes else None
    if reviewed is not None:
        source = dataclasses.replace(source, service_code=reviewed.em_code)
        if add_on is None and reviewed.add_on is not None:
            fee = _fee_for_code(reviewed.add_on, source.clinician_id, sources)
            add_on = AddOnService(cpt=reviewed.add_on, charge_cents=fee)
    elif add_on is None:
        add_on = carried_add_on
    return _assemble(
        source,
        coverage_id=coverage_id,
        member_id=member_id,
        payer=payer,
        billing_profile=sources.billing_profile(),
        clinician=clinician,
        timezone=sources.timezone,
        add_on=add_on,
        now=now,
        frequency_code=frequency_code,
        parent_claim_id=parent_claim_id,
    )


def _fee_for_code(code: str, clinician_id: str, sources: ClaimSources) -> int:
    """The fee of the clinician's type billed as ``code``; else 0, which the scrub stops."""
    fees = (
        t.default_fee_cents
        for t in sources.appointment_types.list_by_user(clinician_id)
        if t.cpt == code and t.default_fee_cents is not None
    )
    return next(fees, 0)


def _rendering_clinician(clinician_id: str, user: User, sources: ClaimSources) -> User:
    clinician = user if clinician_id == user.id else sources.users.get(clinician_id)
    if clinician is None:
        raise RenderingClinicianNotFoundError(clinician_id)
    if sources.is_staff(clinician.id):
        raise StaffRenderingProviderError(clinician.id)
    return clinician


def _granted_source(
    appointment_id: str, user: User, sources: ClaimSources
) -> tuple[ClaimSource, User]:
    """The visit read through ``user``'s own grants, and its clinician."""
    appointment = sources.appointments.get(appointment_id, user.id)
    if appointment is None:
        raise AppointmentNotFoundError(appointment_id)
    patient = sources.patients.get(appointment.patient_id, user.id)
    if patient is None:
        raise ClientNotFoundError(appointment.patient_id)
    coverage = sources.coverage.get_active(patient.id)
    if coverage is None:
        raise NoActiveCoverageError(patient.id)
    clinician = _rendering_clinician(appointment.user_id, user, sources)
    appointment_type = None
    if appointment.appointment_type_id is not None:
        appointment_type = sources.appointment_types.get(
            appointment.appointment_type_id, clinician.id
        )
    profile = sources.clinician_profiles.get(clinician.id)
    # Profiles are readable by their own clinician only, so a colleague's reads as None.
    if profile is None and clinician.id != user.id:
        raise RenderingProfileUnreadableError(clinician.id)
    return claim_source_of(appointment, patient, coverage, appointment_type, profile), clinician


def claim_source_of(
    appointment: Appointment,
    patient: Patient,
    coverage: PatientCoverage,
    appointment_type: AppointmentType | None,
    rendering_provider: ClinicianProfile | None,
) -> ClaimSource:
    """The rows a grant reads, as the one shape the billing read returns."""
    return ClaimSource(
        appointment_id=appointment.id,
        clinician_id=appointment.user_id,
        patient_id=patient.id,
        appointment_type_id=appointment.appointment_type_id,
        start_at=appointment.start_at,
        service_code=appointment.service_code,
        unit_count=appointment.unit_count,
        modifiers=appointment.modifiers,
        diagnosis_codes=appointment.diagnosis_codes,
        place_of_service=appointment.place_of_service,
        video_link=appointment.video_link,
        first_name=patient.first_name,
        last_name=patient.last_name,
        date_of_birth=_iso_date(patient.date_of_birth),
        sex=patient.sex,
        address_line1=patient.address_line1,
        address_line2=patient.address_line2,
        city=patient.city,
        state=patient.state,
        postal_code=patient.postal_code,
        phone=patient.phone,
        rate_cents=patient.rate_cents,
        coverage_id=coverage.id,
        payer_id=coverage.payer_id,
        member_id=coverage.member_id,
        group_number=coverage.group_number,
        plan_name=coverage.plan_name,
        subscriber_relationship=coverage.subscriber_relationship,
        subscriber_first_name=coverage.subscriber_first_name,
        subscriber_last_name=coverage.subscriber_last_name,
        subscriber_date_of_birth=coverage.subscriber_date_of_birth,
        subscriber_sex=coverage.subscriber_sex,
        subscriber_address_line1=coverage.subscriber_address_line1,
        subscriber_address_line2=coverage.subscriber_address_line2,
        subscriber_city=coverage.subscriber_city,
        subscriber_state=coverage.subscriber_state,
        subscriber_postal_code=coverage.subscriber_postal_code,
        default_fee_cents=appointment_type.default_fee_cents if appointment_type else None,
        npi_number=rendering_provider.npi_number if rendering_provider else None,
        taxonomy_code=rendering_provider.taxonomy_code if rendering_provider else None,
    )


def assemble_draft(  # noqa: PLR0913 — every source row the claim snapshots, keyword-only
    *,
    appointment: Appointment,
    patient: Patient,
    coverage: PatientCoverage,
    payer: Payer,
    appointment_type: AppointmentType | None,
    billing_profile: Mapping[str, object],
    rendering_provider: ClinicianProfile | None,
    clinician: User,
    timezone: tzinfo,
    add_on: AddOnService | None = None,
    now: datetime | None = None,
    frequency_code: FrequencyCode = "1",
    parent_claim_id: str | None = None,
) -> Claim:
    """The pure heart of the assembly: rows in, a ``draft`` claim out.

    No I/O and no clock beyond ``now``; :func:`build_claim_from_session` is
    the loader in front of it.
    """
    return _assemble(
        claim_source_of(appointment, patient, coverage, appointment_type, rendering_provider),
        coverage_id=coverage.id,
        member_id=coverage.member_id,
        payer=payer,
        billing_profile=billing_profile,
        clinician=clinician,
        timezone=timezone,
        add_on=add_on,
        now=now,
        frequency_code=frequency_code,
        parent_claim_id=parent_claim_id,
        coverage_active=coverage.active,
    )


def _assemble(  # noqa: PLR0913 — the source, then everything it does not carry
    source: ClaimSource,
    *,
    coverage_id: str,
    member_id: str,
    payer: Payer,
    billing_profile: Mapping[str, object],
    clinician: User,
    timezone: tzinfo,
    add_on: AddOnService | None,
    now: datetime | None,
    frequency_code: FrequencyCode,
    parent_claim_id: str | None,
    coverage_active: bool = True,
) -> Claim:
    built_at = now or utc_now()
    claim_id = str(uuid.uuid4())
    control = new_control_number(built_at)
    service_date = source.start_at.astimezone(timezone).date()
    diagnosis_codes = list(source.diagnosis_codes or [])
    pointers = list(range(1, min(len(diagnosis_codes), MAX_DX_POINTERS_PER_LINE) + 1))
    telehealth = bool(source.video_link)
    # The order ``resolve_rate_cents`` uses: the client's override, then the type's default.
    rate = source.rate_cents if source.rate_cents is not None else source.default_fee_cents

    def line(number: int, cpt: str, units: int, charge_cents: int) -> ClaimLine:
        return ClaimLine(
            id=str(uuid.uuid4()),
            claim_id=claim_id,
            patient_id=source.patient_id,
            appointment_id=source.appointment_id,
            line_number=number,
            line_control_number=line_control_number(control, number),
            service_date=service_date,
            cpt=cpt,
            modifiers=list(source.modifiers or []),
            units=units,
            charge_cents=charge_cents,
            dx_pointers=list(pointers),
            telehealth=telehealth,
            created_at=built_at,
        )

    lines = [
        line(
            _VISIT_LINE_NUMBER,
            (source.service_code or "").strip(),
            source.unit_count or 1,
            rate or 0,
        )
    ]
    if add_on is not None:
        lines.append(line(_ADD_ON_LINE_NUMBER, add_on.cpt, 1, add_on.charge_cents))

    return Claim(
        id=claim_id,
        control_number=control,
        patient_id=source.patient_id,
        coverage_id=coverage_id,
        payer_id=payer.id,
        state="draft",
        frequency_code=frequency_code,
        parent_claim_id=parent_claim_id,
        total_charge_cents=sum(line.charge_cents for line in lines),
        total_paid_cents=0,
        diagnosis_codes=diagnosis_codes,
        place_of_service=source.place_of_service,
        billing_snapshot=_billing_snapshot(
            billing_profile, source.npi_number, source.taxonomy_code, clinician
        ),
        subscriber_snapshot=_subscriber_snapshot(
            source, payer, member_id=member_id, coverage_active=coverage_active
        ),
        created_at=built_at,
        updated_at=built_at,
        lines=lines,
    )


def billing_snapshot(
    billing_profile: Mapping[str, object],
    rendering_provider: ClinicianProfile | None,
    clinician: User,
) -> BillingSnapshot:
    """Who is filing: the practice from its billing profile, ``clinician`` from theirs.

    Shared with the superbill, which prints the same two parties a claim names.
    """
    return _billing_snapshot(
        billing_profile,
        rendering_provider.npi_number if rendering_provider is not None else None,
        rendering_provider.taxonomy_code if rendering_provider is not None else None,
        clinician,
    )


def _billing_snapshot(
    billing_profile: Mapping[str, object],
    rendering_npi: str | None,
    taxonomy_code: str | None,
    clinician: User,
) -> BillingSnapshot:
    first_name, last_name = _split_name(clinician.legal_name or clinician.name)
    return BillingSnapshot(
        billing_provider=BillingProviderSnapshot(
            legal_name=_text(billing_profile.get("legal_name")),
            tax_id_last4=_text(billing_profile.get("tax_id_last4")),
            tax_id_type=_tax_id_type(billing_profile.get("tax_id_type")),
            # A solo practice bills under its clinician's own NPI.
            npi=_text(billing_profile.get("billing_npi")) or rendering_npi,
            address_line1=_text(billing_profile.get("address_line1")),
            address_line2=_text(billing_profile.get("address_line2")),
            city=_text(billing_profile.get("city")),
            state=_text(billing_profile.get("state")),
            postal_code=_text(billing_profile.get("postal_code")),
            phone=_text(billing_profile.get("phone")),
        ),
        rendering_provider=RenderingProviderSnapshot(
            user_id=clinician.id,
            first_name=first_name,
            last_name=last_name,
            npi=rendering_npi,
            taxonomy_code=taxonomy_code,
        ),
    )


def _subscriber_snapshot(
    source: ClaimSource, payer: Payer, *, member_id: str, coverage_active: bool
) -> SubscriberSnapshot:
    client = PersonSnapshot(
        first_name=source.first_name,
        last_name=source.last_name,
        date_of_birth=source.date_of_birth,
        sex=_sex(source.sex),
        address_line1=source.address_line1,
        address_line2=source.address_line2,
        city=source.city,
        state=source.state,
        postal_code=source.postal_code,
        phone=source.phone,
    )
    if source.subscriber_relationship == "self":
        subscriber = client.model_copy()
    else:
        subscriber = PersonSnapshot(
            first_name=source.subscriber_first_name,
            last_name=source.subscriber_last_name,
            date_of_birth=source.subscriber_date_of_birth,
            sex=_sex(source.subscriber_sex),
            address_line1=source.subscriber_address_line1,
            address_line2=source.subscriber_address_line2,
            city=source.subscriber_city,
            state=source.subscriber_state,
            postal_code=source.subscriber_postal_code,
        )
    return SubscriberSnapshot(
        member_id=member_id,
        group_number=source.group_number,
        plan_name=source.plan_name,
        relationship=_RELATIONSHIPS.get(source.subscriber_relationship or "", "self"),
        coverage_active=coverage_active,
        payer_id=payer.payer_id,
        payer_name=payer.name,
        subscriber=subscriber,
        patient=client,
    )


def client_snapshot(patient: Patient) -> PersonSnapshot:
    """The client as a claim, and a superbill, names them."""
    return PersonSnapshot(
        first_name=patient.first_name,
        last_name=patient.last_name,
        date_of_birth=_iso_date(patient.date_of_birth),
        sex=_sex(patient.sex),
        address_line1=patient.address_line1,
        address_line2=patient.address_line2,
        city=patient.city,
        state=patient.state,
        postal_code=patient.postal_code,
        phone=patient.phone,
    )


def _split_name(full_name: str | None) -> tuple[str | None, str | None]:
    """First and last name from a display name, credentials dropped.

    "Jane Q. Smith, LCSW" gives ("Jane", "Q. Smith"). A single word is a
    first name with no last name; the scrub reports the gap.
    """
    if not full_name:
        return None, None
    bare = full_name.split(",", 1)[0].strip()
    parts = bare.split()
    if not parts:
        return None, None
    return parts[0], (" ".join(parts[1:]) or None)


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _tax_id_type(value: object) -> Literal["ein", "ssn"] | None:
    if value == "ein":
        return "ein"
    if value == "ssn":
        return "ssn"
    return None


_RELATIONSHIPS: dict[str, SubscriberRelationship] = {
    "self": "self",
    "spouse": "spouse",
    "child": "child",
    "other": "other",
}


def _sex(value: str | None) -> Literal["M", "F", "U"] | None:
    if value == "M":
        return "M"
    if value == "F":
        return "F"
    if value == "U":
        return "U"
    return None
