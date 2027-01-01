# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Practice schema provisioning — create and migrate practice schemas.

The migrate step (``backend/bin/migrate.py``) provisions the template and, on an
empty database, the deployment's own practice (:func:`ensure_schemas`). Further
practices get their own schemas on demand (:func:`create_practice_schema`).
Nothing here runs on boot.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..utcnow import utc_now
from . import (
    DEFAULT_PRACTICE_ID,
    DEFAULT_PRACTICE_OWN_SCHEMA,
    DEFAULT_PRACTICE_SCHEMA,
    PLATFORM_SCHEMA,
    _validate_schema_name,
)
from .intake_seed import seed_default_intake_packet
from .platform_bootstrap import require_platform_schema
from .platform_models import PracticeRow

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

    from . import RlsReconcileCounts

logger = logging.getLogger(__name__)

type PostProvisionHook = Callable[["Engine", str], None]

# Hooks invoked after a *fresh* tenant schema has been built from
# ``tenant_template.sql`` and stamped at the OSS alembic HEAD. A
# downstream deployment's overlay can register hooks here so every
# fresh-tenant code path (signup provisioning, pentest provisioning,
# …) gets its own per-tenant addendum applied atomically — without
# OSS importing from the overlay.
#
# Convention: hooks fire only on the fresh-template branch of
# :func:`create_practice_schema`. The legacy reconcile branch is used
# by ``migrate_tenants.upgrade_tenant_schema`` for pre-template tenants
# and skips hooks — an overlay's own addendum chain is applied to
# those tenants separately, by whatever deploy-time fan-out the
# overlay runs.
_post_provision_hooks: list[PostProvisionHook] = []


def register_post_provision_hook(hook: PostProvisionHook) -> None:
    """Register a callback to run after a fresh tenant schema is built.

    A downstream deployment's overlay registers this hook in every process
    that can provision — the application at startup, and its migrate step
    before calling :func:`ensure_schemas` — so that ``create_practice_schema``
    callers (``ensure_schemas``, ``PentestTenantService.provision``, future
    provisioning paths) automatically get the overlay's own per-tenant
    addendum applied without each call site re-implementing the wrapping.

    Idempotent: appending the same hook twice would invoke it twice;
    the overlay's startup code is responsible for guarding against
    re-registration on hot-reload.
    """
    _post_provision_hooks.append(hook)


def _run_post_provision_hooks(engine: Engine, schema_name: str) -> None:
    for hook in _post_provision_hooks:
        hook(engine, schema_name)


def reset_post_provision_hooks() -> None:
    """Clear all registered hooks. For tests; do not call from prod."""
    _post_provision_hooks.clear()


# backend/alembic.ini relative to backend/app/db/provisioning.py.
_ALEMBIC_INI_PATH = Path(__file__).resolve().parents[2] / "alembic.ini"


def _now() -> datetime:
    return utc_now()


# Arbitrary 64-bit key for the provisioning advisory lock. Any constant works —
# the value just needs to be stable so every concurrent migrate run picks the
# same lock. Generated once via random.randint to avoid colliding with locks the
# application may take elsewhere.
_PROVISIONING_LOCK_KEY = 7283194065831042197


def _has_any_practice(engine: Engine) -> bool:
    """Whether this deployment has registered a practice already.

    The question provisioning needs answered before it creates a default one,
    and deliberately "any practice", not "the default practice". A deployment
    that provisions tenants explicitly may never register one called
    ``default`` — asking only about that id would conclude the database was
    empty and invent a schema alongside a hundred real ones.

    Returns False on a database that has no ``platform.practices`` yet, which
    is a fresh install: the platform chain creates the table before this runs,
    so this is belt and braces rather than an expected path.
    """
    from sqlalchemy.orm import Session

    try:
        with Session(engine) as session:
            session.execute(text(f"SET search_path = {PLATFORM_SCHEMA}, public"))
            return session.query(PracticeRow.id).first() is not None
    except SQLAlchemyError:
        logger.warning(
            "Could not read the practice registry; treating this as a fresh install",
            exc_info=True,
        )
        return False


