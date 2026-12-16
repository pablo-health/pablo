# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Keeping an issued Good Faith Estimate current, on a real practice schema.

The re-issue sweep, the draft that follows the schedule until edited, billed so far, and the
portal's acknowledgement and request. Fixtures are the ones the estimate's own tests use.
"""

from __future__ import annotations

import contextlib
import itertools
import uuid
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from app.claims import good_faith_estimate_records as records
from app.claims import good_faith_estimate_upkeep as upkeep
from app.db.good_faith_estimate_models import GoodFaithEstimateRow
from app.db.models import AppointmentRow, PatientChargeRow, PatientRow
from app.inbox.registry import InboxContext
from app.inbox.sources import good_faith_estimates as source_module
from app.models.audit import AuditAction
from app.routes import good_faith_estimates as routes
from app.settings import Settings, get_settings
from sqlalchemy import Engine, select, text, update

from tests_integration.api import test_good_faith_estimates as estimate_tests
from tests_integration.api.test_enrollment_task_routes import (  # noqa: F401 — fixtures, used by name
    _SCHEMA,
    _encryption_key,
    engine,
)
from tests_integration.api.test_good_faith_estimates import (
    _BOOKED_ON,
    _TZ,
    _USER_ID,
    _book,
    _issue,
    _ny,
    _patient,
    _type,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

# The estimate tests' own fixtures, so both files build the same practice.
session = estimate_tests.session
api = estimate_tests.api


@pytest.fixture(autouse=True)
def _fresh_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test books from 8am again; the shared counter would run past midnight."""
    monkeypatch.setattr(estimate_tests, "_MINUTES", itertools.count())


def _issued(session: Session, patient: str, start: date, end: date, *, packet: bool = False) -> str:
    estimate_id = records.create_draft(
        session,
        records.DraftFields(
            patient_id=patient,
            trigger="packet" if packet else "scheduled",
            period_start=start,
            period_end=end,
            lines=[records.EstimateLine("Therapy", "90837", 15000, 4)],
        ),
        _BOOKED_ON,
    )
    row = session.get(GoodFaithEstimateRow, estimate_id)
    assert row is not None
    _issue(session, row, _BOOKED_ON)
    if packet:
        row.delivered_via = "packet_signature"
    session.flush()
    return str(estimate_id)


def _reissues(session: Session, patient: str) -> list[GoodFaithEstimateRow]:
    return [r for r in records.list_for_patient(session, patient) if r.trigger == "reissue"]


def _reconcile(session: Session, now: datetime) -> list[str]:
    made = upkeep.reconcile_all(session, now=now, tz=_TZ)
    session.flush()
    return made


# ---------------------------------------------------------------------------
# Period ending
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("packet", [False, True])
def test_a_period_ending_in_20_days_with_visits_after_it_is_renewed_once(
    session: Session, monkeypatch: pytest.MonkeyPatch, packet: bool
) -> None:
    monkeypatch.setattr(source_module, "get_db_session", lambda: session)
    type_id = _type(session)
    staying, leaving = _patient(session), _patient(session)
    _book(session, staying, type_id, date(2027, 3, 8), weeks=12)  # through May 24
    _book(session, leaving, type_id, date(2027, 4, 9), weeks=4)  # last visit on the end day
    end = date(2027, 4, 30)
    for who in (staying, leaving):
        _issued(session, who, date(2027, 3, 8), end, packet=packet)

    first = _reconcile(session, _ny(date(2027, 4, 10), 9))  # 20 days before the end
    assert _reconcile(session, _ny(date(2027, 4, 11), 9)) == []
    [draft] = _reissues(session, staying)
    assert first == [draft.id]
    assert (draft.status, draft.reissue_reason, draft.due_by) == ("draft", "period_ending", end)
    assert draft.line_items[0]["unit_cents"] == 15000
    assert _reissues(session, leaving) == []

    [item] = source_module.GoodFaithEstimateSource().list_open(
        InboxContext(user_id=_USER_ID, now=_BOOKED_ON)
    )
    assert item.source_id == draft.id
    assert item.href == f"/dashboard/patients/{staying}?tab=estimate"
    assert item.context == {"due_by": "2027-04-30", "reason": "period_ending"}

    records.void(draft, _BOOKED_ON)  # set aside: the job does not renew it again
    assert _reconcile(session, _ny(date(2027, 4, 12), 9)) == []


