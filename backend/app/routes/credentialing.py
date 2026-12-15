# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The credentialing checklist surface — what to ask, and what came back.

One GET describes the whole sitting: which questions apply to this clinician,
which already have an answer on file, and how far each tier has got. The wizard
renders that rather than holding its own copy of the question set, so the
branching the API enforces and the branching the screen shows cannot disagree.

Progress is reported per tier and there is no overall figure, deliberately. A
clinician who completes Tier 1 and stops has finished — every field in that
tier is one the billing pipeline needs regardless of whether she ever applies
to a panel — and a single percentage would render that as half done.

All routes are user-scoped: a clinician reads and writes only her own record.
The encrypted identifiers are not among them; those go through
``app.credentialing.government_ids``, which audits every read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from ..api_errors import BadRequestError, ForbiddenError, NotFoundError, ServiceUnavailableError
from ..auth.route_access import subscription_exempt
from ..auth.service import TenantContext, get_current_user, get_tenant_context
from ..credentialing import (
    authorization,
    checklist,
    confirmations,
    government_ids,
    nppes,
    panels,
    status,
)
from ..db import get_db_session
from ..db.models import ClinicianProfileRow
from ..db.platform_models import CREDENTIAL_CONFIRMATION_SOURCES, PANEL_APPLICATION_STATUSES
from ..models import User
from ..models.audit import AuditAction
from ..services.audit_service import AuditService, get_audit_service
from ..settings import get_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from ..db.platform_models import CredentialConfirmationRow

# The credential tables live in the tenant schema with RLS keyed on
# ``app.current_user_id``, so the GUC is armed at router level before any
# handler reaches the record — the same shape supervision.py and compliance.py
# use.
router = APIRouter(
    prefix="/api/credentialing",
    tags=["credentialing"],
    dependencies=[Depends(get_tenant_context)],
)

DbSession = Annotated["Session", Depends(get_db_session)]
UserDep = Annotated[User, Depends(get_current_user)]
AuditDep = Annotated[AuditService, Depends(get_audit_service)]
SubscriptionExemptDep = Annotated[None, Depends(subscription_exempt)]
TenantDep = Annotated[TenantContext, Depends(get_tenant_context)]


class ChecklistFieldResponse(BaseModel):
    """One question, with everything the surface needs to render it."""

    key: str
    label: str
    section: str
    tier: str
    kind: str
    required: bool
    applies_to: str
    source: str | None
    help_text: str | None
    choices: list[str]
    #: Whether the record already holds an answer. Tier 0 renders a value with
    #: a confirm control either way; the other tiers use it to show what is
    #: left without implying anything is overdue.
    answered: bool
    #: What the record holds for this field right now, rendered for display.
    #: Tier 0 only — the tier that asks her to agree with a value rather than
    #: to type one. ``None`` means nothing is on file, which the card says out
    #: loud rather than showing an empty box as though it were an answer.
    current_value: str | None = None


class TierProgressResponse(BaseModel):
    tier: str
    answered: int
    required: int
    complete: bool


class ChecklistResponse(BaseModel):
    """The whole sitting."""

    supervised: bool
    prescriber: bool
    #: True once every question the billing pipeline needs has an answer. The
    #: honest finish line for a clinician who may never credential.
    claims_ready: bool
    progress: list[TierProgressResponse]
    fields: list[ChecklistFieldResponse]


class ConfirmationPayload(BaseModel):
    """Her answer to one pre-filled value."""

    source: str = Field(min_length=1, max_length=32)
    confirmed: bool
    presented_value: str | None = Field(default=None, max_length=2000)
    #: Required when ``confirmed`` is false: a value marked wrong is only
    #: useful with the right one beside it.
    correction: str | None = Field(default=None, max_length=2000)


class ConfirmationResponse(BaseModel):
    field_key: str
    source: str
    presented_value: str | None
    confirmed: bool
    correction: str | None
    confirmed_at: str


