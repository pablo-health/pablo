# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The practice under review and who acts in it, as the log review names them.

``report_header`` is written by code after the model call. Nothing in it may
be parsed for severity: names and labels are text a user controls.

A deployment may add labels to the practice's title line (its plan, say) by
calling ``set_practice_label_source`` before the job runs. Labels are business
facts about the practice, never PHI, and never reach the model.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, NamedTuple

from ..logging_config import bind_log_tenant_id

logger = logging.getLogger("hipaa_log_review")

# (session, practice_schema) -> labels for that practice's title line.
PracticeLabelSource = Callable[[Any, str], list[str]]

_label_source: PracticeLabelSource | None = None


def set_practice_label_source(source: PracticeLabelSource | None) -> None:
    global _label_source  # noqa: PLW0603
    _label_source = source


def practice_labels(session: Any, practice_schema: str) -> list[str]:
    """The deployment's labels for ``practice_schema``; a source that raises
    costs the labels, not the review."""
    if _label_source is None:
        return []
    try:
        return [str(label) for label in _label_source(session, practice_schema)]
    except Exception as exc:
        logger.warning(
            "practice_labels_failed schema=%s error=%s", practice_schema, type(exc).__name__
        )
        return []


class Roster(NamedTuple):
    members: set[str]
    admins: set[str]


def practice_roster(session: Any, practice_schema: str) -> Roster | None:
    """The user_ids that legitimately act in ``practice_schema``: its members
    (``platform.email_tenant_mappings`` plus the owner) and the platform
    admins, kept apart because only members say how many clinicians it has.

    ``None`` when the schema has no platform tenant_id: "foreign actor" is
    then undefined and the check is skipped, not guessed. Emails match
    case-insensitively.
    """
    from sqlalchemy import text  # noqa: PLC0415

    tenant_id = session.execute(
        text("SELECT tenant_id FROM platform.practices WHERE schema_name = :s"),
        {"s": practice_schema},
    ).scalar()
    if not tenant_id:
        return None

    members = session.execute(
        text(
            "SELECT u.id FROM platform.users u "
            "JOIN platform.email_tenant_mappings m "
            "  ON lower(u.email) = lower(m.email) "
            "WHERE m.tenant_id = :tid "
            "UNION "
            "SELECT u.id FROM platform.users u "
            "JOIN platform.practices p ON lower(p.owner_email) = lower(u.email) "
            "WHERE p.tenant_id = :tid"
        ),
        {"tid": tenant_id},
    ).fetchall()
    admins = session.execute(
        text("SELECT id FROM platform.users WHERE is_platform_admin = TRUE")
    ).fetchall()
    return Roster(members={str(r[0]) for r in members}, admins={str(r[0]) for r in admins})


def practice_record(session: Any, practice_schema: str) -> dict[str, Any]:
    """The practice under review, as the report names it. A schema with no
    registry row (or a row since deleted) still gets a record that says so.

    Binds the practice id to the log context, so the review's model call is
    attributed to it; ``_review_tenant`` puts the previous one back."""
    from sqlalchemy import text  # noqa: PLC0415

    row = session.execute(
        text(
            "SELECT id, name, owner_email, is_pentest, deleted_at"
            " FROM platform.practices WHERE schema_name = :s"
        ),
        {"s": practice_schema},
    ).first()
    if row is None:
        return {"name": None, "owner_email": None, "is_test": False, "deleted": False}
    bind_log_tenant_id(row.id)
    return {
        "name": row.name,
        "owner_email": row.owner_email,
        "is_test": bool(row.is_pentest),
        "deleted": row.deleted_at is not None,
    }


def _one_line(value: str) -> str:
    return " ".join(value.split())


def report_header(payload: dict[str, Any]) -> str:
    """Title, practice, window and the people behind any flag, so every
    report carries them whatever the model wrote."""
    practice = payload.get("practice") or {}
    window = payload["summary"].get("review_window") or {}
    name = _one_line(practice.get("name") or "") or "practice with no registry record"
    facts = []
    if practice.get("is_test"):
        facts.append("test practice")
    if practice.get("deleted"):
        facts.append("deleted")
    facts += [line for line in map(_one_line, payload.get("practice_labels") or []) if line]
    lines = [f"# HIPAA Log Review — {name}" + (f" ({', '.join(facts)})" if facts else "")]
    if window:
        lines.append(f"Window: {window['hours']} hours, {window['span']}")
    people = payload.get("people") or {}
    flagged = []
    for uid, a in (payload.get("actors") or {}).items():
        if not a.get("flagged_span"):
            continue
        person = people.get(uid) or {}
        who = _one_line(person.get("name") or "") or "unknown name"
        email = f" <{_one_line(person['email'])}>" if person.get("email") else ""
        owner = ", practice owner" if a.get("is_practice_owner") else ""
        flagged.append(
            f"- {who}{email}, {a['role']}{owner} (user {uid}): flagged {a['flagged_span']};"
            f" all activity {a['activity_span']}"
        )
    lines += ["", "## Who and when", *(flagged or ["No flagged activity."]), "", ""]
    return "\n".join(lines)