def test_a_period_ending_further_out_is_not_renewed_yet(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=12)
    _issued(session, patient, date(2027, 3, 8), date(2027, 4, 30))
    assert _reconcile(session, _ny(date(2027, 3, 30), 9)) == []  # 31 days out


# ---------------------------------------------------------------------------
# A change under an issued estimate
# ---------------------------------------------------------------------------


def _change(session: Session, kind: str, patient: str) -> None:
    if kind == "fee_changed":
        session.execute(update(PatientRow).where(PatientRow.id == patient).values(rate_cents=17500))
    elif kind == "frequency_changed":
        session.execute(
            update(AppointmentRow)
            .where(AppointmentRow.patient_id == patient)
            .values(recurrence_rule="FREQ=WEEKLY;INTERVAL=2")
        )
    else:
        new_type = _type(session, cpt="90834", name="Shorter")
        session.execute(
            update(AppointmentRow)
            .where(AppointmentRow.patient_id == patient)
            .values(appointment_type_id=new_type)
        )
    session.flush()


@pytest.mark.parametrize("reason", ["fee_changed", "frequency_changed", "services_changed"])
def test_a_change_opens_one_reissue_and_a_second_keeps_the_first_due_by(
    session: Session, api: dict[str, Any], monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setattr(routes, "utc_now", lambda: _BOOKED_ON)
    client: TestClient = api["client"]
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=12)
    base = f"/api/patients/{patient}/good-faith-estimates"
    old = client.post(base, json={}).json()["id"]
    assert client.post(f"{base}/{old}/issue").status_code == 200  # records what it was issued on

    _change(session, reason, patient)
    assert len(_reconcile(session, _ny(date(2027, 3, 1), 9))) == 1  # Monday: due Thursday
    _change(session, "fee_changed" if reason != "fee_changed" else "services_changed", patient)
    assert _reconcile(session, _ny(date(2027, 3, 2), 9)) == []
    [draft] = _reissues(session, patient)
    assert draft.due_by == date(2027, 3, 4)
    assert draft.reissue_reason != reason  # the second change names itself

    now = upkeep.prefill(upkeep._series(session, patient, _BOOKED_ON, _TZ), date(2027, 3, 1))
    assert draft.line_items != now["line_items"]  # drafted before the second change
    reissued = client.post(f"{base}/{draft.id}/issue")
    assert reissued.status_code == 200, reissued.text
    session.expire_all()
    assert session.get(GoodFaithEstimateRow, draft.id).line_items == now["line_items"]  # type: ignore[union-attr]
    statuses = {r.id: r.status for r in records.list_for_patient(session, patient)}
    assert statuses == {old: "superseded", draft.id: "issued"}


def test_a_reissue_set_aside_is_not_reopened_by_the_same_change(session: Session) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=12)
    _issued(session, patient, date(2027, 3, 8), date(2027, 5, 30))
    assert _reconcile(session, _ny(date(2027, 3, 1), 9)) == []  # first sight records the schedule
    _change(session, "fee_changed", patient)
    _reconcile(session, _ny(date(2027, 3, 1), 9))
    session.execute(  # the clinician sets it aside; the same fee does not reopen it
        update(GoodFaithEstimateRow)
        .where(GoodFaithEstimateRow.trigger == "reissue")
        .values(status="void")
    )
    assert _reconcile(session, _ny(date(2027, 3, 2), 9)) == []


# ---------------------------------------------------------------------------
# The draft follows the schedule until edited; billed so far
# ---------------------------------------------------------------------------


