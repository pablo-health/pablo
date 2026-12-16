# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The stand-in clearinghouse's eligibility, read through the real vendor adapter.

What the batch proof relies on: each scenario prefix, with a per-run tag
appended, gets its own answer; a batch settles on its second status read;
payer search finds one administrator and not the other.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from app.claims.credentials import ClearinghouseCredentials
from app.claims.eligibility import summarize_271
from app.claims.stedi import StediClearinghouseClient
from app.models.eligibility_refresh import BatchCheck
from app.models.eligibility_wire import (
    EligibilityEncounter,
    EligibilityProvider,
    EligibilityRequest,
    EligibilitySubscriber,
)
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import fake_clearinghouse
import fake_clearinghouse_eligibility as fake

if TYPE_CHECKING:
    from collections.abc import Iterator

    from app.models.eligibility import EligibilitySummary

_TAG = "R7Q2"
_NOW = datetime(2027, 1, 4, 14, 0, tzinfo=UTC)


@pytest.fixture
def client() -> Iterator[StediClearinghouseClient]:
    credentials = ClearinghouseCredentials(
        api_key="test_placeholder", mode="test", base_url="http://testserver"
    )
    with TestClient(fake_clearinghouse.app) as http:
        http.post("/_fake/reset")
        yield StediClearinghouseClient(credentials, client=http)
        http.post("/_fake/reset")


def _request(member_id: str, service_type: str = "MH", payer: str = "87726") -> EligibilityRequest:
    return EligibilityRequest(
        tradingPartnerServiceId=payer,
        provider=EligibilityProvider(npi="1999999984", organizationName="Test Practice"),
        subscriber=EligibilitySubscriber(
            memberId=member_id, firstName="Pat", lastName="Client", dateOfBirth="19800101"
        ),
        encounter=EligibilityEncounter(serviceTypeCodes=[service_type]),
    )


def _batch(
    client: StediClearinghouseClient, requests: dict[str, EligibilityRequest]
) -> dict[str, EligibilitySummary]:
    checks = [BatchCheck(check_id=k, request=r) for k, r in requests.items()]
    batch_id = client.submit_eligibility_batch(checks, name="run-1-0")
    assert client.poll_eligibility_batch(batch_id).finished is False
    poll = client.poll_eligibility_batch(batch_id)
    assert poll.finished is True
    summaries = {}
    for result in poll.results:
        assert result.response is not None
        summaries[result.check_id] = summarize_271(result.response, checked_at=_NOW)
    return summaries


def test_the_longest_prefix_wins() -> None:
    assert fake.scenario_for(f"CARVEOUTNOADMIN{_TAG}") == "CARVEOUTNOADMIN"
    assert fake.scenario_for(f"CARVEOUT{_TAG}") == "CARVEOUT"
    assert fake.scenario_for("SOMEONEELSE") is None


def test_each_scenario_answers_as_listed(client: StediClearinghouseClient) -> None:
    got = _batch(
        client,
        {p: _request(f"{p}{_TAG}") for p in fake.SCENARIOS} | {"PLAIN": _request(f"PLAIN{_TAG}")},
    )

    assert got["ACTIVECOPAY"].status == "active"
    assert got["ACTIVECOPAY"].deductible_remaining_cents is not None
    assert got["ACTIVECOPAY"].copay_cents == 1500
    assert got["PLAIN"].copay_cents is None
    assert got["PLAIN"].status == "active"
    assert got["INACTIVE"].status == "inactive"
    assert got["AAA72"].status == "error"
    assert [e.code for e in got["AAA72"].aaa_errors] == ["72"]
    assert got["PLANCHANGED"].plan_name != got["ACTIVECOPAY"].plan_name
    assert got["THINMH"].status == "active"
    assert got["THINMH"].copay_cents is None
    assert got["THINMH"].coinsurance_pct is None
    assert got["THINMH"].deductible_remaining_cents is None
    assert got["PRIORAUTH"].requires_authorization is True
    assert not got["ACTIVECOPAY"].requires_authorization
    carveout = got["CARVEOUT"].carveout_administrator
    assert carveout is not None
    assert carveout.name == fake.ADMINISTRATOR
    unlisted = got["CARVEOUTNOADMIN"].carveout_administrator
    assert unlisted is not None
    assert unlisted.name == fake.UNLISTED_ADMINISTRATOR


def test_the_follow_up_passes_answer(client: StediClearinghouseClient) -> None:
    got = _batch(
        client,
        {
            "thin-cf": _request(f"THINMH{_TAG}", "CF"),
            "thin-a6": _request(f"THINMH{_TAG}", "A6"),
            "admin": _request(f"BHCARVEOUT{_TAG}", payer=fake.ADMINISTRATOR_PAYER_ID),
        },
    )

    assert got["thin-cf"].deductible_remaining_cents is None
    assert got["thin-a6"].deductible_remaining_cents is not None
    assert got["admin"].status == "active"
    assert got["admin"].carveout_administrator is None


def test_the_payer_echoes_the_subscriber_except_where_it_has_them_differently(
    client: StediClearinghouseClient,
) -> None:
    echoed = client.check_eligibility(_request(f"ACTIVECOPAY{_TAG}"))
    changed = client.check_eligibility(_request(f"PLANCHANGED{_TAG}"))

    assert echoed.subscriber is not None
    assert echoed.subscriber.memberId == f"ACTIVECOPAY{_TAG}"
    assert echoed.subscriber.lastName == "Client"
    assert changed.subscriber is not None
    assert changed.subscriber.memberId not in (None, f"PLANCHANGED{_TAG}")


def test_payer_search_finds_one_administrator_and_not_the_other(
    client: StediClearinghouseClient,
) -> None:
    found = client.search_payers(fake.ADMINISTRATOR)
    missing = client.search_payers(fake.UNLISTED_ADMINISTRATOR)
    anyone = client.search_payers("Stedi Test Payer")

    assert [p.primaryPayerId for p in found] == [fake.ADMINISTRATOR_PAYER_ID]
    assert missing == []
    assert anyone[0].primaryPayerId == "STEDI"


def test_a_batch_with_a_repeated_check_id_is_refused_whole(
    client: StediClearinghouseClient,
) -> None:
    from app.claims.clearinghouse import ClearinghouseBatchNotAcceptedError

    twice = BatchCheck(check_id="same", request=_request("ACTIVECOPAY"))
    with pytest.raises(ClearinghouseBatchNotAcceptedError):
        client.submit_eligibility_batch([twice, twice], name="n")


def test_results_page_through(client: StediClearinghouseClient) -> None:
    requests = {f"c{n}": _request(f"ACTIVECOPAY{n}") for n in range(45)}

    assert len(_batch(client, requests)) == 45
