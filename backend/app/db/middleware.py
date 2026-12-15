# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Database session middleware for PostgreSQL backend.

Creates a SQLAlchemy session per request, resolves the tenant schema
from the auth token, and handles commit/rollback/close at request boundaries.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from ..logging_config import bind_log_tenant_id
from ..middleware.dpop import INSTALL_ID_HEADER
from . import (
    DEFAULT_PRACTICE_SCHEMA,
    _current_patient_id,
    _current_tenant_schema,
    _current_user_id,
    _request_session,
    clear_tenant_schema,
    get_session_factory,
    set_tenant_schema,
)
from .template_write_guard import guard_template_writes

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import Request, Response
    from sqlalchemy.orm import Session
    from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Where ``dispatch`` leaves the request's session for ``__call__`` to finish
#: once the whole response, background tasks included, has run.
_SCOPE_SESSION_KEY = "pablo.db_session"

#: The health endpoint's path. A request to it turned away here answers with
#: the same body the health handler uses, so a probe reads the same thing
#: whichever layer said "not yet".
HEALTH_PATH = "/api/health"

#: The session-liveness endpoints (``app.routes.auth``). Every open tab polls
#: them, and they answer from the idle-session store and the verified token
#: alone: no route behind them reads the database. So no session is opened
#: and no practice is resolved for them, which keeps a tab left open all day
#: from costing a pooled connection and the practice lookup on every poll.
#: Exact paths: a route added under them later is not skipped by accident.
SESSION_LIVENESS_PATHS: frozenset[str] = frozenset({"/api/auth/session", "/api/auth/session/touch"})


def _needs_no_database(request: Request) -> bool:
    """True for a session-liveness poll that nothing in the stack reads the database for.

    A request carrying a device install id is the exception. The proof-of-
    possession middleware runs inside this one and looks that device up in the
    request's session, so such a request keeps the session it always had.
    """
    return (
        request.url.path in SESSION_LIVENESS_PATHS
        and request.headers.get(INSTALL_ID_HEADER) is None
    )


#: Seconds a client should wait before retrying a request turned away because
#: the database could not be reached.
DATABASE_UNAVAILABLE_RETRY_AFTER_S = 5


def _database_unavailable_response(
    request: Request, exc: OperationalError | PoolTimeoutError
) -> JSONResponse:
    """Answer 503 for a request whose prelude could not reach the database.

    A new instance's first connections can take a while to come up, and the
    platform's startup probe hits ``/api/health`` inside that window. The
    health handler already answers 503 when it cannot connect, but the prelude
    connects first (``set_tenant_schema`` issues SQL), so the failure used to
    escape as an unhandled exception and every deploy logged a crash for what
    is an ordinary "not ready yet". The request has done no work, so the honest
    answer is "retry", logged at WARNING.

    Logs the exception TYPE only, and never the path, which can carry record
    ids — the route template is not known yet, because routing has not run.
    """
    logger.warning(
        "database_unavailable_in_request_prelude method=%s error=%s",
        request.method,
        type(exc).__name__,
        extra={"event": "database_unavailable_in_request_prelude"},
    )
    headers = {"Retry-After": str(DATABASE_UNAVAILABLE_RETRY_AFTER_S)}
    if request.url.path == HEALTH_PATH:
        return JSONResponse({"status": "unavailable"}, status_code=503, headers=headers)
    return JSONResponse(
        {
            "error": {
                "code": "SERVICE_UNAVAILABLE",
                "message": "Temporarily unavailable. Please retry in a few seconds.",
                "details": {},
            }
        },
        status_code=503,
        headers=headers,
    )