def test_an_unedited_reissue_follows_the_fee_and_an_edited_one_does_not(
    session: Session, api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "utc_now", lambda: _BOOKED_ON)
    client: TestClient = api["client"]
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=12)
    draft = upkeep.request_reissue(session, patient, _BOOKED_ON, _TZ)
    url = f"/api/patients/{patient}/good-faith-estimates/{draft}"

    def fee() -> int:
        body = client.get(url).json()
        assert body["billed_cents"] is None  # billed so far is for an issued estimate
        return body["line_items"][0]["unit_cents"]

    assert fee() == 15000
    session.execute(update(PatientRow).where(PatientRow.id == patient).values(rate_cents=17500))
    assert fee() == 17500
    edited = client.patch(url, json={"diagnosis_codes": ["F41.1"]})
    assert edited.status_code == 200, edited.text
    session.execute(update(PatientRow).where(PatientRow.id == patient).values(rate_cents=20000))
    assert fee() == 17500


@pytest.fixture
def charges(engine: Engine) -> Iterator[None]:  # noqa: F811 — the imported fixture
    yield
    with engine.connect() as conn:
        conn.execute(text(f"TRUNCATE {_SCHEMA}.patient_charges"))
        conn.commit()


def _owed(session: Session, patient: str, cents: int, visit: str | None, posted: date) -> None:
    session.add(
        PatientChargeRow(
            id=str(uuid.uuid4()),
            patient_id=patient,
            appointment_id=visit,
            kind="patient_resp",
            amount_cents=cents,
            status="succeeded",
            created_by_user_id=_USER_ID,
            created_at=_ny(posted, 12),
        )
    )
    session.flush()


@pytest.mark.usefixtures("charges")
@pytest.mark.parametrize(("extra", "over"), [(29_900, False), (30_000, True)])
def test_billed_so_far_counts_charges_for_visits_inside_the_period(
    session: Session, api: dict[str, Any], extra: int, over: bool
) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=3)
    estimate = _issued(session, patient, date(2027, 3, 8), date(2027, 3, 31))  # total $600
    visits = session.execute(
        select(AppointmentRow.id)
        .where(AppointmentRow.patient_id == patient)
        .order_by(AppointmentRow.start_at)
    ).scalars()
    first = next(iter(visits))
    _owed(session, patient, 60_000, first, posted=date(2027, 4, 20))  # visit inside, posted later
    _owed(session, patient, extra, None, posted=date(2027, 3, 20))  # no visit, posted inside
    _owed(session, patient, 99_999, None, posted=date(2027, 4, 2))  # outside the period
    body = api["client"].get(f"/api/patients/{patient}/good-faith-estimates/{estimate}").json()
    assert (body["billed_cents"], body["over_by_300"]) == (60_000 + extra, over)


# ---------------------------------------------------------------------------
# The portal
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _as_clinician(session: Session) -> Iterator[tuple[Any, str, str]]:
    """Stands in for the second, clinician-armed session; commits stay in the test's transaction."""

    class _Flushing:
        def __getattr__(self, name: str) -> Any:
            return getattr(session, name)

        def commit(self) -> None:
            session.flush()

    yield _Flushing(), _USER_ID, "p"


def _portal(api: dict[str, Any], monkeypatch: pytest.MonkeyPatch, *, enabled: bool) -> None:
    monkeypatch.setattr(routes, "clinician_session", lambda _patient: _as_clinician(api["session"]))
    settings = Settings(enable_patient_portal=enabled)
    api["client"].app.dependency_overrides[get_settings] = lambda: settings


@pytest.fixture
def portal_api(session: Session, api: dict[str, Any]) -> dict[str, Any]:
    return {**api, "session": session}


