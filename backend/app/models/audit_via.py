# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""How an audited read reached its records, set by the server, never by the caller.

NULL on writes, and on every row written before the column existed.
"""

VIA_RECORD = "record"
VIA_LIST = "list"
VIA_SEARCH = "search"
VIA_CALENDAR = "calendar"
VIA_BRIEFING = "briefing"
VIAS: tuple[str, ...] = (VIA_RECORD, VIA_LIST, VIA_SEARCH, VIA_CALENDAR, VIA_BRIEFING)
# Ids in one list row: above every page a list serves, so a list is one row.
LIST_READ_IDS_PER_ROW = 500
_RECORD_READS = ("_viewed", "_viewed_restricted")
_READS = (*_RECORD_READS, "_counted", "_listed")


def stored_via(action: str, via: str | None, batch_via: str | None) -> str | None:
    """The row's own via, else its batch's for a read, else record for a one-record read."""
    if via is None and action.endswith(_READS):
        via = batch_via
    if via is None and action.endswith(_RECORD_READS):
        via = VIA_RECORD
    if via is not None and via not in VIAS:
        msg = f"unknown audit via {via!r}"
        raise ValueError(msg)
    return via
