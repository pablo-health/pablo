# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Which panel applications need her, and which ones she may write.

The route tests in ``tests_integration`` prove the same rules through the API
on Postgres with row security; these pin the rules themselves.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from app.credentialing import panels
from app.db.platform_models import PlatformPanelApplicationRow
from app.models.panel_applications import PanelApplicationCreate, PanelApplicationUpdate
from pydantic import ValidationError

_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _application(**fields: Any) -> panels.PanelApplication:
    defaults: dict[str, Any] = {
        "id": "row-1",
        "user_id": "user-1",
        "status": "submitted",
        "action_owner": "pablo",
        "filed_by": "operator",
        "due_at": None,
    }
    defaults.update(fields)
    return panels.PanelApplication(row=PlatformPanelApplicationRow(**defaults), payer_name="X")


class TestNeedsHer:
    def test_an_operator_row_marked_hers_needs_her(self) -> None:
        assert _application(action_owner="therapist").needs_her(_NOW)

    def test_an_operator_row_marked_ours_does_not(self) -> None:
        assert not _application(action_owner="pablo").needs_her(_NOW)

    def test_an_operator_row_past_its_deadline_still_follows_its_owner(self) -> None:
        """The follow-up rule is for her own rows; an operator's deadline is ours to meet."""
        row = _application(action_owner="pablo", due_at=_NOW - timedelta(days=3))
        assert not row.needs_her(_NOW)

    def test_her_row_needs_her_once_its_follow_up_date_arrives(self) -> None:
        row = _application(filed_by="clinician", action_owner="therapist", due_at=_NOW)
        assert row.needs_her(_NOW)

    def test_her_row_with_a_future_follow_up_date_does_not(self) -> None:
        row = _application(
            filed_by="clinician", action_owner="therapist", due_at=_NOW + timedelta(seconds=1)
        )
        assert not row.needs_her(_NOW)

    def test_her_row_with_no_follow_up_date_does_not(self) -> None:
        assert not _application(filed_by="clinician", action_owner="therapist").needs_her(_NOW)

    @pytest.mark.parametrize("status", ["effective", "denied"])
    @pytest.mark.parametrize("filed_by", ["clinician", "operator"])
    def test_a_settled_row_never_does(self, status: str, filed_by: str) -> None:
        row = _application(
            status=status,
            filed_by=filed_by,
            action_owner="therapist",
            due_at=_NOW - timedelta(days=1),
        )
        assert not row.needs_her(_NOW)


class TestWhatSheMayWrite:
    def test_she_cannot_update_an_operator_row(self) -> None:
        session = MagicMock()
        with pytest.raises(panels.OperatorFiledError):
            panels.update(session, _application(), {"status": "effective"}, _NOW)
        session.flush.assert_not_called()

    def test_she_cannot_delete_an_operator_row(self) -> None:
        session = MagicMock()
        with pytest.raises(panels.OperatorFiledError):
            panels.remove(session, _application())
        session.execute.assert_not_called()

    def test_an_update_ignores_fields_outside_hers(self) -> None:
        application = _application(filed_by="clinician", action_owner="therapist")
        panels.update(
            MagicMock(),
            application,
            {"status": "in_review", "filed_by": "operator", "action_owner": "pablo"},
            _NOW,
        )
        row = application.row
        assert (row.status, row.filed_by, row.action_owner) == (
            "in_review",
            "clinician",
            "therapist",
        )

    def test_a_new_row_is_hers_whatever_the_fields_say(self) -> None:
        session = MagicMock()
        session.get.return_value = MagicMock(name="payer")
        created = panels.create(
            session,
            user_id="user-1",
            practice_id="practice-1",
            fields={"payer_id": "payer-1", "filed_by": "operator", "action_owner": "pablo"},
            now=_NOW,
        )
        assert (created.row.filed_by, created.row.action_owner) == ("clinician", "therapist")

    def test_an_unknown_payer_is_refused(self) -> None:
        session = MagicMock()
        session.get.return_value = None
        with pytest.raises(panels.UnknownPayerError):
            panels.create(
                session, user_id="u", practice_id="p", fields={"payer_id": "nope"}, now=_NOW
            )
        session.add.assert_not_called()


class TestTheRequestShapes:
    @pytest.mark.parametrize("field", ["filed_by", "action_owner", "awaiting", "user_id"])
    def test_a_request_naming_a_fixed_field_is_refused(self, field: str) -> None:
        with pytest.raises(ValidationError):
            PanelApplicationUpdate.model_validate({field: "x"})
        with pytest.raises(ValidationError):
            PanelApplicationCreate.model_validate(
                {"payer_id": "6f1d5c1e-6a43-4b8e-9b5a-0d6e3c1f2a10", field: "x"}
            )

    def test_a_date_without_a_zone_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            PanelApplicationUpdate.model_validate({"due_at": "2027-01-10T00:00:00"})

    def test_a_new_application_starts_as_filed(self) -> None:
        payload = PanelApplicationCreate.model_validate(
            {"payer_id": "6f1d5c1e-6a43-4b8e-9b5a-0d6e3c1f2a10"}
        )
        assert payload.status == "submitted"
