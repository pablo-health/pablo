# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""appointments: the visit carries its billing codes

Adds the visit's add-on code, where its codes came from, the codes the note's
review gave, an open billing question, a reopened flag and when the codes last
changed. ``practice_claim_source`` returns them; it is dropped and created
again, since a function's result columns cannot change in place.

Then the backfill: a visit whose note is signed with a complete MDM review and
that has no claim gets the codes signing would write
(``app.claims.visit_code_backfill``). Only visits still coded by their
booking are read, so a second run changes nothing. Downgrade restores the body
below and drops the columns.

Revision ID: f68be61ba242
Revises: 5ee4889a9239
Create Date: 2026-12-24
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Connection

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "f68be61ba242"
down_revision: str | Sequence[str] | None = "5ee4889a9239"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("add_on_code", sa.String(10), nullable=True),
        sa.Column(
            "codes_source", sa.String(10), nullable=False, server_default=sa.text("'booking'")
        ),
        sa.Column("note_em_code", sa.String(10), nullable=True),
        sa.Column("note_add_on_code", sa.String(10), nullable=True),
        sa.Column("billing_question", sa.String(20), nullable=True),
        sa.Column("billing_question_codes", postgresql.JSONB(), nullable=True),
        sa.Column("codes_reopened", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("codes_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


# The body before this revision, kept here so the downgrade does not follow the app.
_PREVIOUS_SQL = """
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
        visit_paid boolean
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
               )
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

logger = logging.getLogger("alembic.runtime.migration")


def _schema(bind: Connection) -> str:
    """The schema this pass is migrating. A tenant revision always runs in one."""
    from app.db import _validate_schema_name  # noqa: PLC0415

    schema = bind.execute(text("SELECT current_schema()")).scalar()
    if not schema:
        msg = "visit_billing_codes: no current schema to migrate"
        raise RuntimeError(msg)
    _validate_schema_name(schema)
    return str(schema)


def upgrade() -> None:
    # Imported here, not at module level: revision walkers import every
    # migration without env.py's sys.path setup (see e2b7c4f19d38).
    from app.claims.visit_code_backfill import (  # noqa: PLC0415
        code_signed_visits,
        past_row_policies,
    )
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        create_claim_source_function,
        drop_claim_source_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    for column in _columns():
        op.add_column("appointments", column, if_not_exists=True)
    drop_claim_source_function(bind, schema)
    create_claim_source_function(bind, schema)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        # The template schema carries no policies and nothing reads it.
        apply_practice_directory_access(bind, schema)
    with past_row_policies(bind, schema):
        coded = code_signed_visits(bind)
    logger.info("visit_billing_codes: coded %d visits from signed notes", coded)


def downgrade() -> None:
    from app.db import DEFAULT_PRACTICE_SCHEMA  # noqa: PLC0415
    from app.db.practice_directory import (  # noqa: PLC0415
        apply_practice_directory_access,
        drop_claim_source_function,
    )

    bind = op.get_bind()
    schema = _schema(bind)
    drop_claim_source_function(bind, schema)
    bind.execute(text(_PREVIOUS_SQL.replace("__SCHEMA__", schema)))
    for column in _columns():
        op.drop_column("appointments", column.name, if_exists=True)
    if schema != DEFAULT_PRACTICE_SCHEMA:
        apply_practice_directory_access(bind, schema)
