# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What a Pablo export would become here, in the shape the review screen reads.

The same dictionary :func:`app.migration.preview.build_preview` returns, so
the screen, the stored run and :func:`decisions_complete` need nothing new.
Every record is already filed under its client by the archive, so the only
question is whether a client is someone this practice already has. Notes
land under the importing clinician's account and keep who wrote them as
provenance; ``authors`` names them so the screen can say so.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from ..patients.matching import MatchContext, PatientHint, match_patient
from .preview import STORED_UPLOAD_TYPES, PreviewInputs, delta_state

if TYPE_CHECKING:
    from .readers.pablo_export import PabloClient, PabloExportArchive

_NOT_LANDED = {
    "intake_forms": "submitted intake forms stay in the export file",
    "unsigned_drafts": "unsigned drafts stay in the export file",
    "unconfirmed_diagnoses": "diagnoses without a confirmed code stay in the export file",
    "upload_type": "documents that aren't PDFs or images stay in the export file",
    "charges": "the payments ledger stays in the export file",
    "claims": "insurance claims stay in the export file",
    "coverage": "insurance plans stay in the export file",
    "outcome_measures": "scored questionnaires stay in the export file",
    "message_threads": "secure messages stay in the export file",
    "medications": "medication lists stay in the export file",
    "transcripts": "session transcripts stay in the export file",
}
AUDIT_LOG_REASON = "The audit log stays in the export file."
SETTINGS_REASON = (
    "Fees, note templates, availability, portal accounts and calendar connections "
    "aren't part of an export; set them up here."
)


def _counted(what: str, count: int) -> dict[str, Any]:
    reason = _NOT_LANDED[what]
    return {"what": what, "count": count, "reason": f"{reason[0].upper()}{reason[1:]} ({count})."}


def _match(client: PabloClient, ctx: MatchContext) -> tuple[str | None, str | None, list[str]]:
    hint = PatientHint(
        full_name=client.display_name, email=client.email, date_of_birth=client.birth_date
    )
    result = match_patient(hint, ctx, name_alone_is_enough=False)
    return result.patient_id, result.evidence, result.possible_ids


class _Builder:
    def __init__(self, archive: PabloExportArchive, inputs: PreviewInputs) -> None:
        self.archive = archive
        self.inputs = inputs
        self.records: list[dict[str, Any]] = []
        self.counts: dict[str, Counter[str]] = defaultdict(Counter)

    def add(
        self,
        record_type: str,
        record: Any,
        label: str,
        when: str | None,
        *,
        reason: str | None = None,
    ) -> None:
        entry = self.inputs.ledger.get((record_type, record.source_id))
        state = delta_state(entry, record.digest, self.inputs.edited_targets)
        self.records.append(
            {
                "record_type": record_type,
                "source_id": record.source_id,
                "path": record.path,
                "kind": getattr(record, "kind", record_type),
                "label": label,
                "when": when,
                "card_id": record.client_id,
                "evidence": "source_archive",
                "name_disagrees": False,
                "candidates": [record.client_id],
                "state": state,
                "landable": reason is None,
                "reason": reason,
            }
        )
        self.counts[record_type][state] += 1

    def records_section(self) -> None:
        a = self.archive
        for n in a.notes:
            when = n.session_date or n.created_at
            reason = None if n.finalized_at else _NOT_LANDED["unsigned_drafts"]
            self.add("note", n, n.note_type, when.date().isoformat(), reason=reason)
        for ap in a.appointments:
            self.add("appointment", ap, ap.appointment_type, ap.start.date().isoformat())
        for d in a.diagnoses:
            reason = None if d.confirmed else _NOT_LANDED["unconfirmed_diagnoses"]
            label = d.icd10_code or d.description or d.instrument
            self.add("diagnosis", d, label, d.assessed_at.date().isoformat(), reason=reason)
        for doc in a.documents:
            stored = doc.content_type in STORED_UPLOAD_TYPES.values()
            reason = None if stored else _NOT_LANDED["upload_type"]
            self.add("upload", doc, doc.filename, None, reason=reason)

    def clients_section(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        clients: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        existing = MatchContext.over(self.inputs.existing_patients)
        for c in self.archive.clients:
            entry = self.inputs.ledger.get(("contact", c.source_id))
            state = delta_state(entry, c.digest, self.inputs.edited_targets)
            matched, evidence, possible = _match(c, existing)
            if entry is not None and entry.state != "undone":
                matched, evidence, possible = entry.target_id, "ledger", []
            clients.append(
                {
                    "card_id": c.source_id,
                    "display_name": c.display_name,
                    "folder_name": c.display_name,
                    "birthday": c.birth_date.isoformat() if c.birth_date else None,
                    "email": c.email,
                    "phone": c.phone,
                    "address": (
                        {
                            "street": c.address_line1,
                            "city": c.city,
                            "state": c.state,
                            "postal_code": c.postal_code,
                        }
                        if c.city or c.address_line1
                        else None
                    ),
                    "state": state,
                    "existing_patient_id": matched,
                    "match_evidence": evidence,
                    "possible_duplicates": possible,
                }
            )
            self.counts["contact"][state] += 1
            if matched is None and possible:
                duplicates.append({"card_id": c.source_id, "possible_duplicates": possible})
                self.counts["contact"]["unresolved"] += 1
        return clients, duplicates

    def not_landed_section(self) -> list[dict[str, Any]]:
        a = self.archive
        out: list[dict[str, Any]] = []
        unstored = sum(1 for r in self.records if r["reason"] == _NOT_LANDED["upload_type"])
        unconfirmed = sum(1 for d in a.diagnoses if not d.confirmed)
        drafts = sum(1 for n in a.notes if n.finalized_at is None)
        for what, count in (
            ("intake_forms", a.intake_forms),
            ("unsigned_drafts", drafts),
            ("unconfirmed_diagnoses", unconfirmed),
            ("upload_type", unstored),
            *a.not_landed,
        ):
            if count:
                out.append(_counted(what, count))
        if a.has_audit_log:
            out.append({"what": "audit_log", "count": 1, "reason": AUDIT_LOG_REASON})
        out.append({"what": "settings", "count": 0, "reason": SETTINGS_REASON})
        return out


def build_pablo_preview(archive: PabloExportArchive, inputs: PreviewInputs) -> dict[str, Any]:
    b = _Builder(archive, inputs)
    b.records_section()
    clients, duplicates = b.clients_section()
    return {
        "source_system": "pablo_export",
        "scope": inputs.scope,
        "clients": clients,
        "non_client_contacts": [],
        "providers": [],
        "authors": list(archive.provider_names),
        "records": b.records,
        "counts": {k: dict(v) for k, v in b.counts.items()},
        "cannot_land": b.not_landed_section(),
        "questions": {"same_name": [], "duplicates": duplicates, "providers": []},
        "practice": {
            "proposals": dict.fromkeys(
                ("provider_name", "visit_kind", "visit_minutes", "rate_cents")
            ),
            "not_in_export": [],
        },
    }


__all__ = ["build_pablo_preview"]