def _provision_core_schemas(engine: Engine) -> None:
    """The provisioning template, and the deployment's own practice if it has none.

    The template holds nothing — it is the shape every practice schema is
    cloned from — so every deployment builds it.

    The deployment's own practice is conditional, and the condition is the
    point. It used to be that the template WAS the live practice: boot
    registered ``platform.practices`` against ``practice`` itself, and
    the policy planner returned early on exactly that name, so the live
    database ran with no row policies at all. One practice is the ordinary
    case, not a special one, so it gets a real ``practice_*`` schema with the
    same policies as any other — which is also what lets a patient principal
    authenticate, since its fence requires that prefix
    (``app.auth.patient_context._is_tenant_schema``).

    Doing that UNCONDITIONALLY creates an orphan on any deployment that
    provisions its own tenants. The extra schema is in the database and in
    nobody's registry, so every per-tenant migration — they all iterate
    ``platform.practices`` — skips it forever. It drifts quietly until
    something notices, and what notices is this same provisioning path: the
    next ``create_practice_schema`` re-runs the RLS guard over the accumulated
    staleness and refuses.

    That is not hypothetical. A retired table (``booking_policy``) was dropped
    from every REGISTERED tenant, survived in one unregistered schema, and took
    a deployment down at boot on 2026-09-09. The guard was right; the schema
    should never have existed.

    Asking the registry rather than reading a flag keeps it one rule for
    everyone: the first migrate run on an empty database gives it its practice
    with no operator step, and a database that already has practices is left
    alone.
    """
    create_practice_schema(engine, DEFAULT_PRACTICE_SCHEMA)

    if _has_any_practice(engine):
        logger.debug(
            "Practices already registered; not provisioning '%s'",
            DEFAULT_PRACTICE_OWN_SCHEMA,
        )
        return
    create_practice_schema(engine, DEFAULT_PRACTICE_OWN_SCHEMA)


