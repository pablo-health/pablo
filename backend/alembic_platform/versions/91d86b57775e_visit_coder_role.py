# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The pablo_visit_coder role, which owns the one function that writes a visit's codes

``practice_code_visit`` (``app.claims.visit_coding``) writes the billing codes
of a visit when its own clinician or a colleague holding a live grant on the
client signs or unlocks the note. It is owned by this role, not by
``pablo_practice_directory``, so that role stays read-only and a flaw in one of
its reads cannot write. Each practice's revision grants this role UPDATE on the
nine code columns of ``appointments`` and nothing else.

Made the way ``d4a7e2c91b06`` makes the directory role: once per server,
``NOLOGIN NOBYPASSRLS``, granted to the role running this ``WITH INHERIT FALSE,
SET TRUE``, and refused if it could log in, bypass RLS or be inherited. When
migrations run as a different user than the app connects as, the app's user
needs ``GRANT pablo_visit_coder TO <app user> WITH INHERIT FALSE, SET TRUE``.

Downgrade drops the role when nothing depends on it. The role is per server, so
objects in another database can still need it; then it is left, with a notice.

Revision ID: 91d86b57775e
Revises: c8e4a17f2d93
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["branch_labels", "depends_on", "down_revision", "revision"]

revision: str = "91d86b57775e"
down_revision: str | Sequence[str] | None = "c8e4a17f2d93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: The whole revision; a constant so a test can run it as a user who may not
#: create or be granted the role. The role name is a literal, as in d4a7e2c91b06.
ENSURE_ROLE_SQL = """
        DO $$
        DECLARE
          how_to constant text :=
            ' See docs/SELF_HOSTING_HIPAA_GUIDE.md, Database roles, to create it by hand.';
          me_super boolean;
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pablo_visit_coder') THEN
            BEGIN
              CREATE ROLE pablo_visit_coder NOLOGIN NOBYPASSRLS;
            EXCEPTION
              -- Another migration on the same server made it after the check above.
              WHEN unique_violation OR duplicate_object THEN
                NULL;
              WHEN insufficient_privilege THEN
              RAISE EXCEPTION USING MESSAGE =
                'Could not create the database role pablo_visit_coder: the role '
                'running migrations lacks CREATEROLE.' || how_to;
            END;
          END IF;

          SELECT rolsuper INTO me_super FROM pg_roles WHERE rolname = current_user;

          -- Granted again when it already inherits: a grant from the same
          -- grantor replaces its options.
          IF NOT pg_has_role(current_user, 'pablo_visit_coder', 'SET')
             OR (NOT me_super
                 AND pg_has_role(current_user, 'pablo_visit_coder', 'USAGE')) THEN
            BEGIN
              EXECUTE 'GRANT pablo_visit_coder TO ' || quote_ident(current_user)
                   || ' WITH INHERIT FALSE, SET TRUE';
            EXCEPTION WHEN insufficient_privilege THEN
              RAISE EXCEPTION USING MESSAGE =
                'The role running migrations cannot be granted pablo_visit_coder.' || how_to;
            END;
          END IF;

          IF EXISTS (
            SELECT 1 FROM pg_roles
            WHERE rolname = 'pablo_visit_coder'
              AND (rolcanlogin OR rolbypassrls OR rolsuper)
          ) THEN
            RAISE EXCEPTION USING MESSAGE =
              'pablo_visit_coder must be NOLOGIN, NOBYPASSRLS and not a superuser.' || how_to;
          END IF;

          IF NOT me_super
             AND pg_has_role(current_user, 'pablo_visit_coder', 'USAGE') THEN
            RAISE EXCEPTION USING MESSAGE =
              'The role running migrations inherits pablo_visit_coder, which would '
              'widen its own writes to appointments. Grant it WITH INHERIT FALSE.' || how_to;
          END IF;
        END
        $$
"""


def upgrade() -> None:
    op.execute(ENSURE_ROLE_SQL)


DROP_ROLE_SQL = """
        DO $$
        BEGIN
          DROP ROLE IF EXISTS pablo_visit_coder;
        EXCEPTION WHEN dependent_objects_still_exist THEN
          RAISE NOTICE 'pablo_visit_coder left: other objects still depend on it';
        END
        $$
"""


def downgrade() -> None:
    op.execute(DROP_ROLE_SQL)
