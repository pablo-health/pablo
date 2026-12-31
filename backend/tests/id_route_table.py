# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Each route that takes an id in its path, and what shows another clinician cannot use it.

``test_id_route_cases`` fails on a mounted route with a path parameter that is
missing here, unless its dependencies already decide the question (see that
module). A ``Case`` names a test, ``"<path>::<function>"`` under
``backend/tests_integration`` (``<path>::<Class>::<method>`` for a method), in
which clinician B, holding no grant on clinician A's client, sends A's id on
that route, gets what an unknown id gets and changes nothing. An ``Exempt`` says
why no such test applies. A ``Pending`` route has no case yet and names the bead
that adds one (or its exemption).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    test: str


@dataclass(frozen=True)
class Exempt:
    reason: str


@dataclass(frozen=True)
class Pending:
    """A route with no case yet, and the open bead that adds one.

    Closing that bead means turning each of its routes here into a ``Case`` or
    an ``Exempt``; a closed bead left on a ``Pending`` is a stale entry.
    """

    bead: str


_NOTES = "api/test_cross_clinician_notes_routes.py::test_blake_cannot_reach_averys_note"
_SESSIONS = "api/test_cross_clinician_sessions_routes.py::test_blake_cannot_reach_averys_session"
_DOCUMENTS = "api/test_cross_clinician_documents_routes.py::test_blake_cannot_reach_averys_document"
_EXPORTS = "api/test_cross_clinician_export_routes.py::test_blake_cannot_export_averys_client"
_THREADS = (
    "api/test_cross_clinician_message_thread_routes.py::test_blake_cannot_reach_averys_thread"
)
_CHAT = "api/test_cross_clinician_chat_routes.py::test_blake_cannot_reach_averys_conversation"
_MERGES = "api/test_client_merge_routes.py::"
_MERGED_AWAY = "test_merged_away_chart_points_at_the_survivor_and_undo_is_owner_only"
_GRANTS = (
    "api/test_patient_clinicians_routes.py::TestNoSay::"
    "test_an_outsider_gets_404_for_a_real_client_and_a_made_up_one"
)

_PANELS = (
    "api/test_panel_application_routes.py::TestAColleaguesRow::"
    "test_a_colleagues_row_answers_as_an_unknown_one_and_is_untouched"
)

_GROUPS = (
    "api/test_groups_routes.py::TestWhoMay::test_only_leaders_and_admins_read_or_change_a_group"
)

_GROUP_SESSIONS = (
    "api/test_group_session_routes.py::TestWhoMay::"
    "test_a_clinician_outside_the_group_reaches_none_of_it"
)

_GROUP_NOTES = (
    "api/test_group_notes_routes.py::TestWhoMayWrite::"
    "test_only_a_leader_writes_and_only_after_the_session_ends"
)

_REMOVED = Case(
    "api/test_removed_appointments.py::TestActions::"
    "test_anything_but_a_removed_clinicians_upcoming_appointment_is_404"
)
_IMPORT_RUNS = (
    "api/test_import_run_visibility.py::"
    "test_a_clinician_who_is_not_owner_or_admin_cannot_reach_a_run"
)
_OWN_ROWS = (
    "The handler looks the parameter up only among the caller's own rows (it passes the "
    "caller's user id), so a colleague's id finds nothing to reach."
)
_BAA = "Returns the text of an agreement version from a file; nothing per clinician or client."
_NOTE_TYPES = (
    "The key names a note-type definition, the same for every clinician of the practice; "
    "no client data is behind it."
)
_DEFINITIONS = (
    "The code names a diagnostic definition, reference data that is not about any client."
)
_NPPES = (
    "Looks a number up in the public NPI registry and stores nothing; no client data is behind it."
)
_EHR_ROUTES = (
    "The parameter names an EHR system in a shared catalog of navigation steps, which holds "
    "no client data."
)

