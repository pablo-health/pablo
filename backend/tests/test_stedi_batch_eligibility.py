# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The vendor adapter's batch eligibility: submit once, poll until settled.

Poll items are the captured real-time 271s, unchanged, inside the envelope
the vendor's reference documents (``*_envelope_doc.json``).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from app.claims.clearinghouse import (
    ClearinghouseAccessDeniedError,
    ClearinghouseBatchNotAcceptedError,
    ClearinghouseRateLimitedError,
    ClearinghouseUnavailableError,
)
from app.claims.credentials import ClearinghouseCredentials
from app.claims.stedi import BATCH_ITEM_UNREADABLE, StediClearinghouseClient
from app.models.eligibility_refresh import BatchCheck
from app.models.eligibility_wire import (
    EligibilityEncounter,
    EligibilityProvider,
    EligibilityRequest,
    EligibilityResponse,
    EligibilitySubscriber,
)

from tests.test_stedi_clearinghouse_client import _fixture

if TYPE_CHECKING:
    from collections.abc import Callable

_MANAGER = "https://manager.us.stedi.com/2024-04-01/eligibility-manager"
_MEMBER_ID = "ZZMEMBER998877"
_LAST_NAME = "Quokkason"


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> StediClearinghouseClient:
    credentials = ClearinghouseCredentials(api_key="key_test_fixture", mode="test")
    return StediClearinghouseClient(
        credentials, client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def _check(check_id: str) -> BatchCheck:
    return BatchCheck(
        check_id=check_id,
        request=EligibilityRequest(
            tradingPartnerServiceId="87726",
            provider=EligibilityProvider(npi="1999999984", organizationName="Test Practice"),
            subscriber=EligibilitySubscriber(
                memberId=_MEMBER_ID, firstName="Pat", lastName=_LAST_NAME, dateOfBirth="19800101"
            ),
            encounter=EligibilityEncounter(serviceTypeCodes=["MH"]),
        ),
    )


def _status(state: str, total: int) -> dict[str, Any]:
    return _fixture("eligibility_batch_status_envelope_doc.json") | {
        "status": state,
        "totalCount": total,
    }


def _envelope_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = _fixture("eligibility_batch_poll_envelope_doc.json")["items"]  # type: ignore[assignment]  # the fixture's own shape
    return items


def _items(*captures: str) -> list[dict[str, Any]]:
    """Each capture, unchanged, with the batch fields the envelope puts beside it."""
    envelope = _envelope_items()[0]
    return [
        _fixture(name) | envelope | {"submitterTransactionIdentifier": f"check-{n}"}
        for n, name in enumerate(captures)
    ]


class TestSubmit:
    def test_sends_every_check_with_its_id_and_returns_the_batch_id(self) -> None:
        sent: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            return httpx.Response(200, json=_fixture("eligibility_batch_submit_envelope_doc.json"))

        batch_id = _client(handler).submit_eligibility_batch(
            [_check("a"), _check("b")], name="run-1-0"
        )

        assert batch_id == _fixture("eligibility_batch_submit_envelope_doc.json")["batchId"]
        assert len(sent) == 1
        assert str(sent[0].url) == f"{_MANAGER}/batch-eligibility"
        body = json.loads(sent[0].content)
        assert body["name"] == "run-1-0"
        assert [i["submitterTransactionIdentifier"] for i in body["items"]] == ["a", "b"]
        assert body["items"][0]["subscriber"]["memberId"] == _MEMBER_ID
        assert body["items"][0]["encounter"] == {"serviceTypeCodes": ["MH"]}

    @pytest.mark.parametrize(
        ("status", "raised"),
        [
            (500, ClearinghouseUnavailableError),
            (503, ClearinghouseUnavailableError),
            (429, ClearinghouseRateLimitedError),
        ],
    )
    def test_an_answer_the_reference_does_not_call_refused_is_sent_once_and_not_refused(
        self, status: int, raised: type[Exception]
    ) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status, json={"message": "nope"})

        with pytest.raises(raised) as caught:
            _client(handler).submit_eligibility_batch([_check("a")], name="n")
        assert not isinstance(caught.value, ClearinghouseBatchNotAcceptedError)
        assert len(calls) == 1

    def test_a_timeout_is_sent_once_and_left_unknown(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            raise httpx.ReadTimeout("slow", request=request)

        with pytest.raises(ClearinghouseUnavailableError):
            _client(handler).submit_eligibility_batch([_check("a")], name="n")
        assert len(calls) == 1

    def test_a_400_refuses_the_whole_batch(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400, json={"message": "bad", "fieldList": [{"message": "bad", "path": "items.0"}]}
            )

        with pytest.raises(ClearinghouseBatchNotAcceptedError):
            _client(handler).submit_eligibility_batch([_check("a")], name="n")

    @pytest.mark.parametrize("status", [401, 403])
    def test_a_refused_key_is_access_denied_and_sent_once(self, status: int) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(status, json={"message": "nope"})

        with pytest.raises(ClearinghouseAccessDeniedError):
            _client(handler).submit_eligibility_batch([_check("a")], name="n")
        assert len(calls) == 1

    def test_a_connection_that_never_opened_sent_nothing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with pytest.raises(ClearinghouseBatchNotAcceptedError):
            _client(handler).submit_eligibility_batch([_check("a")], name="n")

    def test_an_answer_without_a_batch_id_is_left_unknown(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"submittedAt": "2027-01-04T14:00:00Z"})

        with pytest.raises(ClearinghouseUnavailableError):
            _client(handler).submit_eligibility_batch([_check("a")], name="n")


