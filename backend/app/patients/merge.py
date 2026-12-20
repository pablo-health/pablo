# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Merge two client records into one, in one transaction, with a ledger for undo.

The older record keeps its id. Every row on the other one moves to it under the
RLS move arm, or as a clinician who holds a grant on both where a table takes no
arm (``merge_registry.move_arms``). Who may merge is the caller's check; the
``client_merges`` insert policy checks it again. No network call is made here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import text

from ..db.practice_directory_definitions import DIRECTORY_READ_TABLES
from ..portal.clinicians import practice_clinicians
from ..repositories.postgres.patient_clinicians import as_clinician
from .merge_ledger import Ledger, carrier, clinician_grants, jsonb
from .merge_registry import MergeRule, client_columns

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

Side = Literal["survivor", "merged"]

#: Demographic fields the merge lets a person pick, record by record.
CHOOSABLE_FIELDS: tuple[str, ...] = (
    "first_name",
    "last_name",
    "preferred_name",
    "pronouns",
    "date_of_birth",
    "sex",
    "email",
    "phone",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "emergency_contact",
)
#: Contact details default to the newer record, which is usually the one the client made.
_DEFAULT_MERGED = ("email", "phone")
#: Consent to email was given for an address, so it goes with the address chosen.
_FOLLOWS_EMAIL = ("phi_email_consent", "phi_email_consent_at", "phi_email_consent_doc",
                  "phi_email_consent_by", "phi_email_consent_source")  # fmt: skip
_ALLERGY_RANK = {"recorded": 2, "nkda": 1, "not_recorded": 0}
UNDO_DAYS = 30