def ensure_schemas(engine: Engine) -> None:
    """Provision this deployment's practice schemas. Does NOT build the platform schema.

    Called by the migrate step (``backend/bin/migrate.py``) after the platform
    chain, never on boot. Idempotent — safe to call on every migrate run.

    It ran at import of ``app.main`` until 2026-10: every container start
    opened a database connection and took this lock, to do work that only
    matters once per database. On a new instance whose first database
    connection was slower than ``database_connect_timeout_seconds``, the import
    failed and the container restarted. The migrate step runs before the app
    starts, with the database in front of it and its output in the log, which
    is where provisioning belongs.

    Who owns what:

    * **The platform schema** — the platform chain
      (``backend/alembic_platform/``), run by the migrate job. This only checks
      that it is there, via :func:`require_platform_schema`, and refuses if it
      is not.

      It used to be built here, by ``PlatformBase.metadata.create_all``, and
      that is the arrangement this function was shaped around. ``create_all``
      emits tables, columns and indexes and nothing else: a policy, a trigger, a
      CHECK, a grant and a foreign key are all invisible to it. So every
      platform object that needed one had to be re-installed underneath it by
      hand, on the boot path, as a growing list of guards — and a table whose
      column type changed was never altered at all, because ``create_all`` skips
      a table that already exists. Building the schema from a captured template
      and evolving it with migrations is what retired both problems.
    * **Tenant schemas** — built here from ``tenant_template.sql`` by
      :func:`create_practice_schema`, and evolved by the tenant chain
      (``backend/alembic/``) fanned out per-tenant at deploy time by
      ``app.db.migrate_tenants.fan_out``.

    Concurrency: two migrate runs can overlap (two deploys started close
    together, a local stack beside a CI job), and provisioning a schema is not
    atomic — both can observe "schema missing" and both try to build it, with
    the loser failing. The mutation phase is serialized behind a session-scoped
    Postgres advisory lock so only one runs it at a time. The lock
    auto-releases when the connection closes.
    """
    with engine.connect() as conn:
        # pg_advisory_lock blocks until acquired. Cheap (in-memory in PG),
        # held only for the duration of provisioning (sub-second).
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _PROVISIONING_LOCK_KEY})
        try:
            # The platform schema is built earlier in the migrate step, via
            # ``backend/alembic_platform/``. This checks and refuses.
            #
            # It used to be built here, by ``PlatformBase.metadata.create_all``,
            # and that is what this whole block used to be for. ``create_all``
            # emits tables, columns and indexes and nothing else, so every
            # platform object needing a policy, a trigger or a CHECK had to be
            # re-installed underneath it by hand — a pentest guard, a row policy
            # on ``panel_applications``, and a growing list. Those helpers are
            # gone along with it; their DDL is in the chain, where a fresh
            # install gets it from the captured template.
            require_platform_schema(engine)

            _provision_core_schemas(engine)

            # Per-tenant schema evolution belongs in the alembic chain
            # (``backend/alembic/versions/``), fanned out at deploy time
            # via the deployment's own migration entrypoint /
            # ``app.db.migrate_tenants``. The boot path historically
            # iterated ``practice_*`` schemas and ran a runtime
            # column-patch helper; that left freshly-
            # provisioned tenants broken until the next backend revision
            # restarted, and silently swallowed failures via savepoints.
            # Removed in b7de65c29385 — see that revision's docstring.

            # Ensure default practice exists in registry
            from sqlalchemy.orm import Session

            with Session(engine) as session:
                session.execute(text(f"SET search_path = {PLATFORM_SCHEMA}, public"))
                existing = session.get(PracticeRow, DEFAULT_PRACTICE_ID)
                # Only register the default practice when this run actually
                # provisioned its schema. Writing the row on a deployment that
                # has other practices would point the registry at a schema
                # nothing created — the mirror image of the orphan above, and
                # worse, because a registered-but-absent practice fails at the
                # first request rather than here.
                if existing is None:
                    if not _has_any_practice(engine):
                        session.add(
                            PracticeRow(
                                id=DEFAULT_PRACTICE_ID,
                                name="Default Practice",
                                schema_name=DEFAULT_PRACTICE_OWN_SCHEMA,
                                owner_email="",
                                product="pablo",
                                created_at=_now(),
                            )
                        )
                        session.commit()
                        logger.info("Created default practice in registry")
                elif existing.schema_name == DEFAULT_PRACTICE_SCHEMA:
                    # An install from before the template and the live practice
                    # were separated. Its charts are in the template schema, so
                    # re-pointing the row here would silently orphan every one
                    # of them — moving the data is a migration with a pre-flight
                    # (``app.db.single_practice_migration``), which the migrate
                    # step runs just before this.
                    #
                    # This used to warn and carry on. Carrying on means serving
                    # a database whose chart schema has no row policies at all,
                    # and a warning in a log is not a control: nobody is reading
                    # it, and the deployment looks healthy. Refusing is the
                    # honest state — the migrate step fails, so nothing rolls
                    # out, and the operator gets one actionable line instead of
                    # an install that works until someone notices it never had
                    # isolation.
                    raise RuntimeError(
                        f"Practice '{DEFAULT_PRACTICE_ID}' is still registered against the "
                        f"template schema '{DEFAULT_PRACTICE_SCHEMA}', which carries no row "
                        f"policies. Refusing to provision: serving from it would run this "
                        f"deployment without row-level security over live charts.\n\n"
                        f"    python backend/bin/migrate_default_practice.py --check\n"
                        f"    python backend/bin/migrate_default_practice.py\n\n"
                        f"The first reports what would happen and changes nothing; the second "
                        f"moves the data onto '{DEFAULT_PRACTICE_OWN_SCHEMA}' and applies the "
                        f"policies."
                    )
        finally:
            conn.execute(
                text("SELECT pg_advisory_unlock(:k)"),
                {"k": _PROVISIONING_LOCK_KEY},
            )
            conn.commit()


def _stamp_alembic_at_head(engine: Engine, schema_name: str) -> None:
    """Insert ``alembic_version`` at current head for a freshly-provisioned tenant.

    Without this row, the per-tenant fan-out tool (pa-5in.1) has no version to
    upgrade FROM — every future migration would either no-op or error against
    the new schema. We stamp at head because the schema was just built from
    ``tenant_template.sql`` (the canonical DDL at alembic-HEAD) and is
    definitionally at HEAD.

    Idempotent: ``MigrationContext.stamp`` deletes existing rows before
    inserting, so a retry after a partial provisioning is safe.
    """
    script = ScriptDirectory.from_config(Config(str(_ALEMBIC_INI_PATH)))
    head = script.get_current_head()
    if head is None:
        return
    with engine.begin() as conn:
        ctx = MigrationContext.configure(
            connection=conn,
            opts={
                "version_table_schema": schema_name,
                "version_table": "alembic_version",
            },
        )
        ctx.stamp(script, head)


