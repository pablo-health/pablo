# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""SQL definitions and column permissions for practice-wide lookups."""

from typing import NamedTuple

from .practice_directory_billing import BILL_VISIT_CODES_SQL, CALLER_BILLS_SQL, VISIT_CODES_SQL
from .staff_guards import HOLDS_CLIENTS, lock_sql

#: The role that owns the directory functions. Created by the platform chain.
DIRECTORY_ROLE = "pablo_practice_directory"
#: The role that owns the one function writing a visit's codes; the directory role reads only.
VISIT_CODER_ROLE = "pablo_visit_coder"
DIRECTORY_FUNCTION = "practice_client_directory"
OUTSIDE_APPOINTMENT_FUNCTION = "practice_outside_appointment"
CLAIM_SOURCE_FUNCTION = "practice_claim_source"
ENROLLMENT_FUNCTION = "practice_enrollment_status"
CALENDAR_FUNCTION = "practice_calendar"
SUMMARY_FUNCTION = "practice_clinician_summary"
CODE_VISIT_FUNCTION = "practice_code_visit"
BILLING_CLIENT_FUNCTION = "practice_billing_client"
CALLER_BILLS_FUNCTION = "practice_caller_bills"
VISIT_CODES_FUNCTION = "practice_visit_codes"
BILL_VISIT_CODES_FUNCTION = "practice_bill_visit_codes"
#: Where an operator finds how to create the role by hand.
DIRECTORY_ROLE_DOC = "docs/SELF_HOSTING_HIPAA_GUIDE.md#database-roles"

#: Everything the directory reads, and so everything the role may read there.
PATIENT_COLUMNS = (
    "id",
    "first_name",
    "last_name",
    "date_of_birth",
    "email",
    "phone",
    "status",
    "deleted_at",
)
#: ``starts_at`` is not read by the directory itself: ``has_patient_access``
#: reads it, under the ``patients`` policy the directory's read also meets.
GRANT_COLUMNS = ("patient_id", "user_id", "starts_at", "expires_at")
#: Everything the outside-appointment lookup reads: ids and a status, no
#: time, no patient.
APPOINTMENT_COLUMNS = (
    "id",
    "outside_source",
    "outside_calendar_id",
    "outside_event_id",
    "status",
    "created_at",
)
#: Everything the claim source reads: what claim assembly snapshots from the
#: visit, the client, the active coverage, the visit's type and the clinician
#: who held it. No note, transcript, intake answer or contact beyond the
#: claim's own fields.
CLAIM_APPOINTMENT_COLUMNS = (
    "id",
    "user_id",
    "patient_id",
    "appointment_type_id",
    "start_at",
    "service_code",
    "unit_count",
    "modifiers",
    "diagnosis_codes",
    "place_of_service",
    "video_link",
    "add_on_code",
    "codes_source",
    "note_em_code",
    "note_add_on_code",
    "billing_question",
    "billing_question_codes",
    "codes_reopened",
    "codes_changed_at",
)
CLAIM_PATIENT_COLUMNS = (
    "id",
    "first_name",
    "last_name",
    "date_of_birth",
    "sex",
    "address_line1",
    "address_line2",
    "city",
    "state",
    "postal_code",
    "phone",
    "deleted_at",
)
CLAIM_COVERAGE_COLUMNS = (
    "id",
    "patient_id",
    "payer_id",
    "member_id",
    "group_number",
    "plan_name",
    "subscriber_relationship",
    "subscriber_first_name",
    "subscriber_last_name",
    "subscriber_date_of_birth",
    "subscriber_sex",
    "subscriber_address_line1",
    "subscriber_address_line2",
    "subscriber_city",
    "subscriber_state",
    "subscriber_postal_code",
    "active",
    "created_at",
)
CLAIM_APPOINTMENT_TYPE_COLUMNS = ("id", "user_id", "default_fee_cents")
#: Enough of the client's charges to say whether one already paid the visit.
CLAIM_CHARGE_COLUMNS = ("id", "appointment_id", "kind", "status", "settled_by_charge_id")
#: What the billing read of one client returns: a name to bill and the client's own rate.
BILLING_CLIENT_PATIENT_COLUMNS = ("id", "first_name", "last_name", "rate_cents", "deleted_at")
#: What the enrollment lookup reads from the platform table. Its grant and
#: policy are on the platform chain, not here: the table is not per practice.
ENROLLMENT_COLUMNS = ("user_id", "practice_id", "payer_id", "status")
CLAIM_CLINICIAN_COLUMNS = ("user_id", "npi_number", "taxonomy_code")
#: What the practice calendar reads: each visit's clinician and time, and the
#: client's name, which it returns only to a caller holding a grant.
CALENDAR_APPOINTMENT_COLUMNS = ("id", "user_id", "patient_id", "start_at", "end_at", "status")
CALENDAR_PATIENT_COLUMNS = ("id", "first_name", "last_name", "deleted_at")
#: What the per-clinician summary reads: states, kinds, dates and amounts to
#: count and add up. It returns no client id.
SUMMARY_GRANT_COLUMNS = ("patient_id", "user_id", "role", "starts_at", "expires_at")
SUMMARY_PATIENT_COLUMNS = ("id", "status", "deleted_at")
SUMMARY_APPOINTMENT_COLUMNS = ("id", "user_id", "patient_id", "start_at", "status")
SUMMARY_NOTE_COLUMNS = ("session_id", "note_type", "finalized_at", "deleted_at")
SUMMARY_SESSION_COLUMNS = ("id", "user_id", "session_date", "status", "deleted_at")
SUMMARY_CLAIM_COLUMNS = ("id", "state", "adjudicated_at")
SUMMARY_CLAIM_LINE_COLUMNS = ("claim_id", "appointment_id", "line_number", "paid_cents")
SUMMARY_CHARGE_COLUMNS = (
    "appointment_id",
    "claim_id",
    "amount_cents",
    "refunded_cents",
    "kind",
    "status",
    "created_at",
)
#: What the billing policy on claims, claim_lines and claim_events reads. It
#: names no role, so the directory role evaluates it on every read of those
#: tables and needs these, with no policy of its own. Its read of
#: ``platform.practices`` is granted on the platform chain.
POLICY_READS = (
    ("practice_admins", ("user_id",)),
    ("practice_member_roles", ("user_id", "role")),
)

