# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""SQL for the functions that let someone who bills set a colleague's visit codes.

``__SCHEMA__`` is substituted per schema, as in ``practice_directory_definitions``.
"""

from .rls_inference.table import practice_biller_sql

_ARMED = "coalesce(current_setting('app.current_user_id', true), '') <> ''"

# Whether the armed caller bills for this practice: ``billing_access.can_bill`` in SQL.
CALLER_BILLS_SQL = f"""
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_caller_bills()
    RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT {_ARMED} AND ({practice_biller_sql("__SCHEMA__", "appointments")})
    $$
"""

# One visit's codes and whose it is, for someone who bills. Who may call it is decided
# in the app (``app.claims.visit_coding.read_billed_visit``).
VISIT_CODES_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_visit_codes(p_appointment_id uuid)
    RETURNS TABLE (
        id uuid,
        user_id uuid,
        patient_id uuid,
        service_code character varying,
        add_on_code character varying,
        codes_source character varying,
        note_em_code character varying,
        note_add_on_code character varying,
        billing_question character varying,
        billing_question_codes jsonb,
        codes_reopened boolean
    )
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
        SELECT a.id, a.user_id, a.patient_id, a.service_code, a.add_on_code,
               a.codes_source, a.note_em_code, a.note_add_on_code, a.billing_question,
               a.billing_question_codes, a.codes_reopened
        FROM __SCHEMA__.appointments a
        JOIN __SCHEMA__.patients p
          ON p.id = a.patient_id AND p.deleted_at IS NULL
        WHERE a.id = p_appointment_id
          AND __ARMED__
    $$
""".replace("__ARMED__", _ARMED)

# Sets a visit's codes by hand for someone who bills, closing any open question. The
# source is always 'hand': only the visit's own clinician answers with the note's codes.
# No row for a missing or reopened visit.
BILL_VISIT_CODES_SQL = """
    CREATE OR REPLACE FUNCTION __SCHEMA__.practice_bill_visit_codes(
        p_appointment_id uuid,
        p_service_code character varying,
        p_add_on_code character varying,
        p_changed_at timestamp with time zone
    )
    RETURNS TABLE (
        id uuid,
        user_id uuid,
        patient_id uuid,
        service_code character varying,
        add_on_code character varying,
        codes_source character varying,
        note_em_code character varying,
        note_add_on_code character varying,
        billing_question character varying,
        billing_question_codes jsonb,
        codes_reopened boolean
    )
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $$
    #variable_conflict use_column
    BEGIN
        IF NOT coalesce(__SCHEMA__.practice_caller_bills(), false) THEN
            RAISE EXCEPTION USING
                MESSAGE = 'practice_bill_visit_codes: no caller armed who bills for the practice',
                ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN QUERY
        WITH w AS (
            UPDATE __SCHEMA__.appointments a SET
                service_code = p_service_code,
                add_on_code = p_add_on_code,
                codes_source = 'hand',
                billing_question = NULL,
                billing_question_codes = NULL,
                codes_changed_at = CASE
                    WHEN a.service_code IS DISTINCT FROM p_service_code
                         OR a.add_on_code IS DISTINCT FROM p_add_on_code
                    THEN p_changed_at ELSE a.codes_changed_at END
            WHERE a.id = p_appointment_id
              AND NOT a.codes_reopened
            RETURNING a.id, a.user_id, a.patient_id, a.service_code, a.add_on_code,
                      a.codes_source, a.note_em_code, a.note_add_on_code,
                      a.billing_question, a.billing_question_codes, a.codes_reopened
        )
        SELECT * FROM w;
    END;
    $$
"""