# Path to the canonical tenant SQL — the `pg_dump --schema=practice`
# output from an alembic-head database, with `practice.` placeholders.
# Regenerate via `backend/scripts/regen_tenant_template.py` after any
# alembic revision that touches DDL.
_TENANT_TEMPLATE_SQL_PATH = Path(__file__).resolve().parent / "tenant_template.sql"
_TENANT_SCHEMA_PLACEHOLDER = "__TENANT_SCHEMA__"
#: Separates the template's schema from the row-level security it carries
#: for a practice. Written by ``backend/scripts/regen_tenant_template.py``,
#: which spells the same line; ``test_tenant_template_sections`` holds the
#: two together.
TEMPLATE_ROW_SECURITY_MARKER = "-- @@ row-level security: applied to practice schemas only @@\n"


def create_practice_schema(
    engine: Engine, schema_name: str, *, lock_conn: Connection | None = None
) -> None:
    """Create or reconcile a practice schema.

    ``tenant_template.sql`` is the single source of truth for tenant DDL.
    Behavior is picked by whether the target schema already has tables:

    1. **Empty schema → apply tenant_template.sql + stamp HEAD.** Same
       path for the default ``practice`` template AND for any new
       per-tenant schema (``PentestTenantService.provision`` or
       future per-customer provisioning). The template is the canonical
       DDL at alembic-HEAD, so every schema starts byte-identical.

    2. **Already-populated schema.** If it carries an ``alembic_version``
       row it was provisioned from the template and the alembic chain
       owns it from here — no-op. If it has tables but *no*
       ``alembic_version`` (a pre-template tenant), raise: the old
       ``Base.metadata.create_all`` reconcile was the drift vector behind
       the 2026-05-21 prod incident (``chat_messages`` in prod's
       ``practice`` lost every CHECK constraint), so such a schema must be
       re-provisioned from the template or reconciled by hand, never
       silently rebuilt from the ORM.

    Row-level security comes from the template too. Its last section
    (after :data:`TEMPLATE_ROW_SECURITY_MARKER`) is every table's flags and
    policies, captured when the template was generated, so a new practice is
    isolated by the time its template is applied. That section is applied
    after the seed rows and the post-provision hooks, so neither writes under
    row policies it never had to satisfy.

    The same section carries the practice directory's access: its three read
    policies, and the grants, pinned search paths and function ownership
    ``practice_directory.directory_access_sql`` writes out. It names the
    directory role, so the role is checked first and a missing one fails with
    the fix.

    :func:`reconcile_practice_rls` then runs over every practice schema,
    fresh or not, and makes it match every tenant template's row-level
    security: the engine's and any a deployment names in
    ``TENANT_RLS_EXTRA_TEMPLATES``, whose tables a post-provision hook
    created. It is strict here: a table no template creates means a template
    is missing from the setting, and the practice is refused rather than
    handed out with a table that has no row-level security.

    The default template schema gets neither: it is the shape practices
    are cloned from and holds no rows.

    The build serializes on a per-schema session lock, taken on a connection
    of its own. A caller that already holds an idle connection for the length
    of the build can pass it as ``lock_conn``; the lock is taken there, so the
    build holds one pooled connection fewer. That connection is committed
    after the lock is taken, and invalidated if the release fails.
    """
    _validate_schema_name(schema_name)
    if lock_conn is not None:
        _build_under_schema_lock(engine, schema_name, lock_conn)
        return
    with engine.connect() as own_conn:
        _build_under_schema_lock(engine, schema_name, own_conn)


def _build_under_schema_lock(engine: Engine, schema_name: str, lock_conn: Connection) -> None:
    """Hold the per-schema provisioning lock on ``lock_conn`` while the schema is built."""
    # Serialize concurrent provisioning of the same schema (THERAPY-da7t).
    # A session-scoped advisory lock on ``hashtext(schema_name)`` blocks
    # any second caller for this exact schema until the first commits its
    # template + RLS DDL. Different schemas don't contend (they hash to
    # different keys), so unrelated tenant provisioning runs in parallel.
    # Belt for the failure mode where a retried background task races
    # itself, a double-clicked signup fires two requests, or any other
    # concurrent caller appears -- the second caller sees a populated
    # schema and takes the idempotent legacy-reconcile path.
    #
    # The lock is session-level, so it outlives a commit. Commit straight
    # after taking it: ``pg_advisory_lock`` autobegins a transaction, and a
    # connection left inside one for the whole build is "idle in
    # transaction". Past ``idle_in_transaction_session_timeout`` the server
    # terminates it, and the lock goes with the session -- so a slow build
    # silently lost its serialization, and anything waiting on this key
    # (a schema drop, a second build) went ahead mid-build. Committed, the
    # connection is merely idle, which no timeout here touches.
    lock_conn.execute(text("SELECT pg_advisory_lock(hashtext(:s))"), {"s": schema_name})
    lock_conn.commit()
    try:
        _create_practice_schema_locked(engine, schema_name)
    finally:
        _release_schema_lock(lock_conn, schema_name)


