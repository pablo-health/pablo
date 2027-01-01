# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The tenant tables row-level security is deliberately left off for.

Their isolation boundary is the tenant schema (``search_path``), not a per-row
predicate. ``app.db`` re-exports the two functions; ``infer_rls_on_schema``
acts on the set and ``rls_forced_tenant_tables`` reports its complement.
"""

from __future__ import annotations

# Tenant tables that a deployment knows are NOT row-scoped — their
# isolation boundary is the tenant schema (search_path), not a per-row
# predicate — but that carry an ``id`` column and so would otherwise be
# rejected by ``infer_rls_on_schema``'s deny-all guard. Core ships none;
# a deployment that adds its own non-row-scoped tenant tables registers
# them here (see ``register_overlay_not_row_scoped``) so the guard treats
# them exactly like core's own entries (``_CORE_NOT_ROW_SCOPED``).
_OVERLAY_NOT_ROW_SCOPED: set[str] = set()

# The tables core itself knows are not row-scoped. Named once, here, rather
# than spelled inline where it is used: it is needed in two places, and while
# it was a literal in both, adding an entry meant remembering both — the
# per-table notes below had already drifted out of step with the set they
# describe.
#   * ehr_routes — tenant-level EHR automation config keyed by ``ehr_system``,
#     with no owning user. Its sibling ``ehr_prompts`` carries none of the
#     scoping columns so it is never even considered; ehr_routes is only
#     considered because it carries an ``id``.
#   * scheduling_policy — practice-level booking policy, a singleton row with
#     no ``user_id`` / ``patient_id``.
#   * practice_billing_profile — the practice's billing identity (tax id,
#     billing NPI, address), a singleton row with no ``user_id`` /
#     ``patient_id`` — same shape and same reason as scheduling_policy.
#   * payers — the practice's list of insurance payers, referenced by each
#     client's coverage on file. Practice-level like the two above: no
#     ``user_id`` / ``patient_id``, considered only because it carries an
#     ``id``. The per-client rows that point at it (``patient_coverage``)
#     DO carry ``patient_id`` and get the patient-access policy.
#   * users — vestigial per-tenant table. Runtime identity lives in the
#     platform schema; nothing reads this per-tenant copy.
#   * intake_packet_templates / intake_packet_versions /
#     intake_item_definitions — the practice's own intake forms and the
#     questions on them. Practice-level like the three above: a form is the
#     same paperwork whoever it is sent to, so there is no ``user_id`` /
#     ``patient_id`` to key a policy on, and they are considered only
#     because they carry an ``id``. What a patient ANSWERS is a different
#     table entirely, and that one is per-patient and row-scoped.
#   * instrument_license_attestations — the practice's record that it holds
#     permission to use a use-restricted instrument. Practice-level for the
#     same reason as the intake tables: a licence is held by the practice,
#     and ``attested_by`` names who recorded it rather than who owns it.
#   * practice_note_types — the note formats a practice defined itself, one
#     row per saved version. Practice-level for the same reason as the
#     intake tables: a note format is the same whichever client a note is
#     about. What a note SAYS lives in ``notes``, which is per-patient and
#     row-scoped.
#   * intake_documents — the consent documents a practice asks people to
#     read and sign, one row per version. Practice-level for the same
#     reason as the three above: the text is the same whoever it is sent
#     to. What somebody SIGNED is a different table, per-patient and
#     row-scoped.
#   * intake_blank_forms — the practice's own empty paperwork, offered for
#     download by a question that asks for a form back on paper. The same
#     reasoning as intake_documents one line up: a blank form is the
#     practice's stationery, identical whoever it is sent to, and holds
#     nothing about anybody. What somebody SENDS BACK is a patient document
#     linked by a per-patient artifact row, and both of those are
#     row-scoped.
#   * companion_auth_challenges / companion_sessions and the portal_* passkey
#     tables — portal sign-in (``app.portal``). They carry ``patient_id``, so
#     the generic branch would hand them the clinician ``has_patient_access``
#     policy, which sign-in can never satisfy: redeeming an invitation or
#     finishing a passkey ceremony runs BEFORE any principal exists. Their
#     boundary is the tenant schema, entered from the signature-verified
#     token's tenant claim, or the practice the portal host resolves to.
#     Arming ``app.current_patient_id`` before step-up was rejected as an
#     auth-strength inversion.
_CORE_NOT_ROW_SCOPED: frozenset[str] = frozenset(
    {
        "ehr_routes",
        "scheduling_policy",
        "practice_billing_profile",
        "payers",
        "users",
        "intake_packet_templates",
        "intake_packet_versions",
        "intake_item_definitions",
        "intake_documents",
        "instrument_license_attestations",
        "practice_note_types",
        "intake_blank_forms",
        "companion_auth_challenges",
        "companion_sessions",
        "portal_passkey_credentials",
        "portal_passkey_challenges",
        "portal_known_browsers",
        "portal_sign_in_approvals",
        "portal_client_protection",
        "portal_step_up_texts",
        # ``import_runs`` — one row per archive import a practice ran. Its preview
        # names every client in the archive (name, birthday, contact details), so
        # it is not content-free; but importing is the practice owner's and
        # admins' act, and that separation between clinicians is enforced in
        # ``app.routes.migration``, not by a row policy. Its ``id`` would
        # otherwise trip the force-RLS pre-flight with no policy shape that fits
        # (no ``user_id`` and no ``patient_id``). ``import_records``, the per-row
        # ledger beside it, needs no entry: its key is the source system's record
        # id, so it has none of the columns the pre-flight looks for.
        "import_runs",
        # ``practice_admins`` — who the owner has made a practice admin. Its
        # ``user_id`` would earn it the generic "your own rows" policy, but
        # the owner reads every row to decide who is an admin, and any
        # clinician's request asks whether they are one. The schema is the
        # boundary; the grant and revoke routes are the owner's alone.
        "practice_admins",
        # ``practice_staff`` and ``practice_member_roles`` — each member's kind
        # and per-practice roles. Same reason as ``practice_admins``: whoever
        # sets them reads every row, and any request asks about its own.
        "practice_staff",
        "practice_member_roles",
        # ``clinician_calendar_visibility`` — how much of colleagues' calendars
        # each clinician sees. Same reason: the owner or an admin sets every row.
        "clinician_calendar_visibility",
        # ``supervision_pairings`` — who supervises whom. Same reason: the owner
        # or an admin records every row, and signing a note reads the author's.
        "supervision_pairings",
        # ``clinician_away_periods`` — when a clinician is away and what their
        # clients are told. Its ``user_id`` would earn it the "your own rows"
        # policy, but a client writing in reads their clinician's period to
        # be acknowledged, and colleagues read it to know who is out. It names
        # no patient; the schema is the boundary, and the routes let only the
        # clinician it belongs to change it.
        "clinician_away_periods",
        # The eligibility refresh's run and pass rows: counts and vendor batch
        # ids, no client. Starting and reading a run is a practice admin's act
        # (``app.routes.eligibility_refresh``); the per-client items carry
        # ``patient_id`` and are row-scoped.
        "eligibility_refresh_runs",
        "eligibility_refresh_passes",
        # A group's name, time, place and leaders: no clinical text. Its sessions
        # carry the shared summary and are row-scoped to these leaders, which a
        # policy on ``group_leaders`` reading itself could not be.
        "groups",
        "group_leaders",
        # The practice's offices: names and addresses, no client and no clinician.
        # Every clinician reads them to paint a week; owners and admins edit them.
        "practice_locations",
        # Coverage CSV uploads: who uploaded which file, its size and row counts.
        # No client column; the file itself is in storage, read only server side.
        # Listing, re-running and deleting are a practice admin's acts.
        "coverage_uploads",
        # The practice's Drive grant and copies folder: no client column, and
        # connecting, reading and disconnecting are a practice admin's acts.
        "practice_drive_copy",
    }
)


def not_row_scoped_tenant_tables() -> set[str]:
    """Every tenant table row-level security is deliberately left OFF for.

    The core entries above plus anything a deployment registered through
    ``register_overlay_not_row_scoped``. Their isolation boundary is the
    tenant schema (search_path), not a per-row predicate, so forcing RLS on
    them would leave a table with no policy — a silent deny-all under a
    NOBYPASSRLS role.

    Exposed as an accessor so that ``infer_rls_on_schema`` (which acts on
    the set) and ``rls_forced_tenant_tables`` (which reports the complement)
    read the same answer, and so anything checking the invariant from
    outside can ask rather than re-derive.
    """
    return set(_CORE_NOT_ROW_SCOPED) | _OVERLAY_NOT_ROW_SCOPED


def register_overlay_not_row_scoped(*table_names: str) -> None:
    """Register a deployment's own tenant tables as not-row-scoped.

    For a table whose isolation boundary is the tenant schema, not a row
    predicate: it then takes the same path as ``_CORE_NOT_ROW_SCOPED`` (RLS
    left off) instead of ``infer_rls_on_schema`` refusing it. Core registers none.
    """
    _OVERLAY_NOT_ROW_SCOPED.update(table_names)