def _verify_and_stash_clinician_identity(request: Request) -> None:
    """Verify an ``Authorization`` credential as a clinician's and cache it.

    Runs on **every** request carrying one, whether or not multi-tenancy is
    enabled. Two things depend on that being unconditional:

    * Clinician dependencies (``require_mfa``, ``get_current_user_id``,
      ``get_tenant_context``) reuse the stash instead of re-verifying, so
      doing it here costs nothing net — it moves the verification, it
      does not add one.
    * ``get_patient_context`` treats the presence of a stashed identity as
      "this credential belongs to a clinician" and refuses the request.
      That is the only structural thing keeping a clinician's token from
      being offered to a patient resolver, so it runs unconditionally,
      before any schema resolution — a guard that only arms once something
      else has succeeded is a guard with a hole in it.

    Errors are swallowed: this is a cache-priming step, and a bad token
    must be rejected by the auth dependencies with their specific error
    codes, not turned into a 500 here. A token that fails to verify simply
    leaves nothing stashed, which is the correct input to both consumers.

    **A rejection and a failure are not distinguished here, and the obvious
    fix for that is wrong.** "Nothing stashed" means both "every verifier
    decided this is not a clinician's token" and "a verifier could not
    decide" — and the second matters, because ``verify_id_token`` makes a
    network round trip (``check_revoked=True``), so a provider outage
    produces it while holding a credential that may well be a clinician's.
    ``get_patient_context`` then offers that credential to patient
    resolvers, and only the resolver contract stands in the way.

    The tempting fix is a "verification errored" marker that
    ``get_patient_context`` also refuses on, mirroring
    ``PatientResolverRegistry.resolve``'s rule one layer down. It was
    tried, and it fires far too widely: ``verify_firebase_token`` calls
    ``initialize_firebase_app()`` OUTSIDE its ``try``, so a deployment with
    no Firebase credentials raises here on **every** request, permanently.
    A marker would make patient authentication silently impossible in any
    install that does not run Firebase — a worse failure than the hole it
    closes, and a harder one to diagnose. Distinguishing "this verifier is
    not configured" from "this verifier broke mid-flight" has to happen in
    the verifier layer, as a typed error, not by exception-shape guessing
    out here. Until it does, the resolver contract in
    ``PatientPrincipalResolver`` carries it.

    **It ignores the scheme entirely, and that is deliberate.** The obvious
    version checks for ``bearer`` — and then the guard covers exactly one
    scheme while ``_credential_from_request`` builds a ``PatientCredential``
    out of *any* scheme it finds, keying the registry on it. A clinician's
    token sent as ``Authorization: Token <jwt>`` would be skipped here and
    handed to whatever resolver registers under ``"token"``, which is the
    single point of failure the guard exists to remove. That is also the
    exact shape of the bug this parse already had once, where a
    case-sensitive ``"Bearer "`` comparison let ``bearer`` through. The
    seam is deliberately scheme-open so a future front door can register a
    non-bearer kind; the guard has to be at least as open as the seam it
    guards, so it attempts verification on any credential value and lets
    the verifier decide. A non-clinician credential simply fails to verify
    and stashes nothing, which is the same outcome as skipping it.
    """
    auth_header = request.headers.get("authorization", "")
    # Mirror ``_credential_from_request``'s parse exactly — same split, same
    # strip, same emptiness test. The two must agree on what counts as a
    # credential, or the guard has a hole shaped like the difference.
    scheme, _, token = auth_header.partition(" ")
    if not scheme or not token.strip():
        return

    token = token.strip()
    try:
        from ..auth.service import verify_token

        identity = verify_token(token)

        # Cache the verified identity on request.state so downstream
        # dependencies (require_mfa, get_current_user_id, etc.) reuse it
        # instead of re-verifying. request.state is request-scoped — no
        # cross-request leakage. Firebase tokens also populate the legacy
        # decoded-token cache for the _get_cached_token fast-path.
        request.state.verified_identity = identity
        request.state.verified_identity_token = token
        if identity.provider == "firebase":
            request.state.decoded_firebase_token = identity.claims
            request.state.verified_firebase_token_raw = token
    except Exception:
        logger.debug("Middleware identity verification skipped (token parse failed)")


# Why a request has no practice schema. Coarse labels carrying no
# identifiers — enough to tell the cases apart when reading logs, since they
# have different causes. An unauthenticated request is the ordinary one, and
# the only one left on the default schema.
UNRESOLVED_UNAUTHENTICATED = "unauthenticated"
UNRESOLVED_NO_EMAIL = "identity-carries-no-email"
UNRESOLVED_EMAIL_UNVERIFIED = "identity-email-not-verified"
UNRESOLVED_NO_MAPPING = "no-practice-mapping-for-identity"
UNRESOLVED_LOOKUP_RAISED = "practice-lookup-raised"


