# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""A practice-schema connection with the RLS principal armed, for tests that hand it to threads."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine


def armed(engine: Engine, schema: str, user_id: str) -> Connection:
    """A connection in *schema* acting as *user_id*. Caller closes it.

    Committed before it is handed back: a ``Session`` bound to a connection
    already mid-transaction never commits it, so its locks last until close.
    """
    conn = engine.connect()
    conn.execute(text(f"SET search_path = {schema}, platform, public"))
    conn.execute(text("SELECT set_config('app.current_user_id', :u, false)"), {"u": user_id})
    conn.commit()
    return conn