class ChecklistAnswersPayload(BaseModel):
    """The scalar answers that land on the clinician's identifier row.

    Only the unencrypted ones. SSN, date of birth and tax id are written
    through ``government_ids`` by a route that audits them, and are not
    accepted here.
    """

    supervision_status: str | None = Field(default=None, max_length=16)
    caqh_id: str | None = Field(default=None, max_length=32)
    business_structure: str | None = Field(default=None, max_length=40)
    sole_proprietor: bool | None = None
    type2_npi: str | None = Field(default=None, max_length=20)
    medicare_intent: bool | None = None
    medicaid_intent: bool | None = None


def _field_to_response(
    field: checklist.ChecklistField, *, answered: bool, current_value: str | None
) -> ChecklistFieldResponse:
    return ChecklistFieldResponse(
        key=field.key,
        label=field.label,
        section=field.section.value,
        tier=field.tier.value,
        kind=field.kind.value,
        required=field.required,
        applies_to=field.applies_to.value,
        source=field.source,
        help_text=field.help_text,
        choices=list(field.choices),
        answered=answered,
        current_value=current_value,
    )


def _confirmation_to_response(row: CredentialConfirmationRow) -> ConfirmationResponse:
    return ConfirmationResponse(
        field_key=row.field_key,
        source=row.source,
        presented_value=row.presented_value,
        confirmed=row.confirmed,
        correction=row.correction,
        confirmed_at=row.confirmed_at.isoformat(),
    )


def _who(
    session: Session, user_id: str, *, supervised: bool | None, prescriber: bool | None
) -> tuple[bool, bool]:
    """Which branch of the question set this clinician is on.

    Both are derived from the record and both can be overridden by the caller,
    because the wizard asks the fork before there is anything to derive it
    from: the answer to "are you independently licensed?" has to narrow the
    same page it was given on.
    """
    summary = government_ids.load_summary(session, user_id)
    if supervised is None:
        supervised = summary["supervision_status"] == "supervised"
    if prescriber is None:
        profile = session.get(ClinicianProfileRow, user_id)
        prescriber = bool(profile and profile.dea_number)
    return supervised, prescriber


@router.get("/checklist", response_model=ChecklistResponse)
def get_checklist(
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
    supervised: bool | None = None,
    prescriber: bool | None = None,
) -> ChecklistResponse:
    """The question set for this clinician, with what she has already answered."""
    is_supervised, is_prescriber = _who(
        session, user.id, supervised=supervised, prescriber=prescriber
    )
    answered = status.answered_keys(session, user.id)
    values = status.current_values(session, user.id)
    fields = checklist.applicable(
        checklist.CHECKLIST_FIELDS, supervised=is_supervised, prescriber=is_prescriber
    )
    progress = checklist.completion(answered, supervised=is_supervised, prescriber=is_prescriber)
    return ChecklistResponse(
        supervised=is_supervised,
        prescriber=is_prescriber,
        claims_ready=checklist.claims_ready(
            answered, supervised=is_supervised, prescriber=is_prescriber
        ),
        progress=[
            TierProgressResponse(
                tier=p.tier.value,
                answered=p.answered,
                required=p.required,
                complete=p.complete,
            )
            for p in progress
        ],
        fields=[
            _field_to_response(f, answered=f.key in answered, current_value=values.get(f.key))
            for f in fields
        ],
    )


