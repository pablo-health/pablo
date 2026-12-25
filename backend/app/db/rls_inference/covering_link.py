# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A covering clinician links their session to a covered client's visit.

Appointment writes stay with the row's own clinician, except this one: a
clinician holding a live ``covering`` grant on the visit's client may set
``session_id`` on that visit while it has none. The policy admits the row;
the trigger refuses any other column changing when the writer is not the
row's clinician. Both act only while ``app.covering_link`` is armed for the
transaction (:data:`ARM`), so every other UPDATE behaves as without them.
``schema`` arguments must already be validated.
"""

from __future__ import annotations

POLICY = "rls_covering_link"
GUARD_FUNCTION = "appointments_covering_link_guard"

_CALLER = "current_setting('app.current_user_id', true)"
_ARMED = "coalesce(current_setting('app.covering_link', true), '') = 'on'"

#: Arms (``'on'``) or disarms (``''``) the covering link for this transaction.
ARM = "SELECT set_config('app.covering_link', :on, true)"


def _covers(schema: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM {schema}.patient_clinicians pc "  # noqa: S608 — validated schema
        f"WHERE pc.patient_id = appointments.patient_id "
        f"AND pc.user_id::text = {_CALLER} AND pc.role = 'covering' "
        f"AND (pc.starts_at IS NULL OR pc.starts_at <= now()) "
        f"AND (pc.expires_at IS NULL OR pc.expires_at > now()))"
    )


def covering_link_policy_statements(schema: str) -> list[str]:
    qualified = f"{schema}.appointments"
    covers = _covers(schema)
    return [
        f"DROP POLICY IF EXISTS {POLICY} ON {qualified}",
        f"CREATE POLICY {POLICY} ON {qualified} FOR UPDATE "
        f"USING ({_ARMED} AND session_id IS NULL AND {covers}) "
        f"WITH CHECK ({_ARMED} AND session_id IS NOT NULL AND {covers})",
    ]


def guard_statements(schema: str) -> list[str]:
    """The trigger that keeps a colleague's write to linking an unlinked visit."""
    return [
        f"""
        CREATE OR REPLACE FUNCTION {schema}.{GUARD_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF {_ARMED}
               AND coalesce({_CALLER}, '') <> ''
               AND OLD.user_id::text <> {_CALLER}
               AND (OLD.session_id IS NOT NULL OR NEW.session_id IS NULL
                    OR (to_jsonb(NEW) - 'session_id' - 'updated_at')
                       IS DISTINCT FROM (to_jsonb(OLD) - 'session_id' - 'updated_at')) THEN
                RAISE EXCEPTION USING
                    MESSAGE = 'appointments: a colleague only links a session to an unlinked visit',
                    ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN NEW;
        END;
        $$
        """,
        f"DROP TRIGGER IF EXISTS {GUARD_FUNCTION} ON {schema}.appointments",
        f"CREATE TRIGGER {GUARD_FUNCTION} BEFORE UPDATE ON {schema}.appointments "
        f"FOR EACH ROW EXECUTE FUNCTION {schema}.{GUARD_FUNCTION}()",
    ]


def drop_guard_statements(schema: str) -> list[str]:
    return [
        f"DROP TRIGGER IF EXISTS {GUARD_FUNCTION} ON {schema}.appointments",
        f"DROP FUNCTION IF EXISTS {schema}.{GUARD_FUNCTION}()",
    ]
