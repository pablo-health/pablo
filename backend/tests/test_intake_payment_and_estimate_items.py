# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The insurance-or-self-pay question and the estimate page, as intake items."""

from __future__ import annotations

import pytest
from app.intake.answers import AnswerError, validate_answer
from app.intake.export import answer_lines
from app.intake.items import ItemDraft, validate_item_config, validate_item_list
from app.intake.signatures import EVIDENCE_FIELDS, evidence_digest
from app.repositories import (
    InMemoryIntakePacketRepository,
    InMemoryPatientIntakeAssignmentRepository,
)
from app.services.intake_packet_service import IntakePacketService
from app.services.patient_intake_assignment_service import IntakeAssignmentService

_PAY = validate_item_config("payment_method", {})
_ESTIMATE = validate_item_config("good_faith_estimate", {})


@pytest.mark.parametrize("key", ["insurance", "self_pay"])
def test_payment_method_takes_insurance_or_self_pay(key: str) -> None:
    validate_answer(_PAY, {"key": key})


@pytest.mark.parametrize("value", [{"key": "cash"}, {"key": None}, {}])
def test_payment_method_refuses_anything_else(value: dict[str, object]) -> None:
    with pytest.raises(AnswerError):
        validate_answer(_PAY, value)


def test_both_publish_with_no_question_written() -> None:
    """The engine serves their wording, like demographics."""
    validate_item_list(
        [
            ItemDraft(key="pay", item_type="payment_method"),
            ItemDraft(key="gfe", item_type="good_faith_estimate"),
        ]
    )


def test_the_export_says_which_was_chosen() -> None:
    assert answer_lines(_PAY, {"key": "self_pay"}) == ["Paying for themselves."]
    assert answer_lines(_PAY, {"key": "insurance"}) == ["Insurance."]
    assert answer_lines(_ESTIMATE, {"signed": True, "signature_id": "s"}) == ["Signed."]


def test_the_estimate_page_is_signed_not_answered() -> None:
    """A value sent through the save route would assert a signature nobody took."""
    packets = InMemoryIntakePacketRepository()
    publisher = IntakePacketService(packets)
    template = publisher.create_template("Self-pay", "clinician-1")
    version_id = str(publisher.list_versions(str(template["id"]))[0]["id"])
    publisher.replace_items(version_id, [ItemDraft(key="gfe", item_type="good_faith_estimate")])
    publisher.publish(version_id, "clinician-1")
    assignments = InMemoryPatientIntakeAssignmentRepository()
    assignments.grant_all_access()
    service = IntakeAssignmentService(assignments, packets)
    assignment, _ = service.assign("patient-1", version_id, "clinician-1")
    item_id = str(service.items(version_id)[0]["id"])
    with pytest.raises(AnswerError, match="signed rather than answered"):
        service.save_answer(assignment, "patient-1", item_id, {"signed": True, "signature_id": "x"})


def test_a_document_signature_digests_as_before() -> None:
    """``subject_kind`` is not evidence: a stored consent digest still recomputes."""
    assert "subject_kind" not in EVIDENCE_FIELDS
    row: dict[str, object] = dict.fromkeys(EVIDENCE_FIELDS, "x")
    assert evidence_digest({**row, "subject_kind": "document"}) == evidence_digest(row)