class MergeRefused(Exception):  # noqa: N818 — a refusal, not a fault
    """The merge (or undo) cannot go ahead; ``code`` says why."""

    def __init__(self, code: str, message: str, tables: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        #: The tables the refusal is about, where it names any.
        self.tables = tables


@dataclass(frozen=True)
class MergeChoices:
    """What a person picked where the two records differ or collide."""

    fields: dict[str, Side] = field(default_factory=dict)
    #: Which saved card stays when both have one.
    card: Side = "survivor"
    #: Which active coverage stays active when both have one.
    coverage: Side = "survivor"
    #: chart-history field key -> which record's text stays.
    chart_history: dict[str, Side] = field(default_factory=dict)


@dataclass(frozen=True)
class MergeResult:
    merge_id: str
    survivor_id: str
    merged_id: str
    #: table -> rows moved to the survivor.
    counts: dict[str, int]
    #: The fields whose value came from the merged record.
    from_merged: list[str]
    #: The record that stayed's last name after the merge, for the typed confirmation.
    last_name: str | None


@dataclass
class _Pair:
    survivor: dict[str, Any]
    merged: dict[str, Any]

    @property
    def s(self) -> str:
        return str(self.survivor["id"])

    @property
    def a(self) -> str:
        return str(self.merged["id"])


def current_schema(session: Session) -> str:
    return str(session.execute(text("SELECT current_schema()")).scalar_one())


def arm_merge(session: Session, merge_id: str, *, moving: bool) -> None:
    """Set ``moving`` on the merge row and arm ``app.client_merge_id`` for this transaction."""
    session.execute(
        text("UPDATE client_merges SET moving = :mv WHERE id = CAST(:m AS uuid)"),
        {"m": merge_id, "mv": moving},
    )
    session.execute(
        text("SELECT set_config('app.client_merge_id', :m, true)"),
        {"m": merge_id if moving else ""},
    )


def lock_patient(session: Session, patient_id: str, as_user: str) -> dict[str, Any]:
    """The full patients row, locked for this transaction, read as *as_user*."""
    rows = Ledger(session, "").run(
        "SELECT to_jsonb(p) FROM patients p WHERE p.id = CAST(:p AS uuid) FOR UPDATE",
        {"p": patient_id},
        as_user=as_user,
    )
    if not rows:
        raise MergeRefused("client_not_found", "That client record was not found.")
    return dict(rows[0])


def refuse_if_merged(session: Session, ids: tuple[str, str]) -> None:
    """Either record is the merged-away side of a merge that stands."""
    merged = session.execute(
        text(
            "SELECT 1 FROM client_merges WHERE state = 'done'"
            " AND merged_id IN (CAST(:a AS uuid), CAST(:b AS uuid)) LIMIT 1"
        ),
        {"a": ids[0], "b": ids[1]},
    ).first()
    if merged:
        raise MergeRefused("already_merged", "One of these records was already merged.")


def _choose_survivor(one: dict[str, Any], two: dict[str, Any]) -> _Pair:
    first, second = sorted((one, two), key=lambda row: (row["created_at"], str(row["id"])))
    return _Pair(survivor=first, merged=second)


def _refuse_records(pair: _Pair) -> None:
    for row in (pair.survivor, pair.merged):
        if row.get("merged_into_id"):
            raise MergeRefused("already_merged", "One of these records was already merged.")
        if row.get("status") == "pending":
            raise MergeRefused(
                "pending_record", "One of these records is still waiting to be set up."
            )


def _refuse_money(session: Session, holders: dict[str, str]) -> None:
    """Refusals that read billing rows, each record read as a clinician who holds it."""
    found: set[str] = set()
    for pid, holder in sorted(holders.items()):
        found.update(
            code
            for (code,) in as_clinician(session, holder, _MONEY_CHECK.bindparams(p=pid))
            if code
        )
    if "pending_payment" in found:
        raise MergeRefused("pending_payment", "A card payment is still going through.")
    if "claim_submitting" in found:
        raise MergeRefused("claim_submitting", "A claim is being sent right now.")


_MONEY_CHECK = text(
    "SELECT CASE WHEN EXISTS (SELECT 1 FROM patient_charges WHERE patient_id = CAST(:p AS uuid)"
    " AND kind = 'payment' AND status = 'pending') THEN 'pending_payment'"
    " WHEN EXISTS (SELECT 1 FROM claims WHERE patient_id = CAST(:p AS uuid)"
    " AND submission_pending_at IS NOT NULL AND submitted_at IS NULL) THEN 'claim_submitting' END"
)


def merged_fields(pair: _Pair, choices: MergeChoices) -> tuple[dict[str, Any], dict[str, Side]]:
    """The survivor's new demographic values, and which record each came from."""
    unknown = set(choices.fields) - set(CHOOSABLE_FIELDS)
    if unknown:
        raise MergeRefused("unknown_field", f"Not a field a merge can choose: {sorted(unknown)}")
    values: dict[str, Any] = {}
    sources: dict[str, Side] = {}
    for name in CHOOSABLE_FIELDS:
        default: Side = (
            "merged" if name in _DEFAULT_MERGED and pair.merged.get(name) else "survivor"
        )
        side = choices.fields.get(name, default)
        values[name] = (pair.merged if side == "merged" else pair.survivor).get(name)
        sources[name] = side
    email_from = pair.merged if sources["email"] == "merged" else pair.survivor
    for name in _FOLLOWS_EMAIL:
        values[name] = email_from.get(name)
    values["first_name_lower"] = (values["first_name"] or "").lower() or None
    values["last_name_lower"] = (values["last_name"] or "").lower() or None
    values.update(_allergies(pair.survivor, pair.merged))
    values.update(_sessions(pair.survivor, pair.merged))
    values["deleted_at"] = None
    return values, sources


def _allergies(one: dict[str, Any], two: dict[str, Any]) -> dict[str, Any]:
    """Both lists, never fewer: recorded beats nkda beats not_recorded."""
    merged: list[Any] = []
    for item in [*(one.get("allergies") or []), *(two.get("allergies") or [])]:
        if item not in merged:
            merged.append(item)
    status = max(
        (one.get("allergy_status") or "not_recorded", two.get("allergy_status") or "not_recorded"),
        key=_ALLERGY_RANK.__getitem__,
    )
    if merged:
        status = "recorded"
    return {"allergies": merged, "allergy_status": status}


def _sessions(one: dict[str, Any], two: dict[str, Any]) -> dict[str, Any]:
    lasts = [d for d in (one.get("last_session_date"), two.get("last_session_date")) if d]
    nexts = [d for d in (one.get("next_session_date"), two.get("next_session_date")) if d]
    return {
        "session_count": (one.get("session_count") or 0) + (two.get("session_count") or 0),
        "last_session_date": max(lasts) if lasts else None,
        "next_session_date": min(nexts) if nexts else None,
    }


def write_patient(ledger: Ledger, patient_id: str, values: dict[str, Any], as_user: str) -> None:
    """Set *values* on one patients row (types from the table, via ``jsonb_populate_record``)."""
    sets = ", ".join(f"{c} = r.{c}" for c in values)
    ledger.run(
        f"UPDATE patients AS t SET {sets}, updated_at = now()"  # noqa: S608
        " FROM jsonb_populate_record(NULL::patients, CAST(:v AS jsonb)) r"
        " WHERE t.id = CAST(:p AS uuid) RETURNING to_jsonb(t)",
        {"v": jsonb(values), "p": patient_id},
        as_user=as_user,
    )


def revoke_portal(session: Session, patient_ids: tuple[str, str]) -> None:
    """End both records' portal sign-ins; the client signs in again afterwards. Not undone."""
    params = {"s": patient_ids[0], "a": patient_ids[1]}
    both = "patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
    session.execute(
        text(
            f"UPDATE companion_sessions SET revoked_at = now() WHERE {both} AND revoked_at IS NULL"  # noqa: S608
        ),
        params,
    )
    session.execute(
        text(f"UPDATE companion_auth_challenges SET consumed = true WHERE {both} AND NOT consumed"),  # noqa: S608
        params,
    )
    session.execute(
        text(
            "UPDATE portal_known_browsers SET revoked_at = now(), revoked_by = 'clinician'"  # noqa: S608
            f" WHERE {both} AND revoked_at IS NULL"
        ),
        params,
    )


class _Merger:
    """One merge's moves, table by table, in registry order."""

    def __init__(  # noqa: PLR0913 — the merge's parts
        self,
        session: Session,
        ledger: Ledger,
        pair: _Pair,
        caller_id: str,
        choices: MergeChoices,
        clinicians: list[str],
    ) -> None:
        self.session = session
        self.ledger = ledger
        self.pair = pair
        self.caller_id = caller_id
        self.choices = choices
        self.clinicians = clinicians
        self.params = {"s": pair.s, "a": pair.a}

    def grants_onto_survivor(self, grants: dict[str, dict[str, dict]]) -> None:
        """Give every clinician on the merged record a grant on the survivor; keep both for now."""
        live_primary = any(
            row["role"] == "primary" and row["expires_at"] is None
            for rows in grants.values()
            if (row := rows.get(self.pair.s))
        )
        for clinician, rows in sorted(grants.items()):
            away, kept = rows.get(self.pair.a), rows.get(self.pair.s)
            if away is None:
                continue
            row = {k: v for k, v in away.items() if k != "live"}
            becomes_primary = row["role"] == "primary" and row["expires_at"] is None
            if kept is None:
                if becomes_primary and live_primary:
                    row["role"] = "co_treating"
                live_primary = live_primary or (
                    row["role"] == "primary" and row["expires_at"] is None
                )
                row["patient_id"] = self.pair.s
                self.ledger.insert("patient_clinicians", "patient_id", row, as_user=clinician)
            elif away["live"] and not kept["live"]:
                role = "co_treating" if kept["role"] == "primary" and live_primary else kept["role"]
                self.ledger.update(
                    "patient_clinicians",
                    "patient_id",
                    {"starts_at": "NULL", "expires_at": "NULL", "role": ":role"},
                    "t.patient_id = CAST(:s AS uuid) AND t.user_id::text = :u",
                    {**self.params, "u": clinician, "role": role},
                    as_user=clinician,
                )

    def retire_away_grants(self, grants: dict[str, dict[str, dict]]) -> None:
        for clinician, rows in sorted(grants.items()):
            if self.pair.a in rows:
                self.ledger.delete(
                    "patient_clinicians",
                    "patient_id",
                    "t.patient_id = CAST(:a AS uuid) AND t.user_id::text = :u",
                    {**self.params, "u": clinician},
                    as_user=clinician,
                )

    def move_all(self, carrier_id: str) -> None:
        for entry in client_columns():
            if entry.rule is MergeRule.GRANT:
                continue
            if entry.table == "appointments":
                # Each clinician's own appointments, as them: the table takes no move arm.
                for clinician in self.clinicians:
                    self.ledger.move(
                        entry.table, entry.column, away=self.pair.a, survivor=self.pair.s,
                        as_user=clinician,
                    )  # fmt: skip
                continue
            as_user = carrier_id if entry.table in DIRECTORY_READ_TABLES else None
            self.resolve(entry.table, entry.rule, as_user)
            self.ledger.move(
                entry.table, entry.column, away=self.pair.a, survivor=self.pair.s, as_user=as_user
            )

    def resolve(self, table: str, rule: MergeRule, as_user: str | None) -> None:
        """Clear the way for the move where both records hold the row a unique key allows one of."""
        ledger, p = self.ledger, self.params
        if rule is MergeRule.COVERAGE:
            loser = "s" if self.choices.coverage == "merged" else "a"
            both = self._both_have(table, "active", as_user=as_user)
            if both:
                ledger.update(
                    table, "patient_id", {"active": "false", "updated_at": "now()"},
                    f"t.patient_id = CAST(:{loser} AS uuid) AND t.active", p, as_user=as_user,
                )  # fmt: skip
        elif rule is MergeRule.INTAKE:
            open_ = "t.status NOT IN ('accepted', 'withdrawn')"
            ledger.update(
                table, "patient_id",
                {"status": "'withdrawn'", "withdrawn_at": "now()", "updated_at": "now()"},
                f"t.id IN (SELECT {_loser_of_pair(table, 'version_id', open_)})", p,
            )  # fmt: skip
        elif rule is MergeRule.WAITLIST:
            ledger.update(
                table, "patient_id", {"filled_at": "now()", "updated_at": "now()"},
                f"t.id IN (SELECT {_earliest_wins(table)})", p,
            )  # fmt: skip
        elif rule is MergeRule.GROUP_MEMBERSHIP:
            ledger.update(
                table, "patient_id",
                {"status": "'left'", "left_at": "now()", "waitlist_position": "NULL"},
                "t.patient_id = CAST(:a AS uuid) AND t.status <> 'left' AND EXISTS (SELECT 1"  # noqa: S608
                f" FROM {table} k WHERE k.patient_id = CAST(:s AS uuid) AND k.group_id = t.group_id"
                " AND k.status <> 'left')", p,
            )  # fmt: skip
        elif rule is MergeRule.CHART_HISTORY:
            self._chart_history(table)
        elif rule is MergeRule.KEEP_ONE:
            self._keep_one(table)

    def _both_have(self, table: str, where: str, *, as_user: str | None) -> bool:
        rows = self.ledger.run(
            f"SELECT to_jsonb(count(DISTINCT t.patient_id) = 2) FROM {table} t"  # noqa: S608
            f" WHERE t.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid)) AND t.{where}",
            self.params,
            as_user=as_user,
        )
        return bool(rows and rows[0])

    def _chart_history(self, table: str) -> None:
        ledger, p = self.ledger, self.params
        merged_wins = [k for k, side in self.choices.chart_history.items() if side == "merged"]
        loser = (
            "t.patient_id = CASE WHEN t.field_key = ANY(CAST(:keys AS text[]))"  # noqa: S608
            " THEN CAST(:s AS uuid) ELSE CAST(:a AS uuid) END AND EXISTS (SELECT 1"
            f" FROM {table} k WHERE k.field_key = t.field_key AND k.patient_id <> t.patient_id"
            " AND k.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid)))"
        )
        params = {**p, "keys": merged_wins, "me": self.caller_id}
        ledger.insert_select(
            "patient_chart_history_revisions", "patient_id",
            "(id, patient_id, field_key, text, source_note_id, written_by, written_at,"  # noqa: S608
            " replaced_by, replaced_at) SELECT gen_random_uuid(), CAST(:s AS uuid), t.field_key,"
            " t.text, t.source_note_id, t.updated_by, t.updated_at, CAST(:me AS uuid), now()"
            f" FROM {table} t WHERE {loser}",
            params,
        )  # fmt: skip
        ledger.delete(table, "patient_id", loser, params)

    def _keep_one(self, table: str) -> None:
        keyed = {"group_attendance": "group_session_id"}.get(table)
        loser = "s" if table == "patient_payment_methods" and self.choices.card == "merged" else "a"
        winner = "a" if loser == "s" else "s"
        same = f" AND k.{keyed} = t.{keyed}" if keyed else ""
        self.ledger.delete(
            table, "patient_id",
            f"t.patient_id = CAST(:{loser} AS uuid) AND EXISTS (SELECT 1 FROM {table} k"  # noqa: S608
            f" WHERE k.patient_id = CAST(:{winner} AS uuid){same})", self.params,
        )  # fmt: skip


def _loser_of_pair(table: str, key: str, open_: str) -> str:
    """Of two open rows sharing *key*, the one without a submission, else the less recent."""
    rank = "(t.submitted_at IS NOT NULL, coalesce(t.updated_at, t.assigned_at))"
    other = rank.replace("t.", "k.")
    return (
        f"t.id FROM {table} t JOIN {table} k ON k.{key} = t.{key}"
        f" AND k.patient_id <> t.patient_id AND {open_.replace('t.', 'k.')}"
        f" WHERE t.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
        f" AND k.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid)) AND {open_}"
        f" AND ({rank} < {other} OR ({rank} = {other} AND t.patient_id = CAST(:a AS uuid)))"
    )


def _earliest_wins(table: str) -> str:
    """Of two open waitlist rows for one clinician, the later one (the earlier keeps its place)."""
    return (
        f"t.id FROM {table} t JOIN {table} k ON k.user_id = t.user_id"
        " AND k.patient_id <> t.patient_id AND k.filled_at IS NULL"
        " WHERE t.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid))"
        " AND k.patient_id IN (CAST(:s AS uuid), CAST(:a AS uuid)) AND t.filled_at IS NULL"
        " AND (t.created_at > k.created_at OR (t.created_at = k.created_at"
        " AND t.patient_id = CAST(:a AS uuid)))"
    )


def merge_clients(
    session: Session,
    *,
    caller_id: str,
    first_id: str,
    second_id: str,
    choices: MergeChoices,
) -> MergeResult:
    """Merge two client records; the caller commits. The straggler pass runs after commit."""
    if first_id == second_id:
        raise MergeRefused("same_record", "Pick two different records to merge.")
    refuse_if_merged(session, (first_id, second_id))
    clinicians = practice_clinicians(session, current_schema(session))
    grants = clinician_grants(session, clinicians, (first_id, second_id))
    locked: dict[str, dict[str, Any]] = {}
    holders: dict[str, str] = {}
    for pid in sorted((first_id, second_id)):
        holder = carrier(grants, pid)
        if holder is None:
            raise MergeRefused(
                "no_clinician", "A record with no clinician on it cannot be merged yet."
            )
        try:
            locked[pid] = lock_patient(session, pid, holder)
            holders[pid] = holder
        except MergeRefused:
            # A merge that held the lock first may have taken the holder's grant with it.
            refuse_if_merged(session, (first_id, second_id))
            raise
    pair = _choose_survivor(locked[first_id], locked[second_id])
    _refuse_records(pair)
    values, sources = merged_fields(pair, choices)

    merge_id = str(uuid.uuid4())
    session.execute(
        text(
            "INSERT INTO client_merges (id, survivor_id, merged_id, merged_by, merged_at,"
            " survivor_before, merged_before, field_sources, state, moving)"
            " VALUES (CAST(:m AS uuid), CAST(:s AS uuid), CAST(:a AS uuid), CAST(:me AS uuid),"
            " now(), CAST(:sb AS jsonb), CAST(:ab AS jsonb), CAST(:fs AS jsonb), 'done', true)"
        ),
        {
            "m": merge_id, "s": pair.s, "a": pair.a, "me": caller_id,
            "sb": jsonb(pair.survivor), "ab": jsonb(pair.merged), "fs": jsonb(sources),
        },
    )  # fmt: skip
    # Only the composite client FKs are deferrable; children and parents move in turn.
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    arm_merge(session, merge_id, moving=True)
    _refuse_money(session, holders)
    revoke_portal(session, (pair.s, pair.a))

    ledger = Ledger(session, merge_id)
    merger = _Merger(session, ledger, pair, caller_id, choices, clinicians)
    merger.grants_onto_survivor(grants)
    holder = carrier(clinician_grants(session, clinicians, (pair.s, pair.a)), pair.s, pair.a)
    if holder is None:  # pragma: no cover — the grants step just gave one
        raise MergeRefused("no_clinician", "No clinician holds both records.")
    merger.move_all(holder)
    merged_at = session.execute(
        text("SELECT merged_at FROM client_merges WHERE id = CAST(:m AS uuid)"), {"m": merge_id}
    ).scalar_one()
    write_patient(
        ledger,
        pair.a,
        {"deleted_at": merged_at, "merged_at": merged_at, "merged_into_id": pair.s},
        holder,
    )
    write_patient(ledger, pair.s, values, holder)
    merger.retire_away_grants(grants)
    _finish(ledger, merge_id, pair.s, holder)
    return MergeResult(
        merge_id=merge_id,
        survivor_id=pair.s,
        merged_id=pair.a,
        counts=dict(sorted(ledger.counts.items())),
        from_merged=sorted(name for name, side in sources.items() if side == "merged"),
        last_name=values["last_name"],
    )


def _finish(ledger: Ledger, merge_id: str, survivor_id: str, holder: str) -> None:
    survivor_after = ledger.run(
        "SELECT to_jsonb(p) FROM patients p WHERE p.id = CAST(:p AS uuid)",
        {"p": survivor_id},
        as_user=holder,
    )
    ledger.session.execute(
        text(
            "UPDATE client_merges SET survivor_after = CAST(:sa AS jsonb)"
            " WHERE id = CAST(:m AS uuid)"
        ),
        {"sa": jsonb(survivor_after[0]), "m": merge_id},
    )
    arm_merge(ledger.session, merge_id, moving=False)
