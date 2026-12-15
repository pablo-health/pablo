# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Where each panel application stands, and the rows a clinician writes herself.

She may create, change and delete only rows with ``filed_by = 'clinician'``
that are hers. A row an operator filed is read-only to her: she is not the
source of what it records, and the operator surface writes it from outside
this repo.

The table is platform-scoped with row-level security on
``app.current_user_id``, so the ``user_id`` filters below restate what the
policy already enforces. ``payers`` is per-tenant and resolves through the
request's ``search_path``, which is why no read here names a practice.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import delete, select

from ..db.models import PayerRow
from ..db.platform_models import PlatformPanelApplicationRow

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from typing import Any

    from sqlalchemy.orm import Session

#: The statuses that mean the application is over, one way or another. Kept
#: apart from the live ones because the screen leads with what is still moving
#: and a finished application is history, not work.
SETTLED_STATUSES: frozenset[str] = frozenset({"effective", "denied"})


#: What she may set on a row she filed. ``filed_by``, ``action_owner`` and
#: ``awaiting`` are left out: the first two are fixed for her rows, and
#: ``awaiting`` is text an operator writes for her.
CLINICIAN_FIELDS: frozenset[str] = frozenset(
    {"status", "reference", "submitted_at", "effective_at", "due_at", "notes"}
)


class OperatorFiledError(Exception):
    """She tried to change or delete a row an operator filed."""


class UnknownPayerError(Exception):
    """The payer is not one of her practice's payers."""


@dataclass(frozen=True)
class PanelApplication:
    """One application, with the payer's name resolved.

    ``payer_name`` is ``None`` when the payer has since been removed from the
    practice, so the row still shows and can still be deleted.
    """

    row: PlatformPanelApplicationRow
    payer_name: str | None

    @property
    def mine_to_act_on(self) -> bool:
        """Whether the next move on it is HERS rather than ours or the payer's."""
        return self.row.action_owner == "therapist"

    def needs_her(self, now: datetime) -> bool:
        """Whether this one is waiting on HER rather than on us or the payer.

        An operator's row waits on her when it is marked hers. Her own row
        waits on her once the follow-up date she set has arrived.
        """
        if self.settled:
            return False
        if self.row.filed_by == "clinician":
            return self.row.due_at is not None and self.row.due_at <= now
        return self.mine_to_act_on

    @property
    def settled(self) -> bool:
        return self.row.status in SETTLED_STATUSES

    def days_since_submitted(self, now: datetime) -> int | None:
        """How long it has been sitting with the payer, or ``None`` if unfiled."""
        submitted = self.row.submitted_at
        if submitted is None:
            return None
        return (now - submitted).days


def list_for(session: Session, user_id: str) -> list[PanelApplication]:
    """Every application this clinician has, hers to act on first.

    The ordering is the screen's argument rather than a detail. What she owes
    comes first, soonest deadline at the top, because a board that sorts by
    payer name makes her read all of it to find the one thing she has to do.
    Everything Pablo is carrying follows, and applications that have finished
    — contracted or refused — sink to the bottom.

    ``due_at`` is NULL for most rows, and NULLs sort last within their group:
    an application waiting on the payer's own clock has no deadline we set,
    and putting those above a dated one would bury the dated one.
    """
    rows = session.execute(
        select(PlatformPanelApplicationRow, PayerRow.name)
        .outerjoin(PayerRow, PayerRow.id == PlatformPanelApplicationRow.payer_id)
        .where(PlatformPanelApplicationRow.user_id == user_id)
        .order_by(
            PlatformPanelApplicationRow.status.in_(SETTLED_STATUSES),
            (PlatformPanelApplicationRow.action_owner != "therapist"),
            PlatformPanelApplicationRow.due_at.is_(None),
            PlatformPanelApplicationRow.due_at,
            PlatformPanelApplicationRow.created_at,
        )
    ).all()
    return [PanelApplication(row=row, payer_name=payer_name) for row, payer_name in rows]


def get_own(session: Session, user_id: str, application_id: str) -> PanelApplication | None:
    """One of her applications, or ``None`` if she cannot see it."""
    found = session.execute(
        select(PlatformPanelApplicationRow, PayerRow.name)
        .outerjoin(PayerRow, PayerRow.id == PlatformPanelApplicationRow.payer_id)
        .where(
            PlatformPanelApplicationRow.id == application_id,
            PlatformPanelApplicationRow.user_id == user_id,
        )
    ).first()
    if found is None:
        return None
    row, payer_name = found
    return PanelApplication(row=row, payer_name=payer_name)


def create(
    session: Session,
    *,
    user_id: str,
    practice_id: str,
    fields: Mapping[str, Any],
    now: datetime,
) -> PanelApplication:
    """File an application she made herself; ``fields["payer_id"]`` names the payer."""
    payer_id = str(fields["payer_id"])
    payer = session.get(PayerRow, payer_id)
    if payer is None:
        raise UnknownPayerError(payer_id)
    row = PlatformPanelApplicationRow(
        id=str(uuid.uuid4()),
        user_id=user_id,
        practice_id=practice_id,
        payer_id=payer_id,
        filed_by="clinician",
        action_owner="therapist",
        created_at=now,
        updated_at=now,
        **_clinician_fields(fields),
    )
    session.add(row)
    session.flush()
    return PanelApplication(row=row, payer_name=payer.name)


def update(
    session: Session, application: PanelApplication, fields: Mapping[str, Any], now: datetime
) -> PanelApplication:
    """Change a row she filed. Fields not named are left alone."""
    row = _writable(application)
    for key, value in _clinician_fields(fields).items():
        setattr(row, key, value)
    row.updated_at = now
    session.flush()
    return application


def remove(session: Session, application: PanelApplication) -> None:
    """Delete a row she filed."""
    row = _writable(application)
    session.execute(
        delete(PlatformPanelApplicationRow).where(
            PlatformPanelApplicationRow.id == row.id,
            PlatformPanelApplicationRow.user_id == row.user_id,
        )
    )


def _writable(application: PanelApplication) -> PlatformPanelApplicationRow:
    if application.row.filed_by != "clinician":
        raise OperatorFiledError(application.row.id)
    return application.row


def _clinician_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if key in CLINICIAN_FIELDS}