def _release_schema_lock(lock_conn: Connection, schema_name: str) -> None:
    """Release the provisioning lock without letting the release decide the outcome.

    The lock connection sits idle (outside a transaction) for the whole
    build, and an idle connection can still be closed under it -- a network
    drop, a server restart. When that happens the lock went with the server
    session that held it, so there is nothing left to release. Raising here would report a
    finished schema as failed, and from inside ``finally`` it would also
    replace whatever error the build itself raised.

    If the release fails on a connection that is still open, the lock would
    stay held for as long as the pool keeps that connection. Invalidating it
    closes the connection, and the server drops the lock with the session.
    """
    try:
        lock_conn.execute(text("SELECT pg_advisory_unlock(hashtext(:s))"), {"s": schema_name})
        lock_conn.commit()
    except SQLAlchemyError:
        logger.warning(
            "Could not release the provisioning lock for '%s'; discarding its connection",
            schema_name,
            exc_info=True,
        )
        lock_conn.invalidate()


def _create_practice_schema_locked(engine: Engine, schema_name: str) -> None:
    """Body of :func:`create_practice_schema` once the advisory lock is held."""
    is_default_template = schema_name == DEFAULT_PRACTICE_SCHEMA

    if _schema_has_tables(engine, schema_name):
        # Already provisioned. ``tenant_template.sql`` is the only way a
        # tenant schema is built, and that path stamps ``alembic_version``,
        # so a populated, stamped schema is at a known revision and the
        # alembic chain carries it forward — nothing to do here. A populated
        # schema *without* an ``alembic_version`` row is a pre-template
        # tenant; the old ``Base.metadata.create_all`` reconcile (the drift
        # vector behind the 2026-05-21 prod incident — ``chat_messages`` in
        # prod's ``practice`` lost every CHECK constraint) is gone, so
        # surface it loudly rather than silently mutating it from the ORM.
        if not _has_alembic_version(engine, schema_name):
            raise RuntimeError(
                f"Schema '{schema_name}' has tables but no alembic_version row "
                "(pre-template tenant). The create_all reconcile path has been "
                "removed — re-provision the schema from tenant_template.sql, or "
                "stamp it at the matching revision and migrate it manually."
            )
        logger.info("Practice schema '%s' already provisioned; nothing to do", schema_name)
    else:
        _apply_tenant_template(engine, schema_name)
        _stamp_alembic_at_head(engine, schema_name)
        # The form every practice starts with. Here rather than in a
        # migration because the chain is not what builds a fresh schema —
        # a revision that inserted rows would run for practices that
        # already exist and never for the ones being created.
        seed_default_intake_packet(engine, schema_name)
        # Hooks fire only on the fresh-template path. A downstream
        # deployment's overlay hook lays down its own per-tenant
        # addendum + stamps its own tenant-chain bookkeeping so the
        # schema is at HEAD on both chains before any caller starts
        # using it.
        _run_post_provision_hooks(engine, schema_name)
        if not is_default_template:
            _apply_template_row_security(engine, schema_name)

    if not is_default_template:
        reconcile_practice_rls(engine, schema_name)

    logger.info("Practice schema '%s' ready", schema_name)


def reconcile_practice_rls(
    engine: Engine, schema_name: str, *, strict: bool = True
) -> RlsReconcileCounts:
    """Make one practice schema's row-level security match the templates, and commit.

    On its own session, through ``rls_runtime.apply_practice_rls``. Strict by
    default, as provisioning wants it: a schema it just built holds only what
    the templates create, so any other table means a template is missing from
    ``TENANT_RLS_EXTRA_TEMPLATES`` and the practice is refused.
    """
    from sqlalchemy.orm import Session as OrmSession

    from .rls_runtime import apply_practice_rls

    with OrmSession(engine) as session:
        counts = apply_practice_rls(session, schema_name, strict=strict)
        session.commit()
        return counts