class TestPoll:
    def test_an_unsettled_batch_reads_no_results(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(200, json=_status("IN_PROGRESS", 2))

        poll = _client(handler).poll_eligibility_batch("b1")

        assert poll.finished is False
        assert poll.results == []
        assert paths == ["/2024-04-01/eligibility-manager/batch/b1"]

    def test_a_settled_batch_pages_through_captured_271s(self) -> None:
        items = _items(
            "eligibility_271_active.json",
            "eligibility_271_inactive.json",
            "eligibility_271_aaa_invalid_member_id.json",
            "eligibility_271_carveout_behavioral.json",
        )
        refused = _envelope_items()[1]
        pages = [
            {"items": items[:3], "nextPageToken": "page-2"},
            {"items": [items[3], refused]},
        ]
        polled: list[httpx.QueryParams] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/batch/b1"):
                return httpx.Response(200, json=_status("COMPLETED_WITH_ERRORS", 5))
            polled.append(request.url.params)
            return httpx.Response(200, json=pages[len(polled) - 1])

        poll = _client(handler).poll_eligibility_batch("b1")

        assert poll.finished is True
        assert [p.get("batchId") for p in polled] == ["b1", "b1"]
        assert polled[1].get("pageToken") == "page-2"
        assert [r.check_id for r in poll.results] == [
            "check-0",
            "check-1",
            "check-2",
            "check-3",
            refused["submitterTransactionIdentifier"],
        ]
        for result, name in zip(
            poll.results,
            [
                "eligibility_271_active.json",
                "eligibility_271_inactive.json",
                "eligibility_271_aaa_invalid_member_id.json",
                "eligibility_271_carveout_behavioral.json",
            ],
            strict=False,
        ):
            assert result.response == EligibilityResponse.model_validate(_fixture(name))
        assert poll.results[2].response is not None
        assert poll.results[2].response.errors[0].code == "72"
        assert poll.results[4].response is None
        assert poll.results[4].failure == BATCH_ITEM_UNREADABLE

    def test_settled_but_short_of_results_is_not_finished(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/batch/b1"):
                return httpx.Response(200, json=_status("COMPLETED", 2))
            return httpx.Response(200, json={"items": _items("eligibility_271_active.json")})

        poll = _client(handler).poll_eligibility_batch("b1")

        assert poll.finished is False
        assert len(poll.results) == 1

    def test_logs_carry_counts_and_ids_never_the_client(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        item = _items("eligibility_271_active.json")[0]
        item["subscriber"] |= {"memberId": _MEMBER_ID, "lastName": _LAST_NAME}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(
                    200, json=_fixture("eligibility_batch_submit_envelope_doc.json")
                )
            if request.url.path.endswith("/batch/b1"):
                return httpx.Response(200, json=_status("COMPLETED", 1))
            return httpx.Response(200, json={"items": [item]})

        client = _client(handler)
        with caplog.at_level(logging.DEBUG):
            client.submit_eligibility_batch([_check("a")], name="n")
            client.poll_eligibility_batch("b1")

        assert "clearinghouse_batch_submitted" in caplog.text
        assert "clearinghouse_batch_polled" in caplog.text
        for secret in (_MEMBER_ID, _LAST_NAME, "19800101", "Pat"):
            assert secret not in caplog.text


class TestWidenedResponse:
    def test_a_271_carries_who_the_payer_has_and_the_checks_id(self) -> None:
        response = EligibilityResponse.model_validate(_fixture("eligibility_271_active.json"))

        assert response.id == "ec_01a07722-3e70-7950-ad13-b457d5cde918"
        assert response.subscriber is not None
        assert response.subscriber.memberId == "UHC123456"
        assert (response.subscriber.firstName, response.subscriber.lastName) == ("JANE", "DOE")
        assert response.subscriber.dateOfBirth == "19710101"

    def test_premium_paid_to_date_is_read_when_the_payer_sends_it(self) -> None:
        body: dict[str, Any] = _fixture("eligibility_271_active.json")
        body["planDateInformation"]["premiumPaidToDateEnd"] = "20270131"

        response = EligibilityResponse.model_validate(body)

        assert response.planDateInformation is not None
        assert response.planDateInformation.premiumPaidToDateEnd == "20270131"

    def test_a_real_time_check_reads_the_same_fields(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_fixture("eligibility_271_active.json"))

        response = _client(handler).check_eligibility(_check("a").request)

        assert response.id is not None
        assert response.subscriber is not None
        assert response.subscriber.memberId == "UHC123456"
