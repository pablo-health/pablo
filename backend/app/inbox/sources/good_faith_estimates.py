# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Good Faith Estimate drafts waiting for the clinician to review and issue.

Due at the end of the draft's due-by day in the clinician's timezone. A re-issue links to the
chart's Estimate section. Issuing or voiding the draft takes it out of the Inbox.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import TYPE_CHECKING

from sqlalchemy import select

from ...db import get_db_session
from ...db.good_faith_estimate_models import GoodFaithEstimateRow
from ...db.models import PatientRow
from ...models.inbox import KIND_GOOD_FAITH_ESTIMATE, InboxItem
from ...repositories.postgres.user import PostgresUserRepository
from ._ids import uuids

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import tzinfo

    from ..registry import InboxContext


def _item(row: GoodFaithEstimateRow, patient: PatientRow, tz: tzinfo) -> InboxItem:
    first = patient.preferred_name or patient.first_name
    reissue = row.trigger == "reissue"
    return InboxItem(
        kind=KIND_GOOD_FAITH_ESTIMATE,
        source_id=row.id,
        patient_id=row.patient_id,
        patient_name=f"{first} {patient.last_name}".strip(),
        title="Good Faith Estimate to re-issue"
        if reissue
        else "Good Faith Estimate to review and issue",
        occurred_at=row.created_at,
        due_at=datetime.combine(row.due_by, time(23, 59, 59), tzinfo=tz) if row.due_by else None,
        href=f"/dashboard/patients/{row.patient_id}" + ("?tab=estimate" if reissue else ""),
        context={
            **({"due_by": row.due_by.isoformat()} if row.due_by else {}),
            **({"reason": row.reissue_reason} if reissue and row.reissue_reason else {}),
        },
    )


class GoodFaithEstimateSource:
    kind = KIND_GOOD_FAITH_ESTIMATE

    def list_open(self, ctx: InboxContext) -> list[InboxItem]:
        return self._items(ctx, None)

    def get_items(self, ctx: InboxContext, source_ids: Iterable[str]) -> list[InboxItem]:
        return self._items(ctx, uuids(source_ids))

    def _items(self, ctx: InboxContext, ids: list[str] | None) -> list[InboxItem]:
        from ...routes.claims import _practice_timezone  # noqa: PLC0415 — routes import the inbox

        session = get_db_session()
        query = (
            select(GoodFaithEstimateRow, PatientRow)
            .join(PatientRow, PatientRow.id == GoodFaithEstimateRow.patient_id)
            .where(GoodFaithEstimateRow.status == "draft")
        )
        if ids is not None:
            query = query.where(GoodFaithEstimateRow.id.in_(ids))
        tz = _practice_timezone(PostgresUserRepository(session), ctx.user_id)
        return [_item(row, patient, tz) for row, patient in session.execute(query).all()]