def _has_alembic_version(engine: Engine, schema_name: str) -> bool:
    """Return True if ``schema_name`` carries an ``alembic_version`` table.

    A schema built from ``tenant_template.sql`` is stamped at HEAD, so the
    presence of this table distinguishes a properly-provisioned tenant from
    a pre-template one. (Local copy rather than importing from
    ``migrate_tenants`` to avoid the import cycle — that module imports
    :func:`create_practice_schema` from here.)
    """
    with engine.connect() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = :s AND table_name = 'alembic_version'"
            ),
            {"s": schema_name},
        ).scalar()
    return bool(count and count > 0)


def _read_template() -> tuple[str, str]:
    """The template split into its schema part and its row-level security part."""
    body, _, row_security = _TENANT_TEMPLATE_SQL_PATH.read_text().partition(
        TEMPLATE_ROW_SECURITY_MARKER
    )
    return body, row_security


def _apply_tenant_template(engine: Engine, schema_name: str) -> None:
    """Apply the schema part of :file:`tenant_template.sql` to a fresh tenant schema.

    The template is the canonical DDL for a tenant at alembic-HEAD —
    every table, function, index, and FK that the migration chain
    produces. Substituting ``__TENANT_SCHEMA__`` here makes every
    object live in the new tenant's namespace, so unqualified
    references inside function bodies and policies resolve via the
    tenant's own search_path at query time.
    """
    body, _ = _read_template()
    apply_template_sql(engine, schema_name, body)


def _apply_template_row_security(engine: Engine, schema_name: str) -> None:
    """Apply the row-level security part of the template to a fresh practice schema."""
    from .practice_directory import DIRECTORY_ROLE, VISIT_CODER_ROLE, require_directory_role

    _, row_security = _read_template()
    if not row_security.strip():
        return
    with engine.connect() as conn:
        for role in (DIRECTORY_ROLE, VISIT_CODER_ROLE):
            if role in row_security:
                require_directory_role(conn, role)
    apply_template_sql(engine, schema_name, row_security)


def apply_template_sql(engine: Engine, schema_name: str, template_sql: str) -> None:
    """Apply template SQL carrying the ``__TENANT_SCHEMA__`` placeholder to ``schema_name``.

    Creates the schema if it is missing. Also how the template capture
    builds its scratch practice, so the capture applies SQL exactly the way
    provisioning does. ``schema_name`` must already be validated.
    """
    sql = template_sql.replace(_TENANT_SCHEMA_PLACEHOLDER, schema_name)
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema_name}"))
        # Set search_path before the template runs so any unqualified
        # references *inside* function bodies, defaults, or check
        # constraints resolve to the new tenant — not whichever schema
        # the pool's connection last touched.
        conn.execute(text(f"SET search_path = {schema_name}, {PLATFORM_SCHEMA}, public"))
        # pg_dump orders objects so functions are created before the
        # tables their bodies reference (e.g. ``has_patient_access``
        # SELECTs from ``patient_clinicians``). Defer body validation
        # until function execution, mirroring what pg_restore does.
        conn.execute(text("SET check_function_bodies = off"))
        # Straight to a DBAPI cursor with NO parameter argument.
        #
        # ``text()`` is out because SQLAlchemy would parse bind params and trip
        # on the dollar-quoted function bodies. ``exec_driver_sql`` is out too,
        # and less obviously: it always hands the driver a parameter collection,
        # which makes psycopg2 treat ``%`` as a placeholder, and the template's
        # row-level security section does contain one (the practice-answers
        # policy's ``LIKE 'calendar:%'``). Through a parameter collection it
        # would break provisioning with ``TypeError: immutabledict is not a
        # sequence``, an error that names neither the percent sign nor this
        # line. The platform template hit
        # exactly that (its pentest CHECK renders as
        # ``like_escape('practice\\_pentest\\_%', '\\')``), which is how the trap
        # was found. psycopg2 only interpolates when parameters are passed.
        cursor = conn.connection.cursor()
        cursor.execute(sql)


def _schema_has_tables(engine: Engine, schema_name: str) -> bool:
    """Return True if ``schema_name`` already contains any base table.

    Used to choose between the canonical-template apply (fresh
    schemas) and the legacy reconcile path (existing schemas).
    """
    with engine.connect() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = :s AND table_type = 'BASE TABLE'"
            ),
            {"s": schema_name},
        ).scalar()
    return bool(count and count > 0)