@router.get("/checklist/confirmations", response_model=list[ConfirmationResponse])
def list_confirmations(
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> list[ConfirmationResponse]:
    """Every Tier-0 value she has confirmed or corrected."""
    return [_confirmation_to_response(r) for r in confirmations.list_for(session, user.id)]


@router.put("/checklist/confirmations/{field_key}", response_model=ConfirmationResponse)
def record_confirmation(
    field_key: str,
    payload: ConfirmationPayload,
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> ConfirmationResponse:
    """Record that she looked at a pre-filled value and said yes or no.

    Idempotent per field: confirming again replaces the earlier answer, because
    the question is "is this right now" rather than a history of what she was
    shown.
    """
    field = next((f for f in checklist.CHECKLIST_FIELDS if f.key == field_key), None)
    if field is None or field.tier is not checklist.Tier.CONFIRM:
        raise NotFoundError(f"No Tier-0 field named {field_key!r}")

    try:
        row = confirmations.record(
            session,
            user.id,
            field_key=field_key,
            source=payload.source,
            confirmed=payload.confirmed,
            presented_value=payload.presented_value,
            correction=payload.correction,
        )
    except (confirmations.CorrectionRequiredError, confirmations.UnknownSourceError) as exc:
        raise BadRequestError(str(exc)) from exc

    session.commit()
    return _confirmation_to_response(row)


@router.patch("/checklist/answers")
def save_checklist_answers(
    payload: ChecklistAnswersPayload,
    request: Request,
    user: UserDep,
    session: DbSession,
    audit: AuditDep,
    _exempt: SubscriptionExemptDep,
) -> dict[str, object]:
    """Save the scalar answers, leaving anything unmentioned alone.

    Partial by design: the checklist is meant to be left and resumed, so a request
    carrying one field must not blank the rest. Writes go through
    ``government_ids`` rather than onto the row, because that row has one
    writer and a second would race it.
    """
    patch = payload.model_dump(exclude_unset=True)
    if not patch:
        raise BadRequestError("No answers in the request.")

    summary = government_ids.update_identifiers(session, user, audit, patch, request=request)
    session.commit()
    return summary


@router.get("/checklist/sources", response_model=list[str])
def list_confirmation_sources(_exempt: SubscriptionExemptDep) -> list[str]:
    """The provenance vocabulary, so the surface never invents a label."""
    return list(CREDENTIAL_CONFIRMATION_SOURCES)


class NppesLookupResponse(BaseModel):
    """What the registry said about one NPI.

    ``found`` false is an ordinary answer, not an error: people mistype a
    ten-digit number, and a registry that has never heard of it is telling us
    something useful. The screen asks her to check the number rather than
    showing a failure.
    """

    npi: str
    found: bool
    legal_name: str | None = None
    credential: str | None = None
    taxonomy_code: str | None = None
    taxonomy_description: str | None = None
    address_line1: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    #: Self-reported to the registry and never checked against a board. A value
    #: to put in front of her, not evidence that anybody is licensed.
    license_number: str | None = None
    license_state: str | None = None
    #: False for a deactivated NPI, which still answers a lookup.
    active: bool = True
    #: 1 individual, 2 organisation. Lets the screen say "that is your
    #: practice's NPI, not yours" instead of confirming the wrong one.
    entity_type: int | None = None
    #: A Tier-1 question the registry has already answered. None when it has
    #: not — which is common, and not the same as "no".
    sole_proprietor: bool | None = None


class NppesMatch(BaseModel):
    """One provider a name search turned up, in the shape a row renders.

    Credential, taxonomy and city are all here because a name alone does not
    identify anybody: "Amanda Nicholson" is five people in five states and
    three of them are mental health. These are the facts that let her pick
    herself out of that list.
    """

    npi: str
    legal_name: str | None = None
    credential: str | None = None
    taxonomy_code: str | None = None
    taxonomy_description: str | None = None
    city: str | None = None
    state: str | None = None
    entity_type: int | None = None
    active: bool = True


class NppesSearchResponse(BaseModel):
    matches: list[NppesMatch]
    #: True when the registry returned as many as we asked for, so there may be
    #: more behind them. The screen says "narrow it down" rather than implying
    #: the list is everybody.
    truncated: bool


@router.get("/nppes", response_model=NppesSearchResponse)
def search_npi(
    _user: UserDep,
    _exempt: SubscriptionExemptDep,
    last_name: str,
    first_name: str | None = None,
    state: str | None = None,
) -> NppesSearchResponse:
    """Find a provider by name, for someone who cannot recall ten digits.

    Same posture as the single lookup: public directory, no PHI, nothing
    written. Surname is required because the registry will happily return the
    world otherwise; state is optional but does the real work, taking a common
    name from dozens of people down to one.
    """
    if not last_name.strip():
        raise BadRequestError("A surname is needed to search")

    try:
        providers = nppes.search(
            last_name=last_name,
            first_name=first_name,
            state=state,
            base_url=get_settings().nppes_base_url,
        )
    except nppes.NppesUnavailableError as exc:
        raise ServiceUnavailableError("The NPI registry is not answering right now") from exc

    return NppesSearchResponse(
        matches=[
            NppesMatch(
                npi=p.npi,
                legal_name=p.legal_name,
                credential=p.credential,
                taxonomy_code=p.taxonomy_code,
                taxonomy_description=p.taxonomy_description,
                city=p.city,
                state=p.state,
                entity_type=p.entity_type,
                active=p.active,
            )
            for p in providers
        ],
        truncated=len(providers) >= nppes.SEARCH_LIMIT,
    )


@router.get("/nppes/{npi}", response_model=NppesLookupResponse)
def look_up_npi(
    npi: str,
    _user: UserDep,
    _exempt: SubscriptionExemptDep,
) -> NppesLookupResponse:
    """Look one NPI up in the public NPI registry.

    No audit entry, deliberately: NPPES is a public directory, the record is
    the clinician's own, and nothing here reads or writes a patient. Adding an
    audit row would put a non-PHI lookup in the stream a compliance officer
    reads for disclosures, which makes that stream harder to trust, not easier.

    Nothing is written. The answer is presented for her to confirm, and the
    confirmation is what promotes it onto her record — see the Tier-0 design.
    """
    if not nppes.is_well_formed(npi):
        raise BadRequestError("An NPI is ten digits")

    try:
        provider = nppes.look_up(npi, base_url=get_settings().nppes_base_url)
    except nppes.NppesUnavailableError as exc:
        raise ServiceUnavailableError("The NPI registry is not answering right now") from exc

    if provider is None:
        return NppesLookupResponse(npi=npi, found=False)

    return NppesLookupResponse(
        npi=provider.npi,
        found=True,
        legal_name=provider.legal_name,
        credential=provider.credential,
        taxonomy_code=provider.taxonomy_code,
        taxonomy_description=provider.taxonomy_description,
        address_line1=provider.address_line1,
        city=provider.city,
        state=provider.state,
        postal_code=provider.postal_code,
        license_number=provider.license_number,
        license_state=provider.license_state,
        active=provider.active,
        entity_type=provider.entity_type,
        sole_proprietor=provider.sole_proprietor,
    )


# ---------------------------------------------------------------------------
# Panel applications
# ---------------------------------------------------------------------------


class PanelApplicationResponse(BaseModel):
    """One application to join a payer's panel, as she needs to read it."""

    id: str
    #: ``None`` when the payer has since been removed from her practice.
    payer_name: str | None
    status: str
    #: ``"therapist"`` when the next move is hers. The screen leads on this.
    action_owner: str
    #: ``"clinician"`` for a row she filed and may change; ``"operator"``
    #: for one filed for her, which is read-only to her.
    filed_by: str
    #: Whether this row counts toward ``needs_you``, so the screen groups by
    #: the same rule the count uses.
    needs_you: bool
    #: What it is waiting for, in her words. Written for her when the owner is
    #: hers, so it is shown verbatim rather than mapped through a status label.
    awaiting: str | None = None
    due_at: datetime | None = None
    reference: str | None = None
    submitted_at: datetime | None = None
    effective_at: datetime | None = None
    notes: str | None = None
    #: Days since it went in, or ``None`` if it has not been submitted yet.
    #: This is the answer to the question she actually has, which is whether
    #: the silence means something is wrong — "in review" alone does not say.
    days_since_submitted: int | None = None


class PanelApplicationsResponse(BaseModel):
    """Every application, with the one number the screen leads on.

    ``needs_you`` is reported rather than left to the caller to count, so the
    screen and any reminder built on this cannot disagree about whether she
    owes anything. Zero is a meaningful answer and the screen says so out
    loud: a clinician who owes nothing should be told that, not shown an empty
    table and left to infer it.
    """

    data: list[PanelApplicationResponse]
    needs_you: int


class PanelApplicationUpdate(BaseModel):
    """What she may change on an application she filed.

    ``extra="forbid"`` so a request naming ``filed_by``, ``action_owner`` or
    ``awaiting`` is refused rather than quietly dropped.
    """

    model_config = {"extra": "forbid"}

    status: str | None = None
    reference: str | None = Field(default=None, max_length=80)
    submitted_at: AwareDatetime | None = None
    effective_at: AwareDatetime | None = None
    due_at: AwareDatetime | None = None
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("status")
    @classmethod
    def _known_status(cls, value: str | None) -> str | None:
        if value is not None and value not in PANEL_APPLICATION_STATUSES:
            raise ValueError(f"Unknown status {value!r}")
        return value


class PanelApplicationCreate(PanelApplicationUpdate):
    """An application she filed herself, against one of her practice's payers."""

    payer_id: uuid.UUID
    status: str = "submitted"


def _application_response(
    application: panels.PanelApplication, now: datetime
) -> PanelApplicationResponse:
    row = application.row
    return PanelApplicationResponse(
        id=row.id,
        payer_name=application.payer_name,
        status=row.status,
        action_owner=row.action_owner,
        filed_by=row.filed_by,
        needs_you=application.needs_her(now),
        awaiting=row.awaiting,
        due_at=row.due_at,
        reference=row.reference,
        submitted_at=row.submitted_at,
        effective_at=row.effective_at,
        notes=row.notes,
        days_since_submitted=application.days_since_submitted(now),
    )


def _own_application(
    session: Session, user_id: str, application_id: str
) -> panels.PanelApplication:
    found = panels.get_own(session, user_id, application_id)
    if found is None:
        raise NotFoundError("No such application.")
    return found


@router.get("/panel-applications", response_model=PanelApplicationsResponse)
def list_panel_applications(
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> PanelApplicationsResponse:
    """Where each of her panel applications stands, hers to act on first.

    Her own only. The table is row-scoped by ``user_id`` and the GUC is armed
    at router level, so the policy would refuse a colleague's rows even if this
    query asked for them — the explicit ``user.id`` is the same answer stated
    twice rather than a second mechanism.
    """
    now = datetime.now(UTC)
    data = [_application_response(app, now) for app in panels.list_for(session, user.id)]
    return PanelApplicationsResponse(data=data, needs_you=sum(1 for app in data if app.needs_you))


@router.post("/panel-applications", response_model=PanelApplicationResponse, status_code=201)
def create_panel_application(
    payload: PanelApplicationCreate,
    user: UserDep,
    tenant: TenantDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> PanelApplicationResponse:
    """Add an application she filed herself."""
    if tenant.practice_id is None:
        raise BadRequestError("Your account is not part of a practice yet.")
    now = datetime.now(UTC)
    try:
        created = panels.create(
            session,
            user_id=user.id,
            practice_id=tenant.practice_id,
            fields=payload.model_dump(exclude_none=True),
            now=now,
        )
    except panels.UnknownPayerError as exc:
        raise BadRequestError("Choose one of your practice's payers.") from exc
    session.commit()
    return _application_response(created, now)


@router.patch("/panel-applications/{application_id}", response_model=PanelApplicationResponse)
def update_panel_application(
    application_id: uuid.UUID,
    payload: PanelApplicationUpdate,
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> PanelApplicationResponse:
    """Change an application she filed. Two tabs editing one row: the last save wins."""
    fields = payload.model_dump(exclude_unset=True)
    if fields.get("status", "") is None:
        raise BadRequestError("An application needs a status.")
    application = _own_application(session, user.id, str(application_id))
    now = datetime.now(UTC)
    try:
        panels.update(session, application, fields, now)
    except panels.OperatorFiledError as exc:
        raise ForbiddenError(_OPERATOR_FILED) from exc
    session.commit()
    return _application_response(application, now)


@router.delete("/panel-applications/{application_id}", status_code=204)
def delete_panel_application(
    application_id: uuid.UUID,
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> None:
    """Remove an application she filed."""
    application = _own_application(session, user.id, str(application_id))
    try:
        panels.remove(session, application)
    except panels.OperatorFiledError as exc:
        raise ForbiddenError(_OPERATOR_FILED) from exc
    session.commit()


_OPERATOR_FILED = "This application was filed for you, so only the person running it can change it."


# ---------------------------------------------------------------------------
# Payer authorisation
# ---------------------------------------------------------------------------


class PayerAuthorizationStatus(BaseModel):
    """Whether Pablo may act for her with payers, and under what.

    ``available`` is reported separately from ``signed`` because they fail
    differently. A deployment that bundles no document has nobody to authorise
    and the screen should say nothing at all; a clinician who has not signed
    one that IS bundled should be asked. Collapsing the two would show a
    self-hoster a signature request for a service she is not buying.
    """

    #: False when this deployment bundles no authorisation document.
    available: bool
    #: The version she would be signing.
    current_version: str | None = None
    signed: bool
    signed_version: str | None = None
    signed_at: datetime | None = None
    signed_name: str | None = None
    #: True when she signed an earlier version and a newer one is in force.
    #: Distinct from never having signed: she agreed once, and what changed is
    #: our wording, so the ask is different and the screen should say which.
    superseded: bool = False


class SignPayerAuthorizationPayload(BaseModel):
    """Her signature."""

    #: The version she was shown. Sent back rather than assumed so a document
    #: published while she was reading cannot be signed without her seeing it.
    version: str = Field(min_length=1, max_length=20)
    #: Typed by her, and stored as given. Not validated against her legal name:
    #: refusing "Dr. A. Rivera" because the record says "Ana Rivera" would be
    #: the product arguing with a signature.
    signed_name: str = Field(min_length=1, max_length=200)
    accepted: bool


#: These routes speak for ONE of the two documents: the narrow permission to
#: sign her name to a payer's form. The services agreement is the other, and it
#: gets its own surface when counsel has settled its text — deliberately not
#: this one, because a single screen reporting "signed" for two documents that
#: authorise different things is how a gate ends up open on the wrong one.
_ROUTE_KIND = authorization.CREDENTIALING_AUTHORIZATION


def _authorization_status(session: Session, user_id: str) -> PayerAuthorizationStatus:
    version = authorization.current_version(_ROUTE_KIND)
    if not version:
        return PayerAuthorizationStatus(available=False, signed=False)

    live = authorization.in_force(session, user_id, _ROUTE_KIND)
    if live is not None:
        return PayerAuthorizationStatus(
            available=True,
            current_version=version,
            signed=True,
            signed_version=live.version,
            signed_at=live.signed_at,
            signed_name=live.signed_name,
        )

    # Not signed under the current version — but she may have signed an older
    # one, which is a different conversation from never having signed.
    previous = next(
        (
            row
            for row in authorization.signatures_for(session, user_id, _ROUTE_KIND)
            if row.revoked_at is None
        ),
        None,
    )
    return PayerAuthorizationStatus(
        available=True,
        current_version=version,
        signed=False,
        signed_version=previous.version if previous else None,
        signed_at=previous.signed_at if previous else None,
        signed_name=previous.signed_name if previous else None,
        superseded=previous is not None,
    )


@router.get("/payer-authorization", response_model=PayerAuthorizationStatus)
def get_payer_authorization(
    user: UserDep,
    session: DbSession,
    _exempt: SubscriptionExemptDep,
) -> PayerAuthorizationStatus:
    """Whether Pablo may apply to panels for her, and under which version."""
    return _authorization_status(session, user.id)


@router.get("/payer-authorization/document", response_model=str)
def read_payer_authorization(
    _user: UserDep,
    _exempt: SubscriptionExemptDep,
    version: str | None = None,
) -> str:
    """The text she is being asked to sign, or an earlier version she signed.

    Served from disk rather than from her signed row, because this is also what
    an unsigned clinician reads before deciding. What she already signed is
    kept verbatim on her row and is the authority for anything already done
    under it; this endpoint is for reading, not for proving.
    """
    wanted = version or authorization.current_version(_ROUTE_KIND)
    if not wanted:
        raise NotFoundError("This deployment bundles no payer authorisation.")
    text = authorization.read_version(wanted, _ROUTE_KIND)
    if text is None:
        raise NotFoundError(f"No payer authorisation version {wanted}.")
    return text


@router.post("/payer-authorization", response_model=PayerAuthorizationStatus)
def sign_payer_authorization(
    payload: SignPayerAuthorizationPayload,
    http_request: Request,
    user: UserDep,
    session: DbSession,
    # Spelled out rather than using the AuditDep alias above, and deliberately.
    # check_route_audit.py matches the annotation TEXT, so the alias would hide
    # the fact that this route audits and land it in the exempt list instead —
    # an audited route filed under "does not audit" is the one shape of entry
    # that list must never accumulate.
    audit: AuditService = Depends(get_audit_service),
    _exempt: SubscriptionExemptDep = None,
) -> PayerAuthorizationStatus:
    """Record her signature, with the text she was shown kept beside it.

    Audited. This is the moment Pablo acquires authority to act for her with
    third parties, which is precisely the kind of event that has to be
    answerable for later.
    """
    if not payload.accepted:
        raise BadRequestError("The authorisation has to be accepted to be signed.")

    try:
        row = authorization.sign(
            session,
            user.id,
            version=payload.version,
            signed_name=payload.signed_name.strip(),
            at=datetime.now(UTC),
            kind=_ROUTE_KIND,
        )
    except authorization.UnknownVersionError as exc:
        raise NotFoundError(str(exc)) from exc

    audit.log_onboarding_milestone(
        AuditAction.PAYER_AUTHORIZATION_SIGNED,
        user,
        http_request,
        # Which document, not only which version. Once there are two, an entry
        # naming a bare date cannot say what she actually authorised.
        changes={"kind": row.kind, "version": row.version},
    )
    session.commit()
    return _authorization_status(session, user.id)


@router.delete("/payer-authorization", response_model=PayerAuthorizationStatus)
def revoke_payer_authorization(
    http_request: Request,
    user: UserDep,
    session: DbSession,
    #: Spelled out for the same reason as the signing route above.
    audit: AuditService = Depends(get_audit_service),
    _exempt: SubscriptionExemptDep = None,
) -> PayerAuthorizationStatus:
    """Withdraw it.

    Never an error, even when there is nothing to withdraw: she is telling us
    to stop acting for her, and the honest answer to "you already had" is the
    same state she was asking for.
    """
    withdrawn = authorization.revoke(session, user.id, at=datetime.now(UTC))
    if withdrawn:
        audit.log_onboarding_milestone(
            AuditAction.PAYER_AUTHORIZATION_REVOKED,
            user,
            http_request,
            changes={"withdrawn": str(withdrawn)},
        )
    session.commit()
    return _authorization_status(session, user.id)