#: The read policy on each table a directory function reads, for the role alone.
DIRECTORY_POLICY = "rls_practice_directory_read"
_POLICY = DIRECTORY_POLICY
#: The same principal check the functions make, on the policies too: a
#: ``SET ROLE`` from a connection with no clinician armed reads nothing.
_ARMED = "coalesce(current_setting('app.current_user_id', true), '') <> ''"
#: The update policy on the table the visit coder writes, for that role alone.
VISIT_CODER_POLICY = "rls_visit_coder_write"
#: The visit coder's read of every visit, for a caller who bills: its writer for them needs it.
VISIT_CODER_READ_POLICY = "rls_visit_coder_read"
#: A row the role may write: one whose client the armed clinician holds a live grant on.
_GRANTED = (
    "{schema}.has_patient_access(patient_id, "
    "(current_setting('app.current_user_id', true))::character varying)"
)

#: Every column the visit coder writes: the visit's billing codes and nothing else.
CODED_COLUMNS = (
    "service_code",
    "add_on_code",
    "codes_source",
    "note_em_code",
    "note_add_on_code",
    "billing_question",
    "billing_question_codes",
    "codes_reopened",
    "codes_changed_at",
)
#: What a choice of codes writes: the codes, their source, the question it closes, and when.
CHOSEN_COLUMNS = (
    "service_code",
    "add_on_code",
    "codes_source",
    "billing_question",
    "billing_question_codes",
    "codes_changed_at",
)

