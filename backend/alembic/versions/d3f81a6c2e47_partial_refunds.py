# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""a charge records how much of it was refunded, and a part refund keeps the rest collected

Adds ``patient_charges.refunded_cents`` (Stripe's cumulative ``amount_refunded``)
and the ``part_refunded`` status. A row a full refund predates keeps 0:
``refunded`` alone already says none of it was collected. The claim source
counts a part-refunded visit as paid, and the clinician summary collects the
amount less what was refunded.

Idempotent, so it replays over a schema built from the template.

Revision ID: d3f81a6c2e47
Revises: f68be61ba242
Create Date: 2026-12-10
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

revision: str = "d3f81a6c2e47"
down_revision: str | Sequence[str] | None = "f68be61ba242"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUS = "ck_patient_charges_status"
_REFUNDED = "ck_patient_charges_refunded"
_STATUSES = ("pending", "succeeded", "failed", "refunded", "disputed", "dispute_lost")

# The bodies before this revision, kept here so the downgrade does not follow the app.
_PREVIOUS_CLAIM_SOURCE_SQL = """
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
                     AND ch.status IN ('succeeded', 'disputed')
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

_PREVIOUS_SUMMARY_SQL = """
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
        SELECT v.user_id, 'charges', ch.kind, ch.status, sum(ch.amount_cents)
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


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "partial_refunds: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def _status_check(statuses: tuple[str, ...]) -> None:
    op.execute(f"ALTER TABLE patient_charges DROP CONSTRAINT IF EXISTS {_STATUS}")
    listed = ", ".join(f"'{status}'" for status in statuses)
    op.create_check_constraint(_STATUS, "patient_charges", f"status IN ({listed})")


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_claim_source_function,
        create_practice_overview_functions,
        drop_claim_source_function,
        drop_practice_overview_functions,
    )

    op.add_column(
        "patient_charges",
        sa.Column("refunded_cents", sa.Integer(), nullable=False, server_default="0"),
        if_not_exists=True,
    )
    op.execute(f"ALTER TABLE patient_charges DROP CONSTRAINT IF EXISTS {_REFUNDED}")
    op.create_check_constraint(_REFUNDED, "patient_charges", "refunded_cents <= amount_cents")
    _status_check((*_STATUSES, "part_refunded"))

    bind = op.get_bind()
    schema = _schema(bind)
    drop_claim_source_function(bind, schema)
    create_claim_source_function(bind, schema)
    drop_practice_overview_functions(bind, schema)
    create_practice_overview_functions(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no policies and nothing reads it.
        apply_practice_directory_access(bind, schema)


def downgrade() -> None:
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_practice_overview_functions,
        drop_claim_source_function,
        drop_practice_overview_functions,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_claim_source_function(bind, schema)
    drop_practice_overview_functions(bind, schema)
    # Recreated as the migrator, so the previous bodies can replace them before the access pass.
    create_practice_overview_functions(bind, schema)
    for previous in (_PREVIOUS_CLAIM_SOURCE_SQL, _PREVIOUS_SUMMARY_SQL):
        bind.execute(text(previous.replace("__SCHEMA__", schema)))
    # Fails while a partially refunded row exists, rather than losing what was refunded.
    _status_check(_STATUSES)
    op.drop_constraint(_REFUNDED, "patient_charges", type_="check")
    op.drop_column("patient_charges", "refunded_cents")
    if schema != DEFAULT_PRACTICE_SCHEMA:
        apply_practice_directory_access(bind, schema)