def _resolve_schema_from_request(request: Request) -> tuple[str | None, str]:
    """Extract tenant schema from the Authorization header.

    Reuses the identity ``_verify_and_stash_clinician_identity`` already
    verified for this request, looks up the account it belongs to, then
    resolves the practice schema through ``app.auth.service._resolve_practice``
    (from the account's membership, or for an account without one from its
    email, so it is provider-agnostic). The answer is kept on the request for
    the auth dependencies that follow.

    Only an email the issuer has verified is looked up. An invite writes the
    email-to-practice mapping before the invitee has an account, and a
    password account can be registered for any address, so until the
    provider confirms the person controls the address it identifies nobody
    (``get_tenant_context`` refuses the same token with a 403).

    Returns ``(schema, reason)``. The reason exists so the caller can say WHY
    a signed-in request is running without a practice schema. An unqualified
    query there reports a missing relation — an error that describes the
    symptom rather than the cause. Naming the reason turns that into
    something a log can answer directly.

    Errors are still swallowed here — dependencies validate the token
    afterwards, and a transient lookup failure should not become a 500 in the
    middleware — but the caller now records that one occurred, rather than it
    passing unremarked.
    """
    identity = getattr(request.state, "verified_identity", None)
    if identity is None:
        return None, UNRESOLVED_UNAUTHENTICATED
    if not identity.email:
        return None, UNRESOLVED_NO_EMAIL
    if not identity.email_verified:
        return None, UNRESOLVED_EMAIL_UNVERIFIED

    try:
        from ..auth.service import _resolve_practice_for_identity

        practice = _resolve_practice_for_identity(
            request, identity.provider, identity.subject_id, identity.email
        )
        if practice:
            # The earliest point the practice is known, and before any route
            # or dependency logs: every line for the request carries it.
            bind_log_tenant_id(practice[0])
            request.state.resolved_practice_id = practice[0]
            return practice[1], "resolved"  # schema_name
    except Exception as exc:
        # Exception TYPE only — never the message, which can carry the email
        # or row content (guardrail #5).
        return None, f"{UNRESOLVED_LOOKUP_RAISED}:{type(exc).__name__}"
    return None, UNRESOLVED_NO_MAPPING


def _note_practice_hold(request: Request, session: Session) -> None:
    """Put the resolved practice's current hold message on the request, ``None`` when not held."""
    from ..practice_hold import PRACTICE_HOLD_STATE, active_hold

    practice_id = getattr(request.state, "resolved_practice_id", None)
    hold = None if practice_id is None else active_hold(session, practice_id)
    setattr(request.state, PRACTICE_HOLD_STATE, None if hold is None else hold.current_message())


def _practice_hold_refusal(request: Request) -> JSONResponse | None:
    """The 403 for a held practice's member, except on the paths a held member still needs."""
    from ..practice_hold import PRACTICE_HOLD_STATE, PRACTICE_ON_HOLD, reachable_while_held

    message = getattr(request.state, PRACTICE_HOLD_STATE, None)
    if message is None or reachable_while_held(request.url.path):
        return None
    return JSONResponse(
        {"error": {"code": PRACTICE_ON_HOLD, "message": message, "details": {}}},
        status_code=403,
    )