# Substituted per schema, as the tenant template substitutes its own.
_SCHEMA = "__SCHEMA__"
_DIRECTORY_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_client_directory()
    RETURNS TABLE (
        id uuid,
        first_name character varying,
        last_name character varying,
        date_of_birth date,
        email character varying,
        phone character varying,
        clinician_ids uuid[]
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT p.id, p.first_name, p.last_name, p.date_of_birth, p.email, p.phone,
               coalesce(
                   array_agg(g.user_id ORDER BY g.user_id)
                       FILTER (WHERE g.user_id IS NOT NULL),
                   '{}'::uuid[]
               )
        FROM __SCHEMA__.patients p
        LEFT JOIN __SCHEMA__.patient_clinicians g
          ON g.patient_id = p.id
         AND (g.expires_at IS NULL OR g.expires_at > now())
        WHERE p.deleted_at IS NULL
          AND p.status <> 'pending'
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY p.id
    $$
"""
_OUTSIDE_APPOINTMENT_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_outside_appointment(
        p_source text, p_calendar_id text, p_event_id text
    )
    RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT a.id
        FROM __SCHEMA__.appointments a
        WHERE a.outside_source = p_source
          AND a.outside_calendar_id = p_calendar_id
          AND a.outside_event_id = p_event_id
          AND a.status <> 'cancelled'
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        ORDER BY a.created_at, a.id
        LIMIT 1
    $$
"""

# One visit, as a claim names it. The coverage is the client's active one,
# newest first, as the coverage repository picks it; the type and the
# profile are those of the clinician who held the session. ``visit_paid`` is
# ``payments.balance.visit_is_paid``: a session charge holding money, or a
# session bill stamped by a payment that holds it.
_CLAIM_SOURCE_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_claim_source(p_appointment_id uuid)
    RETURNS TABLE (
        appointment_id uuid,
        clinician_id uuid,
        patient_id uuid,
        appointment_type_id uuid,
        start_at timestamp with time zone,
        service_code character varying,
        unit_count integer,
        modifiers jsonb,
        diagnosis_codes jsonb,
        place_of_service character varying,
        video_link text,
        first_name character varying,
        last_name character varying,
        date_of_birth date,
        sex character varying,
        address_line1 character varying,
        address_line2 character varying,
        city character varying,
        state character varying,
        postal_code character varying,
        phone character varying,
        coverage_id uuid,
        payer_id uuid,
        member_id character varying,
        group_number character varying,
        plan_name character varying,
        subscriber_relationship character varying,
        subscriber_first_name character varying,
        subscriber_last_name character varying,
        subscriber_date_of_birth date,
        subscriber_sex character varying,
        subscriber_address_line1 character varying,
        subscriber_address_line2 character varying,
        subscriber_city character varying,
        subscriber_state character varying,
        subscriber_postal_code character varying,
        default_fee_cents integer,
        npi_number character varying,
        taxonomy_code character varying,
        visit_paid boolean,
        add_on_code character varying,
        codes_source character varying,
        note_em_code character varying,
        note_add_on_code character varying,
        billing_question character varying,
        billing_question_codes jsonb,
        codes_reopened boolean,
        codes_changed_at timestamp with time zone
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT a.id, a.user_id, a.patient_id, a.appointment_type_id, a.start_at,
               a.service_code, a.unit_count, a.modifiers, a.diagnosis_codes,
               a.place_of_service, a.video_link,
               p.first_name, p.last_name, p.date_of_birth, p.sex, p.address_line1,
               p.address_line2, p.city, p.state, p.postal_code, p.phone,
               c.id, c.payer_id, c.member_id, c.group_number, c.plan_name,
               c.subscriber_relationship, c.subscriber_first_name,
               c.subscriber_last_name, c.subscriber_date_of_birth, c.subscriber_sex,
               c.subscriber_address_line1, c.subscriber_address_line2,
               c.subscriber_city, c.subscriber_state, c.subscriber_postal_code,
               t.default_fee_cents, cp.npi_number, cp.taxonomy_code,
               EXISTS (
                   SELECT 1 FROM __SCHEMA__.patient_charges ch
                   WHERE ch.appointment_id = a.id AND ch.kind = 'session'
                     AND (ch.status IN ('succeeded', 'part_refunded', 'disputed')
                          OR EXISTS (
                              SELECT 1 FROM __SCHEMA__.patient_charges pay
                              WHERE pay.id = ch.settled_by_charge_id
                                AND pay.status IN ('succeeded', 'part_refunded', 'disputed')
                          ))
               ),
               a.add_on_code, a.codes_source, a.note_em_code, a.note_add_on_code,
               a.billing_question, a.billing_question_codes, a.codes_reopened,
               a.codes_changed_at
        FROM __SCHEMA__.appointments a
        JOIN __SCHEMA__.patients p
          ON p.id = a.patient_id AND p.deleted_at IS NULL
        LEFT JOIN LATERAL (
            SELECT pc.id, pc.payer_id, pc.member_id, pc.group_number, pc.plan_name,
                   pc.subscriber_relationship, pc.subscriber_first_name,
                   pc.subscriber_last_name, pc.subscriber_date_of_birth,
                   pc.subscriber_sex, pc.subscriber_address_line1,
                   pc.subscriber_address_line2, pc.subscriber_city,
                   pc.subscriber_state, pc.subscriber_postal_code
            FROM __SCHEMA__.patient_coverage pc
            WHERE pc.patient_id = a.patient_id AND pc.active
            ORDER BY pc.created_at DESC, pc.id DESC
            LIMIT 1
        ) c ON true
        LEFT JOIN __SCHEMA__.appointment_types t
          ON t.id = a.appointment_type_id AND t.user_id = a.user_id
        LEFT JOIN __SCHEMA__.clinician_profiles cp
          ON cp.user_id = a.user_id
        WHERE a.id = p_appointment_id
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
    $$
"""


# One live client as their bills name them, whoever holds them. Who may call it is
# decided in the app (``app.billing_access.read_billing_client``).
_BILLING_CLIENT_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_billing_client(p_patient_id uuid)
    RETURNS TABLE (
        id uuid,
        first_name character varying,
        last_name character varying,
        rate_cents integer
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT p.id, p.first_name, p.last_name, p.rate_cents
        FROM __SCHEMA__.patients p
        WHERE p.id = p_patient_id
          AND p.deleted_at IS NULL
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
    $$
"""


# Where the clinician who held one visit stands with one payer. A row with a
# NULL status is a clinician with no participation row; no row is no visit.
# The practice is the schema of this function's own appointments table, so
# the filter survives the template capture, which rewrites only qualifiers.
_ENROLLMENT_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_enrollment_status(
        p_appointment_id uuid, p_payer_id uuid
    )
    RETURNS TABLE (status character varying)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT pp.status
        FROM __SCHEMA__.appointments a
        LEFT JOIN platform.payer_participations pp
          ON pp.user_id = a.user_id
         AND pp.payer_id = p_payer_id
         AND pp.practice_id = (
             SELECT c.relnamespace::pg_catalog.regnamespace::text
             FROM pg_catalog.pg_class c
             WHERE c.oid = '__SCHEMA__.appointments'::pg_catalog.regclass
         )
        WHERE a.id = p_appointment_id
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
    $$
"""


# Every live visit overlapping the window, whoever holds it. The client is
# named only when the armed caller holds a grant on them now, by the same
# test every row policy makes, so a grant revoked mid-window hides every block.
#: Not a lookup: the trigger that refuses to make a member staff while they
#: hold a client or a future visit. It runs as the directory role so it sees
#: every grant and visit, whoever makes the change. The lock and the codes
#: are :mod:`app.db.staff_guards`'s.
_STAFF_GUARD_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_staff_guard()
    RETURNS trigger
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
    BEGIN
        -- The role reads these tables only for an armed user, so an unarmed
        -- write would find nothing and let the change through.
        IF coalesce(current_setting('app.current_user_id', true), '') = '' THEN
            RAISE EXCEPTION USING
                MESSAGE = 'practice_staff: no user is armed, so the member''s clients '
                    || 'cannot be checked',
                ERRCODE = 'insufficient_privilege';
        END IF;
        PERFORM __LOCK__;
        IF EXISTS (
            SELECT 1 FROM __SCHEMA__.patient_clinicians g
            WHERE g.user_id = NEW.user_id
              AND (g.expires_at IS NULL OR g.expires_at > now())
        ) OR EXISTS (
            SELECT 1 FROM __SCHEMA__.appointments a
            WHERE a.user_id = NEW.user_id
              AND a.start_at > now()
              AND a.status <> 'cancelled'
        ) THEN
            RAISE EXCEPTION USING
                MESSAGE = '__HOLDS_CLIENTS__: a member with a client or a future visit '
                    || 'cannot be made staff',
                ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END;
    $$
""".replace("__LOCK__", lock_sql("TG_TABLE_SCHEMA", "NEW.user_id::text")).replace(
    "__HOLDS_CLIENTS__", HOLDS_CLIENTS
)
_CALENDAR_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_calendar(
        p_start timestamp with time zone, p_end timestamp with time zone
    )
    RETURNS TABLE (
        appointment_id uuid,
        clinician_id uuid,
        start_at timestamp with time zone,
        end_at timestamp with time zone,
        status character varying,
        patient_id uuid,
        first_name character varying,
        last_name character varying
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT a.id, a.user_id, a.start_at, a.end_at, a.status,
               CASE WHEN g.named THEN p.id END,
               CASE WHEN g.named THEN p.first_name END,
               CASE WHEN g.named THEN p.last_name END
        FROM __SCHEMA__.appointments a
        JOIN __SCHEMA__.patients p
          ON p.id = a.patient_id AND p.deleted_at IS NULL
        CROSS JOIN LATERAL (
            SELECT __SCHEMA__.has_patient_access(
                a.patient_id, current_setting('app.current_user_id', true)::character varying
            ) AS named
        ) g
        WHERE a.start_at < p_end
          AND a.end_at > p_start
          AND a.status <> 'cancelled'
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        ORDER BY a.start_at, a.id
    $$
"""

# Tallies per clinician, one row per (clinician, measure, kind, status). Which
# kinds and statuses count is the app's call (``app.practice_overview``), so
# the ledger's and the signing rules' definitions live in one place each.
# Collected money follows its visit, or the first visit on its claim; a
# payment against neither comes back with no clinician.
_SUMMARY_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_clinician_summary(
        p_start timestamp with time zone,
        p_end timestamp with time zone,
        p_stale_before timestamp with time zone
    )
    RETURNS TABLE (
        clinician_id uuid,
        measure text,
        kind character varying,
        status character varying,
        amount bigint
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT g.user_id, 'active_clients', g.role, NULL::character varying,
               count(DISTINCT g.patient_id)
        FROM __SCHEMA__.patient_clinicians g
        JOIN __SCHEMA__.patients p
          ON p.id = g.patient_id AND p.deleted_at IS NULL AND p.status = 'active'
        WHERE (g.starts_at IS NULL OR g.starts_at <= now())
          AND (g.expires_at IS NULL OR g.expires_at > now())
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY g.user_id, g.role
        UNION ALL
        SELECT a.user_id, 'sessions', NULL, a.status, count(*)
        FROM __SCHEMA__.appointments a
        JOIN __SCHEMA__.patients p
          ON p.id = a.patient_id AND p.deleted_at IS NULL
        WHERE a.start_at >= p_start AND a.start_at < p_end
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY a.user_id, a.status
        UNION ALL
        SELECT s.user_id, 'unfinalized_notes', n.note_type, s.status, count(*)
        FROM __SCHEMA__.notes n
        JOIN __SCHEMA__.therapy_sessions s
          ON s.id = n.session_id AND s.deleted_at IS NULL
        WHERE n.finalized_at IS NULL
          AND n.deleted_at IS NULL
          AND s.session_date < p_stale_before
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY s.user_id, n.note_type, s.status
        UNION ALL
        SELECT v.user_id, 'claims', NULL, c.state, count(DISTINCT c.id)
        FROM __SCHEMA__.claims c
        JOIN __SCHEMA__.claim_lines l ON l.claim_id = c.id
        JOIN __SCHEMA__.appointments v ON v.id = l.appointment_id
        WHERE coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY v.user_id, c.state
        UNION ALL
        SELECT v.user_id, 'insurance_paid_cents', NULL, NULL, sum(l.paid_cents)
        FROM __SCHEMA__.claims c
        JOIN __SCHEMA__.claim_lines l ON l.claim_id = c.id
        JOIN __SCHEMA__.appointments v ON v.id = l.appointment_id
        WHERE c.adjudicated_at >= p_start AND c.adjudicated_at < p_end
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY v.user_id
        UNION ALL
        SELECT v.user_id, 'charges', ch.kind, ch.status, sum(ch.amount_cents - ch.refunded_cents)
        FROM __SCHEMA__.patient_charges ch
        LEFT JOIN LATERAL (
            SELECT l.appointment_id
            FROM __SCHEMA__.claim_lines l
            WHERE l.claim_id = ch.claim_id AND l.appointment_id IS NOT NULL
            ORDER BY l.line_number
            LIMIT 1
        ) cl ON true
        LEFT JOIN __SCHEMA__.appointments v
          ON v.id = coalesce(ch.appointment_id, cl.appointment_id)
        WHERE ch.created_at >= p_start AND ch.created_at < p_end
          AND coalesce(current_setting('app.current_user_id', true), '') <> ''
        GROUP BY v.user_id, ch.kind, ch.status
    $$
"""


# Writes the billing codes of the client's visit holding one session, for its own
# clinician or one holding a live grant on the client. ``p_write`` picks the columns:
# ``coded`` every one, ``cleared`` the reopening and question (only while a reopening
# is not the note's), ``reopened`` the flag alone. The visit's id, or NULL.
_CODE_VISIT_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_code_visit(
        p_session_id uuid,
        p_patient_id uuid,
        p_write text,
        p_service_code character varying,
        p_add_on_code character varying,
        p_codes_source character varying,
        p_note_em_code character varying,
        p_note_add_on_code character varying,
        p_billing_question character varying,
        p_billing_question_codes jsonb,
        p_codes_reopened boolean,
        p_changed_at timestamp with time zone
    )
    RETURNS uuid
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
    DECLARE
        caller text := coalesce(current_setting('app.current_user_id', true), '');
        coded boolean := p_write = 'coded';
        written uuid;
    BEGIN
        IF caller = '' OR p_write IS NULL OR p_write NOT IN ('coded', 'cleared', 'reopened') THEN
            RAISE EXCEPTION USING
                MESSAGE = 'practice_code_visit: no clinician armed, or no such write',
                ERRCODE = 'insufficient_privilege';
        END IF;
        WITH w AS (
            UPDATE __SCHEMA__.appointments a SET
                service_code = CASE WHEN coded THEN p_service_code ELSE a.service_code END,
                add_on_code = CASE WHEN coded THEN p_add_on_code ELSE a.add_on_code END,
                codes_source = CASE WHEN coded THEN p_codes_source ELSE a.codes_source END,
                note_em_code = CASE WHEN coded THEN p_note_em_code ELSE a.note_em_code END,
                note_add_on_code = CASE
                    WHEN coded THEN p_note_add_on_code ELSE a.note_add_on_code END,
                billing_question = CASE
                    WHEN p_write = 'reopened' THEN a.billing_question ELSE p_billing_question END,
                billing_question_codes = CASE
                    WHEN p_write = 'reopened' THEN a.billing_question_codes
                    ELSE p_billing_question_codes END,
                codes_reopened = p_codes_reopened,
                codes_changed_at = CASE
                    WHEN coded AND (a.service_code IS DISTINCT FROM p_service_code
                                    OR a.add_on_code IS DISTINCT FROM p_add_on_code)
                    THEN p_changed_at ELSE a.codes_changed_at END
            WHERE a.session_id = p_session_id
              AND a.patient_id = p_patient_id
              AND (a.user_id::text = caller
                   OR __SCHEMA__.has_patient_access(a.patient_id, caller::character varying))
              AND (p_write <> 'cleared' OR (a.codes_reopened AND a.codes_source <> 'note'))
            RETURNING a.id
        )
        SELECT w.id INTO written FROM w LIMIT 1;
        RETURN written;
    END;
    $$
"""


class _Definer(NamedTuple):
    """One function a definer role owns, and what it reads and writes."""

    name: str
    #: The argument types, as ``to_regprocedure`` wants them.
    signature: str
    sql: str
    reads: tuple[tuple[str, tuple[str, ...]], ...]
    #: The columns it may update, under the visit coder's policy.
    writes: tuple[tuple[str, tuple[str, ...]], ...] = ()
    owner: str = DIRECTORY_ROLE
    #: Roles besides the migrating one that may call it; ``None`` leaves PUBLIC's EXECUTE.
    execute: tuple[str, ...] | None = None

    def regprocedure(self, schema: str) -> str:
        return f"{schema}.{self.name}{self.signature}"


_DIRECTORY = _Definer(
    DIRECTORY_FUNCTION,
    "()",
    _DIRECTORY_SQL,
    (("patients", PATIENT_COLUMNS), ("patient_clinicians", GRANT_COLUMNS)),
)
_OUTSIDE_APPOINTMENT = _Definer(
    OUTSIDE_APPOINTMENT_FUNCTION,
    "(text, text, text)",
    _OUTSIDE_APPOINTMENT_SQL,
    (("appointments", APPOINTMENT_COLUMNS),),
)
_CLAIM_SOURCE = _Definer(
    CLAIM_SOURCE_FUNCTION,
    "(uuid)",
    _CLAIM_SOURCE_SQL,
    (
        ("appointments", CLAIM_APPOINTMENT_COLUMNS),
        ("patients", CLAIM_PATIENT_COLUMNS),
        ("patient_coverage", CLAIM_COVERAGE_COLUMNS),
        ("appointment_types", CLAIM_APPOINTMENT_TYPE_COLUMNS),
        ("clinician_profiles", CLAIM_CLINICIAN_COLUMNS),
        ("patient_charges", CLAIM_CHARGE_COLUMNS),
    ),
)
_ENROLLMENT = _Definer(
    ENROLLMENT_FUNCTION,
    "(uuid, uuid)",
    _ENROLLMENT_SQL,
    (("appointments", ("id", "user_id")),),
)
_BILLING_CLIENT = _Definer(
    BILLING_CLIENT_FUNCTION,
    "(uuid)",
    _BILLING_CLIENT_SQL,
    (("patients", BILLING_CLIENT_PATIENT_COLUMNS),),
    execute=(),
)
_CALENDAR = _Definer(
    CALENDAR_FUNCTION,
    "(timestamp with time zone, timestamp with time zone)",
    _CALENDAR_SQL,
    (
        ("appointments", CALENDAR_APPOINTMENT_COLUMNS),
        ("patients", CALENDAR_PATIENT_COLUMNS),
        ("patient_clinicians", GRANT_COLUMNS),
    ),
)
_SUMMARY = _Definer(
    SUMMARY_FUNCTION,
    "(timestamp with time zone, timestamp with time zone, timestamp with time zone)",
    _SUMMARY_SQL,
    (
        ("patient_clinicians", SUMMARY_GRANT_COLUMNS),
        ("patients", SUMMARY_PATIENT_COLUMNS),
        ("appointments", SUMMARY_APPOINTMENT_COLUMNS),
        ("notes", SUMMARY_NOTE_COLUMNS),
        ("therapy_sessions", SUMMARY_SESSION_COLUMNS),
        ("claims", SUMMARY_CLAIM_COLUMNS),
        ("claim_lines", SUMMARY_CLAIM_LINE_COLUMNS),
        ("patient_charges", SUMMARY_CHARGE_COLUMNS),
    ),
)
STAFF_GUARD_FUNCTION = "practice_staff_guard"
_STAFF_GUARD = _Definer(
    STAFF_GUARD_FUNCTION,
    "()",
    _STAFF_GUARD_SQL,
    (
        ("patient_clinicians", ("user_id", "expires_at")),
        ("appointments", ("user_id", "start_at", "status")),
    ),
)
_CODE_VISIT = _Definer(
    CODE_VISIT_FUNCTION,
    "(uuid, uuid, text, character varying, character varying, character varying, "
    "character varying, character varying, character varying, jsonb, boolean, "
    "timestamp with time zone)",
    _CODE_VISIT_SQL,
    # No read policy of its own: it sees the rows the caller sees. The visit's
    # own policies read a grant's role and a client's deletion.
    (
        ("appointments", ("id", "user_id", "patient_id", "session_id", *CODED_COLUMNS)),
        ("patient_clinicians", SUMMARY_GRANT_COLUMNS),
        ("patients", ("id", "deleted_at")),
    ),
    (("appointments", CODED_COLUMNS),),
    VISIT_CODER_ROLE,
    (),
)
# What it reads is granted as POLICY_READS, and platform.practices on the platform chain.
_CALLER_BILLS = _Definer(
    CALLER_BILLS_FUNCTION, "()", CALLER_BILLS_SQL, (), execute=(VISIT_CODER_ROLE,)
)
_VISIT_CODES = _Definer(
    VISIT_CODES_FUNCTION,
    "(uuid)",
    VISIT_CODES_SQL,
    (
        ("appointments", ("id", "user_id", "patient_id", *CODED_COLUMNS)),
        ("patients", ("id", "deleted_at")),
    ),
    execute=(),
)
_BILL_VISIT_CODES = _Definer(
    BILL_VISIT_CODES_FUNCTION,
    "(uuid, character varying, character varying, timestamp with time zone)",
    BILL_VISIT_CODES_SQL,
    (("appointments", ("id", "user_id", "patient_id", *CODED_COLUMNS)),),
    (("appointments", CHOSEN_COLUMNS),),
    VISIT_CODER_ROLE,
    (),
)
_DEFINERS = (
    _DIRECTORY,
    _OUTSIDE_APPOINTMENT,
    _CLAIM_SOURCE,
    _ENROLLMENT,
    _CALENDAR,
    _SUMMARY,
    _STAFF_GUARD,
    _BILLING_CLIENT,
    _CALLER_BILLS,
    _VISIT_CODES,
)
#: The functions the visit coder owns, which write.
_CODERS = (_CODE_VISIT, _BILL_VISIT_CODES)

#: Every table a directory function reads; a policy on one must name only what the role may read.
DIRECTORY_READ_TABLES: frozenset[str] = frozenset(t for d in _DEFINERS for t, _ in d.reads)