@pytest.mark.parametrize(("enabled", "via"), [(True, "portal"), (False, "clinician")])
def test_issue_goes_to_the_portal_when_it_is_on(
    session: Session,
    portal_api: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    via: str,
) -> None:
    _portal(portal_api, monkeypatch, enabled=enabled)
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8))
    base = f"/api/patients/{patient}/good-faith-estimates"
    estimate = portal_api["client"].post(base, json={}).json()["id"]
    assert portal_api["client"].post(f"{base}/{estimate}/issue").status_code == 200
    assert portal_api["client"].get(f"{base}/{estimate}").json()["delivered_via"] == via


def test_the_client_acknowledges_their_own_estimate_once(
    session: Session, portal_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _portal(portal_api, monkeypatch, enabled=True)
    client: TestClient = portal_api["client"]
    pat, quinn = _patient(session), _patient(session)
    estimates, type_id = {}, _type(session)
    for who in (pat, quinn):
        _book(session, who, type_id, date(2027, 3, 8))
        base = f"/api/patients/{who}/good-faith-estimates"
        estimates[who] = client.post(base, json={}).json()["id"]
        client.post(f"{base}/{estimates[who]}/issue")

    portal_api["acting"]["patient"] = pat
    first = client.post(f"/api/patient/good-faith-estimates/{estimates[pat]}/acknowledge")
    assert first.status_code == 200, first.text
    again = client.post(f"/api/patient/good-faith-estimates/{estimates[pat]}/acknowledge")
    assert again.json()["acknowledged_at"] == first.json()["acknowledged_at"] is not None
    refused = client.post(f"/api/patient/good-faith-estimates/{estimates[quinn]}/acknowledge")
    assert refused.status_code == 404
    session.expire_all()
    assert session.get(GoodFaithEstimateRow, estimates[quinn]).acknowledged_at is None  # type: ignore[union-attr]
    acks = [
        e
        for e in portal_api["audit"].all()
        if str(e.action) == AuditAction.GOOD_FAITH_ESTIMATE_ACKNOWLEDGED
    ]
    assert len(acks) == 1


def test_the_client_requests_a_new_estimate_once_while_one_is_pending(
    session: Session, portal_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _portal(portal_api, monkeypatch, enabled=True)
    monkeypatch.setattr(source_module, "get_db_session", lambda: session)
    monkeypatch.setattr(routes, "utc_now", lambda: _BOOKED_ON)  # Monday
    client: TestClient = portal_api["client"]
    pat, quinn = _patient(session), _patient(session)
    _book(session, pat, _type(session), date(2027, 3, 8), weeks=4)

    portal_api["acting"]["patient"] = pat
    assert client.post("/api/patient/good-faith-estimates/request").status_code == 204
    assert client.post("/api/patient/good-faith-estimates/request").status_code == 204
    [draft] = _reissues(session, pat)
    assert (draft.reissue_reason, draft.due_by) == ("client_request", date(2027, 3, 4))
    assert draft.requested_at == _BOOKED_ON
    assert _reissues(session, quinn) == []
    items = source_module.GoodFaithEstimateSource().list_open(
        InboxContext(user_id=_USER_ID, now=_BOOKED_ON)
    )
    assert [i.source_id for i in items] == [draft.id]
    assert client.get("/api/patient/good-faith-estimates").json()["data"] == []  # a draft


def test_a_request_while_a_later_reissue_is_pending_brings_the_due_by_in(
    session: Session,
) -> None:
    patient = _patient(session)
    _book(session, patient, _type(session), date(2027, 3, 8), weeks=12)
    _issued(session, patient, date(2027, 3, 8), date(2027, 4, 30))
    _reconcile(session, _ny(date(2027, 4, 10), 9))  # period_ending, due April 30
    upkeep.request_reissue(session, patient, _ny(date(2027, 4, 12), 9), _TZ)  # a Monday
    [draft] = _reissues(session, patient)
    assert (draft.reissue_reason, draft.due_by) == ("client_request", date(2027, 4, 15))
    assert draft.due_by - date(2027, 4, 12) == timedelta(days=3)