class DatabaseSessionMiddleware(BaseHTTPMiddleware):
    """Manage SQLAlchemy session lifecycle per HTTP request.

    Creates a session, resolves the tenant schema from the auth token,
    and sets the search_path BEFORE any route handler or dependency runs.
    This eliminates race conditions where repo dependencies resolve before
    get_tenant_context sets the schema.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request, then end whatever the session began after ``dispatch`` let go.

        ``dispatch`` commits and closes the session when ``call_next`` returns,
        which is as soon as the route's response HEADERS are ready. A streaming
        body that reads while it streams, and a ``BackgroundTask`` attached to
        the response, both run after that, in the route's context, holding the
        same ``Session``. A closed session is reusable: their first statement
        begins a new transaction on a freshly checked-out connection, and
        nothing ended it. The connection sat ``idle in transaction`` until the
        garbage collector freed the session or Postgres's
        ``idle_in_transaction_session_timeout`` killed the backend, and the
        next request to draw it from the pool failed on a closed socket. Any
        write made there (an audit row recorded after an export finished) was
        never committed.

        ``BaseHTTPMiddleware.__call__`` returns only once the downstream app
        has finished, background tasks included, so this is the point where
        nothing can touch the session again.
        """
        if scope["type"] != "http":
            await super().__call__(scope, receive, send)
            return
        try:
            await super().__call__(scope, receive, send)
        except BaseException:
            session = scope.pop(_SCOPE_SESSION_KEY, None)
            if session is not None:
                await run_in_threadpool(self._discard_after_response, session)
            raise
        session = scope.pop(_SCOPE_SESSION_KEY, None)
        if session is not None and session.in_transaction():
            await run_in_threadpool(self._finish_after_response, session)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if _needs_no_database(request):
            # No session, no schema, no prelude: the route verifies the token
            # itself (``get_session_peek_claims``) and reads only Redis. With no
            # request session, anything that did try the database there would
            # fail loudly rather than run against the template.
            return await call_next(request)
        session = get_session_factory()()
        guard_template_writes(session)
        _request_session.set(session)
        request.scope[_SCOPE_SESSION_KEY] = session

        # The prelude below verifies the credential against the identity
        # provider (a network round trip, because `check_revoked=True`) and
        # resolves the practice schema (a database query). Both are
        # synchronous and blocking, and `dispatch` runs ON THE EVENT LOOP —
        # so calling them inline stops the entire worker for as long as they
        # take, not merely this request.
        #
        # That is not theoretical. On 2026-09-10 the provider stalled for
        # ~152s; every in-flight request froze with it, the worker logged
        # nothing at all for 62 of those seconds, and Postgres reaped the
        # whole pool's idle-in-transaction connections underneath requests
        # that were powerless to commit. They then woke onto dead sockets and
        # returned 500. Running the prelude in a worker thread keeps one slow
        # credential check to one slow request. (PABLO-pjdb)
        #
        # A database that cannot be reached yet is answered here with a 503.
        # The catch wraps the prelude alone, never the route: an
        # OperationalError raised by a handler is a real failure mid-request
        # and propagates as one.
        try:
            schema, unresolved_reason = await run_in_threadpool(
                self._prepare_outside_transaction, request, session
            )
        except (OperationalError, PoolTimeoutError) as exc:
            session.close()
            _request_session.set(None)
            return _database_unavailable_response(request, exc)

        hold_refusal = _practice_hold_refusal(request)
        if hold_refusal is not None:
            session.close()
            _request_session.set(None)
            return hold_refusal

        # `set_tenant_schema` also stashes the schema in the
        # `_current_tenant_schema` ContextVar, so the pool-checkout listener
        # can re-arm `search_path` if a later operation grabs a fresh
        # connection. `run_in_threadpool` gives the worker a COPY of this
        # context, so that write died with the thread — re-apply it here, on
        # the loop, where the rest of the request will actually read it.
        _current_tenant_schema.set(schema)

        try:
            response = await call_next(request)
            if unresolved_reason is not None:
                # Logged after routing so the route TEMPLATE is available —
                # never request.url.path, which carries record ids.
                #
                # A lookup that RAISED is an ERROR: the caller may well have a
                # practice, and this request ran without it. No mapping, no
                # email or an unverified one stays a WARNING — that is also
                # what an administrator without a practice, or an account
                # before its first sign-in or verification, looks like.
                route = request.scope.get("route")
                lookup_raised = unresolved_reason.startswith(UNRESOLVED_LOOKUP_RAISED)
                logger.log(
                    logging.ERROR if lookup_raised else logging.WARNING,
                    "tenant_schema_unresolved route=%s method=%s status=%s reason=%s "
                    "ran_without_practice_schema",
                    getattr(route, "path", "unmatched"),
                    request.method,
                    getattr(response, "status_code", "unknown"),
                    unresolved_reason,
                    extra={"event": "tenant_schema_unresolved"},
                )
            # Guard: refuse to commit if the session still points at the
            # default 'practice' schema with changes pending. A write that
            # was already flushed is refused at the flush instead
            # (``template_write_guard``) — this check never sees it.
            if session.dirty or session.new or session.deleted:
                self._assert_tenant_isolation(session)
            session.commit()
            return response
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
            _request_session.set(None)
            _current_tenant_schema.set(None)
            # Clear the RLS user id so a future request reusing this
            # ContextVar slot (only possible if a future code path
            # ever shares it across requests) sees a clean slate.
            # Belt-and-braces against cross-tenant identity leak.
            _current_user_id.set(None)
            # Same for the patient principal. This one matters more than
            # belt-and-braces: a patient id left armed would re-arm
            # app.current_patient_id on the next transaction through the
            # after_begin listener, so a leaked slot reads as "a patient
            # is calling" on a request that has no patient at all.
            _current_patient_id.set(None)

    @classmethod
    def _prepare_outside_transaction(
        cls, request: Request, session: Session
    ) -> tuple[str | None, str | None]:
        """Run ``_prepare``, then end the transaction its ``SET search_path`` began.

        Arming the session issues ``SET search_path``, which opens a
        transaction. Left open, it lasted until the route returned, so a route
        that waits on something other than the database before its first
        query (a model call, a request to another service) held the
        connection idle inside a transaction the whole time. Past
        ``idle_in_transaction_session_timeout`` the server terminated it, and
        the commit at the end of the request failed on a closed connection.

        Ending it here loses nothing: the schema stays recorded on the session
        and in the ContextVar ``dispatch`` re-sets, and the pool checkout and
        ``after_begin`` listeners put it on whichever connection the route's
        first query begins on, including a connection the pool has just
        created. A session with no practice is set to the platform schema and
        ``public`` by ``after_begin`` every time, since the checkout listener
        has nothing to apply for it. Nothing is written in the prelude, so the
        commit only closes the transaction.
        """
        result = cls._prepare(request, session)
        session.commit()
        return result

    @staticmethod
    def _prepare(request: Request, session: Session) -> tuple[str | None, str | None]:
        """Verify the caller, resolve their practice schema, and arm the session.

        Runs in a worker thread (see ``dispatch``) because every step blocks:
        token verification calls the identity provider, schema resolution
        queries the database, and ``set_tenant_schema`` issues SQL.

        Returns ``(schema, unresolved_reason)``. The reason is ``None`` when
        the schema resolved, or when the request simply carried no credential
        — public routes read no practice data, so that case is ordinary and
        stays quiet; logging it would bury the cases worth reading.

        Only an unauthenticated request runs on the default schema. A
        signed-in one that resolves to no practice — an unverified email, no
        mapping yet, a failed lookup — runs with no practice schema at all
        (``schema`` is ``None``). The default schema is the template every new
        practice is built from and carries no row security, so a signed-in
        request on it could read or write data that belongs to nobody. The
        auth dependencies refuse such a session with its specific code; this
        makes sure that whatever runs before or without them cannot reach the
        template either.

        Ordering here is load-bearing and must not be rearranged.
        """
        # Verify the bearer token before any dependency runs, and before the
        # schema is resolved: `get_patient_context` reads the stash to refuse
        # clinician credentials on patient routes, and that guard must not
        # depend on resolution having succeeded. See the function's docstring.
        _verify_and_stash_clinician_identity(request)

        # Resolve tenant schema from auth token before any dependencies run.
        # This prevents race conditions where repo factories query the DB
        # before get_tenant_context sets the schema.
        resolved, reason = _resolve_schema_from_request(request)
        if resolved:
            set_tenant_schema(session, resolved)
            _note_practice_hold(request, session)
            return resolved, None
        if reason == UNRESOLVED_UNAUTHENTICATED:
            set_tenant_schema(session, DEFAULT_PRACTICE_SCHEMA)
            return DEFAULT_PRACTICE_SCHEMA, None
        clear_tenant_schema(session)
        return None, reason

    @classmethod
    def _finish_after_response(cls, session: Session) -> None:
        """Commit work done after the response started, under the same guard as the request's."""
        try:
            if session.dirty or session.new or session.deleted:
                cls._assert_tenant_isolation(session)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @staticmethod
    def _discard_after_response(session: Session) -> None:
        """Roll back whatever a failed post-response step began, and release the connection."""
        try:
            session.rollback()
        finally:
            session.close()

    @staticmethod
    def _assert_tenant_isolation(session: Session) -> None:
        """Prevent commits to the provisioning template schema.

        Every deployment runs a real ``practice_*`` schema, so a commit whose
        search_path still leads with the template is a request that never
        resolved a practice — writing there would put a tenant's data in the
        shape every future tenant is cloned from.
        """
        from sqlalchemy import text

        result = session.execute(text("SHOW search_path"))
        search_path = result.scalar() or ""
        # The default schema is "practice, platform, public".
        # A properly scoped tenant session looks like "practice_xxx, platform, public".
        first_schema = search_path.split(",")[0].strip().strip('"')
        if first_schema == DEFAULT_PRACTICE_SCHEMA:
            logger.error(
                "TENANT ISOLATION VIOLATION blocked: attempted commit to the "
                "provisioning template schema '%s'. "
                "Dirty=%d New=%d Deleted=%d search_path='%s'",
                DEFAULT_PRACTICE_SCHEMA,
                len(session.dirty),
                len(session.new),
                len(session.deleted),
                search_path,
            )
            session.rollback()
            msg = (
                "Tenant isolation violation: data would be written to the shared "
                "schema instead of the tenant's schema. This request has been blocked."
            )
            raise RuntimeError(msg)