# The routes with no case yet, one bead per area.
_SCHEDULING = Pending("PABLO-mhws.1")
_BILLING = Pending("PABLO-mhws.2")
_INTAKE = Pending("PABLO-mhws.3")
_SESSIONS_REST = Pending("PABLO-mhws.4")
_RECORD = Pending("PABLO-mhws.5")
_CHART = Pending("PABLO-mhws.6")
_OPERATIONS = Pending("PABLO-mhws.7")

ROUTES: dict[str, Case | Exempt | Pending] = {
    "DELETE /api/appointment-types/{appointment_type_id}": _SCHEDULING,
    "PATCH /api/appointment-types/{appointment_type_id}": _SCHEDULING,
    "GET /api/appointment-types/{appointment_type_id}/when": _SCHEDULING,
    "PUT /api/appointment-types/{appointment_type_id}/when": _SCHEDULING,
    "DELETE /api/appointments/{appointment_id}": _SCHEDULING,
    "GET /api/appointments/{appointment_id}": _SCHEDULING,
    "PATCH /api/appointments/{appointment_id}": _SCHEDULING,
    "DELETE /api/appointments/{appointment_id}/cancel-series": _SCHEDULING,
    "GET /api/appointments/{appointment_id}/billing-codes": _SCHEDULING,
    "PUT /api/appointments/{appointment_id}/billing-codes": _SCHEDULING,
    "POST /api/appointments/{appointment_id}/edit-series": _SCHEDULING,
    "POST /api/appointments/{appointment_id}/google-change": _SCHEDULING,
    "POST /api/appointments/{appointment_id}/start-session": _SCHEDULING,
    "DELETE /api/auth/passkey/credentials/{credential_id}": Exempt(_OWN_ROWS),
    "DELETE /api/availability/rules/{rule_id}": _SCHEDULING,
    "PATCH /api/availability/rules/{rule_id}": _SCHEDULING,
    "DELETE /api/availability/rules/{rule_id}/exceptions/{day}": _SCHEDULING,
    "PUT /api/availability/rules/{rule_id}/exceptions/{day}": _SCHEDULING,
    "PATCH /api/away-periods/{period_id}": _OPERATIONS,
    "GET /api/away-periods/{period_id}/coverage-activity": _OPERATIONS,
    "POST /api/away-periods/{period_id}/end": _OPERATIONS,
    "DELETE /api/booking-links/{link_id}": _SCHEDULING,
    "PATCH /api/booking-links/{link_id}": _SCHEDULING,
    "DELETE /api/chat/conversations/{conversation_id}": Case(_CHAT),
    "GET /api/chat/conversations/{conversation_id}": Case(_CHAT),
    "PATCH /api/chat/conversations/{conversation_id}": Case(_CHAT),
    "POST /api/chat/conversations/{conversation_id}/messages": Case(_CHAT),
    "POST /api/chat/conversations/{conversation_id}/messages/{message_id}/save-as-note": Case(
        _CHAT
    ),
    "POST /api/claims/from-session/{appointment_id}": _BILLING,
    "POST /api/claims/holds/{hold_id}/acknowledge": _BILLING,
    "POST /api/claims/holds/{hold_id}/resolve": _BILLING,
    "POST /api/claims/reminders/{reminder_id}/complete": _BILLING,
    "GET /api/claims/{claim_id}": _BILLING,
    "GET /api/claims/{claim_id}/cms1500.pdf": Case(_EXPORTS),
    "POST /api/claims/{claim_id}/correct": _BILLING,
    "POST /api/claims/{claim_id}/status": _BILLING,
    "POST /api/claims/{claim_id}/validate": _BILLING,
    "POST /api/claims/{claim_id}/void": _BILLING,
    "DELETE /api/compliance/documents/{document_id}": _OPERATIONS,
    "GET /api/compliance/documents/{document_id}/file": _OPERATIONS,
    "DELETE /api/compliance/{item_id}": _OPERATIONS,
    "PUT /api/compliance/{item_id}": _OPERATIONS,
    "POST /api/compliance/{item_id}/complete": _OPERATIONS,
    "GET /api/compliance/{item_id}/documents": _OPERATIONS,
    "POST /api/compliance/{item_id}/documents": _OPERATIONS,
    "POST /api/covering/{period_id}/accept": _OPERATIONS,
    "POST /api/covering/{period_id}/decline": _OPERATIONS,
    "PUT /api/credentialing/checklist/confirmations/{field_key}": Exempt(_OWN_ROWS),
    "GET /api/credentialing/nppes/{npi}": Exempt(_NPPES),
    "DELETE /api/credentialing/panel-applications/{application_id}": Case(_PANELS),
    "PATCH /api/credentialing/panel-applications/{application_id}": Case(_PANELS),
    "DELETE /api/diagnostic-assessments/{assessment_id}": _CHART,
    "GET /api/diagnostic-assessments/{assessment_id}": _CHART,
    "GET /api/diagnostic-definitions/{code}/prescribing-support": Exempt(_DEFINITIONS),
    "DELETE /api/documents/{document_id}": Case(_DOCUMENTS),
    "GET /api/documents/{document_id}": Case(_DOCUMENTS),
    "GET /api/documents/{document_id}/file": Case(_DOCUMENTS),
    "POST /api/documents/{document_id}/finalize": Case(_DOCUMENTS),
    "GET /api/ehr-routes/{ehr_system}": Exempt(_EHR_ROUTES),
    "PATCH /api/ehr-routes/{ehr_system}/steps/{step_index}": Exempt(_EHR_ROUTES),
    "DELETE /api/ical-sync/{ehr_system}": Exempt(_OWN_ROWS),
    "POST /api/inbox/portal_message/{source_id}/handle-earlier": _OPERATIONS,
    "POST /api/inbox/{kind}/{source_id}/dismiss": _OPERATIONS,
    "POST /api/inbox/{kind}/{source_id}/restore": _OPERATIONS,
    "POST /api/inbox/{kind}/{source_id}/snooze": _OPERATIONS,
    "GET /api/intake/blank-forms/{form_id}/file": _INTAKE,
    "GET /api/intake/documents/keys/{document_key}/published": _INTAKE,
    "GET /api/intake/documents/{document_id}": _INTAKE,
    "GET /api/intake/templates/{template_id}": _INTAKE,
    "GET /api/intake/templates/{template_id}/versions/{version_id}": _INTAKE,
    "GET /api/message-threads/{thread_id}": Case(_THREADS),
    "POST /api/message-threads/{thread_id}/assign": Case(_THREADS),
    "POST /api/message-threads/{thread_id}/close": Case(_THREADS),
    "GET /api/message-threads/{thread_id}/export": Case(_THREADS),
    "POST /api/message-threads/{thread_id}/read": Case(_THREADS),
    "POST /api/message-threads/{thread_id}/reopen": Case(_THREADS),
    "POST /api/message-threads/{thread_id}/replies": Case(_THREADS),
    "GET /api/migration/runs/{run_id}": Case(_IMPORT_RUNS),
    "POST /api/migration/runs/{run_id}/apply": Case(_IMPORT_RUNS),
    "DELETE /api/migration/runs/{run_id}/archive": Case(_IMPORT_RUNS),
    "GET /api/migration/runs/{run_id}/files": Case(_IMPORT_RUNS),
    "POST /api/migration/runs/{run_id}/undo": Case(_IMPORT_RUNS),
    "GET /api/note-types/{key}": Exempt(_NOTE_TYPES),
    "GET /api/notes/{note_id}": Case(_NOTES),
    "PATCH /api/notes/{note_id}": Case(_NOTES),
    "POST /api/notes/{note_id}/addenda": Case(_NOTES),
    "GET /api/notes/{note_id}/chart-proposals": _SESSIONS_REST,
    "POST /api/notes/{note_id}/chart-proposals/retry": _SESSIONS_REST,
    "POST /api/notes/{note_id}/chart-proposals/{proposal_id}/decision": _SESSIONS_REST,
    "POST /api/notes/{note_id}/finalize": Case(_NOTES),
    "GET /api/notes/{note_id}/mdm": _SESSIONS_REST,
    "PUT /api/notes/{note_id}/mdm": _SESSIONS_REST,
    "POST /api/notes/{note_id}/mdm/apply": _SESSIONS_REST,
    "POST /api/notes/{note_id}/sign": Case(_NOTES),
    "GET /api/notes/{note_id}/signing": Case(_NOTES),
    "POST /api/notes/{note_id}/unlock": Case(_NOTES),
    "GET /api/notes/{note_id}/cosign": Case(_NOTES),
    "POST /api/notes/{note_id}/cosign": Case(_NOTES),
    "POST /api/notes/{note_id}/cosign/return": Case(_NOTES),
    "POST /api/notes/{note_id}/cosign/resubmit": Case(_NOTES),
    "DELETE /api/outcome-measures/{measure_id}": _CHART,
    "GET /api/outcome-measures/{measure_id}": _CHART,
    "DELETE /api/patients/{patient_id}": _RECORD,
    "GET /api/patients/{patient_id}": Case(_GRANTS),
    "PATCH /api/patients/{patient_id}": _RECORD,
    "GET /api/patients/{patient_id}/activity": _CHART,
    "GET /api/patients/{patient_id}/ai-consent": _CHART,
    "POST /api/patients/{patient_id}/ai-consent": _CHART,
    "PUT /api/patients/{patient_id}/allergies": _CHART,
    "GET /api/patients/{patient_id}/balance": _BILLING,
    "GET /api/patients/{patient_id}/charge-amount": _BILLING,
    "POST /api/patients/{patient_id}/charge-balance": _BILLING,
    "POST /api/patients/{patient_id}/charges": _BILLING,
    "GET /api/patients/{patient_id}/charges": _BILLING,
    "GET /api/patients/{patient_id}/chart-history": _CHART,
    "DELETE /api/patients/{patient_id}/chart-history/{key}": _CHART,
    "PUT /api/patients/{patient_id}/chart-history/{key}": _CHART,
    "GET /api/patients/{patient_id}/chart-proposals": _CHART,
    "GET /api/patients/{patient_id}/claims": _BILLING,
    "GET /api/patients/{patient_id}/clinicians": Case(_GRANTS),
    "GET /api/patients/{patient_id}/merge-preview": Case(f"{_MERGES}test_preview_role_matrix"),
    "POST /api/patients/{patient_id}/merge": Case(
        f"{_MERGES}test_merge_refused_without_merge_on_both"
    ),
    "GET /api/patients/{patient_id}/merges": Case(f"{_MERGES}{_MERGED_AWAY}"),
    "GET /api/patient-merges/{merge_id}/undo-preview": Case(f"{_MERGES}{_MERGED_AWAY}"),
    "POST /api/patient-merges/{merge_id}/undo": Case(f"{_MERGES}{_MERGED_AWAY}"),
    "PUT /api/patients/{patient_id}/clinicians/{user_id}": Case(_GRANTS),
    "DELETE /api/patients/{patient_id}/clinicians/{user_id}": Case(_GRANTS),
    "GET /api/groups/clients/{patient_id}": Case(
        "api/test_group_member_views.py::TestTheChart::"
        "test_a_clinician_who_does_not_treat_the_client_gets_not_found"
    ),
    "GET /api/groups/{group_id}": Case(_GROUPS),
    "PATCH /api/groups/{group_id}": Case(_GROUPS),
    "POST /api/groups/{group_id}/end": Case(_GROUPS),
    "POST /api/groups/{group_id}/members": Case(_GROUPS),
    "DELETE /api/groups/{group_id}/members/{patient_id}": Case(_GROUPS),
    "GET /api/groups/{group_id}/sessions/{session_id}": Case(_GROUP_SESSIONS),
    "POST /api/groups/{group_id}/sessions/{session_id}/start": Case(_GROUP_SESSIONS),
    "PUT /api/groups/{group_id}/sessions/{session_id}/attendance/{patient_id}": Case(
        _GROUP_SESSIONS
    ),
    "POST /api/groups/{group_id}/sessions/{session_id}/everyone-here": Case(_GROUP_SESSIONS),
    "POST /api/groups/{group_id}/sessions/{session_id}/end": Case(_GROUP_SESSIONS),
    "GET /api/groups/{group_id}/sessions/{session_id}/notes": Case(_GROUP_NOTES),
    "PUT /api/groups/{group_id}/sessions/{session_id}/notes/summary": Case(_GROUP_NOTES),
    "PUT /api/groups/{group_id}/sessions/{session_id}/notes/members/{patient_id}": Case(
        _GROUP_NOTES
    ),
    "POST /api/groups/{group_id}/sessions/{session_id}/notes/members/{patient_id}/names": Case(
        _GROUP_NOTES
    ),
    "POST /api/groups/{group_id}/sessions/{session_id}/notes/sign": Case(_GROUP_NOTES),
    "POST /api/patients/{patient_id}/close-chart": _RECORD,
    "POST /api/patients/{patient_id}/coverage": _BILLING,
    "DELETE /api/patients/{patient_id}/coverage": _BILLING,
    "GET /api/patients/{patient_id}/coverage": _BILLING,
    "PATCH /api/patients/{patient_id}/coverage": _BILLING,
    "POST /api/patients/{patient_id}/coverage/verify": _BILLING,
    "POST /api/patients/{patient_id}/diagnostic-assessments": _CHART,
    "GET /api/patients/{patient_id}/diagnostic-assessments": _CHART,
    "GET /api/patients/{patient_id}/documents": Case(_DOCUMENTS),
    "POST /api/patients/{patient_id}/documents/init": Case(_DOCUMENTS),
    "GET /api/patients/{patient_id}/export": Case(_EXPORTS),
    "POST /api/patients/{patient_id}/good-faith-estimates": _BILLING,
    "GET /api/patients/{patient_id}/good-faith-estimates": _BILLING,
    "PATCH /api/patients/{patient_id}/good-faith-estimates/{estimate_id}": _BILLING,
    "GET /api/patients/{patient_id}/good-faith-estimates/{estimate_id}": _BILLING,
    "POST /api/patients/{patient_id}/good-faith-estimates/{estimate_id}/issue": _BILLING,
    "GET /api/patients/{patient_id}/good-faith-estimates/{estimate_id}/pdf": _BILLING,
    "POST /api/patients/{patient_id}/good-faith-estimates/{estimate_id}/void": _BILLING,
    "POST /api/patients/{patient_id}/homework": _CHART,
    "GET /api/patients/{patient_id}/homework": _CHART,
    "PATCH /api/patients/{patient_id}/homework/{assignment_id}": _CHART,
    "POST /api/patients/{patient_id}/homework/{assignment_id}/withdraw": _CHART,
    "GET /api/patients/{patient_id}/import-origin": _CHART,
    "POST /api/patients/{patient_id}/intake-assignments": _INTAKE,
    "GET /api/patients/{patient_id}/intake-assignments": _INTAKE,
    "GET /api/patients/{patient_id}/intake-assignments/{assignment_id}": _INTAKE,
    "POST /api/patients/{patient_id}/intake-assignments/{assignment_id}/accept": _INTAKE,
    "GET /api/patients/{patient_id}/intake-assignments/{assignment_id}/artifacts": _INTAKE,
    "POST /api/patients/{patient_id}/intake-assignments/{assignment_id}/chart-proposals/{proposal_id}/decision": _INTAKE,  # noqa: E501
    "GET /api/patients/{patient_id}/intake-assignments/{assignment_id}/export": Case(_EXPORTS),
    "POST /api/patients/{patient_id}/intake-assignments/{assignment_id}/items/{item_id}/clinician-entry": _INTAKE,  # noqa: E501
    "POST /api/patients/{patient_id}/intake-assignments/{assignment_id}/request-correction": _INTAKE,  # noqa: E501
    "GET /api/patients/{patient_id}/intake-assignments/{assignment_id}/review": _INTAKE,
    "POST /api/patients/{patient_id}/intake-assignments/{assignment_id}/withdraw": _INTAKE,
    "GET /api/patients/{patient_id}/intake-submissions": _INTAKE,
    "POST /api/patients/{patient_id}/medications": _CHART,
    "GET /api/patients/{patient_id}/medications": _CHART,
    "DELETE /api/patients/{patient_id}/medications/{medication_id}": _CHART,
    "PATCH /api/patients/{patient_id}/medications/{medication_id}": _CHART,
    "GET /api/patients/{patient_id}/message-threads": Case(_THREADS),
    "POST /api/patients/{patient_id}/notes": Case(_NOTES),
    "GET /api/patients/{patient_id}/notes": Case(_NOTES),
    "POST /api/patients/{patient_id}/outcome-measures": _CHART,
    "GET /api/patients/{patient_id}/outcome-measures": _CHART,
    "POST /api/patients/{patient_id}/payment-method": _BILLING,
    "GET /api/patients/{patient_id}/payment-method": _BILLING,
    "POST /api/patients/{patient_id}/payment-method/setup": _BILLING,
    "POST /api/patients/{patient_id}/payments": _BILLING,
    "GET /api/patients/{patient_id}/portal-access": _RECORD,
    "DELETE /api/patients/{patient_id}/portal-access": _RECORD,
    "POST /api/patients/{patient_id}/portal-invite": _RECORD,
    "POST /api/patients/{patient_id}/portal-invite/preview": _RECORD,
    "POST /api/patients/{patient_id}/preferences": _CHART,
    "GET /api/patients/{patient_id}/preferences": _CHART,
    "PATCH /api/patients/{patient_id}/preferences/{preference_id}": _CHART,
    "POST /api/patients/{patient_id}/preferences/{preference_id}/retire": _CHART,
    "POST /api/patients/{patient_id}/problems": _CHART,
    "GET /api/patients/{patient_id}/problems": _CHART,
    "PUT /api/patients/{patient_id}/problems/order": _CHART,
    "DELETE /api/patients/{patient_id}/problems/{problem_id}": _CHART,
    "PATCH /api/patients/{patient_id}/problems/{problem_id}": _CHART,
    "POST /api/patients/{patient_id}/reopen-chart": _RECORD,
    "POST /api/patients/{patient_id}/restore": _RECORD,
    "POST /api/patients/{patient_id}/sessions/import": _SESSIONS_REST,
    "POST /api/patients/{patient_id}/sessions/upload": Case(_SESSIONS),
    "GET /api/patients/{patient_id}/statement": Case(_EXPORTS),
    "GET /api/patients/{patient_id}/superbill": Case(_EXPORTS),
    "POST /api/patients/{patient_id}/transfer": Case(_GRANTS),
    "POST /api/patients/{patient_id}/waitlist": _SCHEDULING,
    "GET /api/patients/{patient_id}/waitlist": _SCHEDULING,
    "POST /api/patients/{patient_id}/write-offs": _BILLING,
    "GET /api/payers/{payer_row_id}/enrollments": _BILLING,
    "GET /api/payers/{payer_row_id}/enrollments/{transaction_type}/documents/{document_id}": _BILLING,  # noqa: E501
    "GET /api/payers/{payer_row_id}/enrollments/{transaction_type}/tasks": _BILLING,
    "GET /api/payers/{payer_row_id}/enrollments/{transaction_type}/tasks/{task_id}/links/{link_index}": _BILLING,  # noqa: E501
    "PUT /api/practice/admins/{user_id}": _OPERATIONS,
    "DELETE /api/practice/admins/{user_id}": _OPERATIONS,
    "PUT /api/practice/calendar-visibility/{user_id}": _OPERATIONS,
    "DELETE /api/practice/domains/{domain}": _OPERATIONS,
    "POST /api/practice/domains/{domain}/primary": _OPERATIONS,
    "GET /api/practice/members/{user_id}/clients": _OPERATIONS,
    "POST /api/practice/members/{user_id}/remove": _OPERATIONS,
    "POST /api/practice/members/removed-appointments/{appointment_id}/cancel": _REMOVED,
    "POST /api/practice/members/removed-appointments/{appointment_id}/reassign": _REMOVED,
    "PUT /api/practice/roles/{user_id}/kind": _OPERATIONS,
    "PUT /api/practice/roles/{user_id}/{role}": _OPERATIONS,
    "DELETE /api/practice/roles/{user_id}/{role}": _OPERATIONS,
    "POST /api/practice/website/versions/{version}/live": _OPERATIONS,
    "GET /api/refill-requests/{request_id}": _CHART,
    "POST /api/refill-requests/{request_id}/decision": _CHART,
    "GET /api/sessions/{session_id}": Case(_SESSIONS),
    "PATCH /api/sessions/{session_id}": _SESSIONS_REST,
    "POST /api/sessions/{session_id}/dictations": Case(_SESSIONS),
    "GET /api/sessions/{session_id}/dictations": Case(_SESSIONS),
    "PATCH /api/sessions/{session_id}/finalize": Case(_SESSIONS),
    "POST /api/sessions/{session_id}/note/redraft": _SESSIONS_REST,
    "PUT /api/sessions/{session_id}/psychotherapy-window": _SESSIONS_REST,
    "PATCH /api/sessions/{session_id}/rating": _SESSIONS_REST,
    "POST /api/sessions/{session_id}/restore": _SESSIONS_REST,
    "PATCH /api/sessions/{session_id}/status": _SESSIONS_REST,
    "POST /api/sessions/{session_id}/transcript": Case(_SESSIONS),
    "POST /api/sessions/{session_id}/upload-audio": Case(_SESSIONS),
    "POST /api/sessions/{session_id}/upload-audio/finalize": Case(_SESSIONS),
    "POST /api/sessions/{session_id}/upload-audio/init": Case(_SESSIONS),
    "GET /api/sessions/{session_id}/visit-times": _SESSIONS_REST,
    "DELETE /api/supervision/{relationship_id}": _OPERATIONS,
    "PUT /api/supervision/{relationship_id}": _OPERATIONS,
    "POST /api/supervision/{relationship_id}/hours": _OPERATIONS,
    "GET /api/supervision/{relationship_id}/hours": _OPERATIONS,
    "DELETE /api/tasks/documents/{document_id}": _OPERATIONS,
    "GET /api/tasks/documents/{document_id}/file": _OPERATIONS,
    "DELETE /api/tasks/{task_id}": _OPERATIONS,
    "GET /api/tasks/{task_id}": _OPERATIONS,
    "PUT /api/tasks/{task_id}": _OPERATIONS,
    "POST /api/tasks/{task_id}/complete": _OPERATIONS,
    "GET /api/tasks/{task_id}/documents": _OPERATIONS,
    "POST /api/tasks/{task_id}/documents": _OPERATIONS,
    "GET /api/users/baa/{version}": Exempt(_BAA),
    "DELETE /api/users/me/devices/{install_id}": Exempt(_OWN_ROWS),
    "DELETE /api/waitlist/{entry_id}": _SCHEDULING,
    "PATCH /api/waitlist/{entry_id}": _SCHEDULING,
}
