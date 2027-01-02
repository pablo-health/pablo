# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Give the end-to-end stack practices beyond the shared one.

Every account in the e2e stack used to land in the same practice, because
every account gets there the same way: signing up with no invite takes the
auto-provision path in ``app.auth.service``, which maps the identity onto
``DEFAULT_PRACTICE_ID`` by name. One practice means cross-tenant isolation is
never exercised THROUGH THE APP -- it is proven at the integration layer
against a NOBYPASSRLS role, which is the real boundary, but no browser spec
had ever asked whether one practice can read another's patients. That is the
claim the product rests on, and the layer a real user actually goes through
was the one layer not covered.

Two more practices exist for a different reason: some behaviour only happens
to a practice that has never answered a question, and the shared practice
answered it long ago. The first-client portal prompt is asked once, of a
practice that has never said whether it offers the portal; every worker
shares the default practice and the fixtures turn its portal on, so it can
never be asked there. ``e2e-fresh-yes`` and ``e2e-fresh-no`` are kept
unanswered — their portal answer is cleared on every run of this script — so
the spec for each path starts where a brand-new practice does.

THE LEVER is that the auto-provision mapping is idempotent and never
overwrites: an email that already resolves keeps whatever practice it resolves
to. So a mapping written HERE, before that address first signs in, wins, and
auto-provision returns early when the user arrives.

A script rather than a route or a startup hook, deliberately. Nothing in the
running product can reach this -- it is invoked once by the e2e compose stack
and by nothing else, so there is no test-only branch sitting in the request
path waiting to be reached in production by accident.

Idempotent: the stack can be restarted without dropping its volume, so this
must be safe to run against a database that already has these practices.

Usage (from the e2e compose stack, after migrations have run)::

    python -m backend.scripts.e2e_seed_second_practice
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path

# Same shape as the other scripts here (clearinghouse_smoke, chat_gateway_smoke):
# the container's WORKDIR is /app with the source under /app/backend, while a
# developer runs this from the repo root, so the package root is put on the path
# explicitly rather than assumed.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("e2e-seed-second-practice")


@dataclass(frozen=True)
class SeededPractice:
    """A practice this script provisions, and the one address that signs into it.

    Fixed rather than random, because two processes need to agree on them
    without talking: this script writes the mapping, and the e2e fixtures
    (``frontend/e2e/fixtures/auth.ts``, ``fixtures/freshPractice.ts``) sign a
    user in with it. ``make e2e-down`` drops the volume, so a fixed address
    cannot collide across runs.
    """

    id: str
    schema: str
    email: str
    name: str
    #: Clear the practice's portal answer on every run, so it is always a
    #: practice that has never been asked.
    unanswered: bool = False
    #: Tables in the practice's schema emptied on every run, so a spec that
    #: builds up state across its cases starts from nothing each bring-up.
    emptied: tuple[str, ...] = ()
    #: A portal address given to the practice directly, for one the minter
    #: would never hand out.
    slug: str | None = None
    #: More addresses that sign into the same practice as clinicians who do
    #: not own it. The owner is ``email``.
    colleagues: tuple[str, ...] = ()
    #: Register the practice under no owner address, as the deployment's own
    #: practice is: the first account to sign in is recorded as its owner.
    unowned: bool = False


SECOND_PRACTICE = SeededPractice(
    id="e2e-second",
    schema="practice_e2e_second",
    email="e2e-second-practice@example.com",
    name="Second Practice",
)
FRESH_YES = SeededPractice(
    id="e2e-fresh-yes",
    schema="practice_e2e_fresh_yes",
    email="e2e-fresh-yes@example.com",
    name="Fresh Practice Yes",
    unanswered=True,
)
FRESH_NO = SeededPractice(
    id="e2e-fresh-no",
    schema="practice_e2e_fresh_no",
    email="e2e-fresh-no@example.com",
    name="Fresh Practice No",
    unanswered=True,
)
# Its own practice for a spec that turns Messages off: doing that in the shared
# practice would pull the Messages page out from under the specs that use it.
FRESH_MESSAGES = SeededPractice(
    id="e2e-fresh-messages",
    schema="practice_e2e_fresh_messages",
    email="e2e-fresh-messages@example.com",
    name="Fresh Practice Messages",
    unanswered=True,
)
# Its own practice for the spec that follows a calendar feed: a feed puts a
# season of sessions on the calendar and a question on every one of them,
# which no spec sharing the default practice's calendar should have to see.
# Its cases build on each other's reads, so what they leave — the feed, its
# questions, the sessions booked and the charts — is emptied on every
# bring-up, the way the unanswered practices' portal answer is.
FRESH_FEED = SeededPractice(
    id="e2e-fresh-feed",
    schema="practice_e2e_fresh_feed",
    email="e2e-fresh-feed@example.com",
    name="Fresh Practice Feed",
    emptied=(
        "ical_sync_configs",
        "external_calendar_events",
        "appointments",
        "patient_source_mappings",
        "patients",
    ),
)
# Its own practice for the specs about a practice's own domains: once one of
# its portal hosts is the working primary, every portal link the practice
# sends goes to that host, which the specs sharing the default practice's
# invitations should never see. Its hosts are written by
# e2e_seed_practice_domains.py.
FRESH_DOMAINS = SeededPractice(
    id="e2e-fresh-domains",
    schema="practice_e2e_fresh_domains",
    email="e2e-fresh-domains@example.com",
    name="Fresh Practice Domains",
)
# Its own practice for the spec about a practice's hosted addresses: it
# publishes a website and holds no host of its own, so its hosted addresses
# are its only ones.
FRESH_HOSTED = SeededPractice(
    id="e2e-fresh-hosted",
    schema="practice_e2e_fresh_hosted",
    email="e2e-fresh-hosted@example.com",
    name="Fresh Practice Hosted",
)
# A practice holding a portal address that was reserved after it was given,
# which the minter refuses today: it keeps the address, and gets no hosted
# address under a hosted domain.
FRESH_RESERVED = SeededPractice(
    id="e2e-fresh-reserved",
    schema="practice_e2e_fresh_reserved",
    email="e2e-fresh-reserved@example.com",
    name="Fresh Practice Reserved",
    slug="status",
)
# A practice that has never described its hours, for the spec that walks the
# calendar's first-run hours step. The step is only asked of a practice with
# no availability rules at all, and the spec saves some, so they are emptied
# on every bring-up.
FRESH_HOURS = SeededPractice(
    id="e2e-fresh-hours",
    schema="practice_e2e_fresh_hours",
    email="e2e-fresh-hours@example.com",
    name="Fresh Practice Hours",
    emptied=("availability_rules",),
)
# Its own practice for the painted week spec: saving a week replaces all of a
# clinician's hours, which every spec seeding hours in the shared practice
# would see. Its hours and offices are emptied on every bring-up.
FRESH_WEEK = SeededPractice(
    id="e2e-fresh-week",
    schema="practice_e2e_fresh_week",
    email="e2e-fresh-week@example.com",
    name="Fresh Practice Week",
    emptied=("availability_rules", "practice_locations"),
)
# Two clinicians for the spec about an owner editing a colleague's week. Its
# own, because the colleague must be neither owner nor admin, and a save
# replaces the colleague's hours.
FRESH_WHOSE_WEEK = SeededPractice(
    id="e2e-fresh-whose-week",
    schema="practice_e2e_fresh_whose_week",
    email="e2e-fresh-whose-week@example.com",
    name="Fresh Practice Whose Week",
    emptied=("availability_rules", "practice_admins"),
    colleagues=("e2e-fresh-whose-week-colleague@example.com",),
)
# Its own practice for the spec about a two-week pattern: saving a week
# replaces all of a clinician's hours, and the spec reads every hour the
# calendar draws, so nothing else may put hours there. Emptied on every
# bring-up.
FRESH_TWO_WEEK = SeededPractice(
    id="e2e-fresh-two-week",
    schema="practice_e2e_fresh_two_week",
    email="e2e-fresh-two-week@example.com",
    name="Fresh Practice Two Week",
    emptied=("availability_rules",),
)
# Its own practice for the spec about starting a recording against a client's
# answer about AI-assisted notes. That answer only counts while the practice
# asks its clients, and the spec about the setting turns it off in the shared
# practice for a while.
FRESH_CONSENT = SeededPractice(
    id="e2e-fresh-consent",
    schema="practice_e2e_fresh_consent",
    email="e2e-fresh-consent@example.com",
    name="Fresh Practice Consent",
)
# Its own practice for the spec about when session audio is deleted: it sets
# the practice to delete on signing, which every other spec's recordings would
# feel.
FRESH_RETENTION = SeededPractice(
    id="e2e-fresh-retention",
    schema="practice_e2e_fresh_retention",
    email="e2e-fresh-retention@example.com",
    name="Fresh Practice Retention",
)
# Its own practice for the spec about away dates: away dates in the shared
# practice would acknowledge every other portal spec's messages.
FRESH_AWAY = SeededPractice(
    id="e2e-fresh-away",
    schema="practice_e2e_fresh_away",
    email="e2e-fresh-away@example.com",
    name="Fresh Practice Away",
)
# A practice with two clinicians, for the spec about practice admins: the
# owner makes the colleague an admin and takes it away again. Its own, because
# the grant would change what every other clinician of the shared practice may
# do. Grants are emptied on every bring-up.
FRESH_ADMINS = SeededPractice(
    id="e2e-fresh-admins",
    schema="practice_e2e_fresh_admins",
    email="e2e-fresh-admins@example.com",
    name="Fresh Practice Admins",
    emptied=("practice_admins",),
    colleagues=("e2e-fresh-admins-colleague@example.com",),
)
# A practice with two clinicians, for the spec about coverage: one sets away
# dates and asks the other to cover, the other accepts and opens a client's
# record. Its own, because away dates in the shared practice would acknowledge
# every other portal spec's messages.
FRESH_COVERAGE = SeededPractice(
    id="e2e-fresh-coverage",
    schema="practice_e2e_fresh_coverage",
    email="e2e-fresh-coverage@example.com",
    name="Fresh Practice Coverage",
    colleagues=("e2e-fresh-coverage-colleague@example.com",),
)
# A practice with two clinicians, for the spec about transferring a client:
# the owner hands a client to the colleague, who opens it, and the owner no
# longer can. Its own, because the transfer changes who sees that client.
FRESH_TRANSFER = SeededPractice(
    id="e2e-fresh-transfer",
    schema="practice_e2e_fresh_transfer",
    email="e2e-fresh-transfer@example.com",
    name="Fresh Practice Transfer",
    colleagues=("e2e-fresh-transfer-colleague@example.com",),
)
# A practice with two clinicians, for the spec about portal self-booking: a
# client of the colleague books into the colleague's diary, not the owner's.
# Its own, because it needs a clinician who is not the practice's owner.
FRESH_SELF_BOOKING = SeededPractice(
    id="e2e-fresh-self-booking",
    schema="practice_e2e_fresh_self_booking",
    email="e2e-fresh-self-booking@example.com",
    name="Fresh Practice Self Booking",
    colleagues=("e2e-fresh-self-booking-colleague@example.com",),
)
# A practice with two clinicians, for the spec about the practice calendar:
# the owner sees the colleague's visit without the client's name, and the
# colleague, neither owner nor admin, is refused. Its own, because the admins
# spec makes its colleague an admin.
FRESH_OVERVIEW = SeededPractice(
    id="e2e-fresh-overview",
    schema="practice_e2e_fresh_overview",
    email="e2e-fresh-overview@example.com",
    name="Fresh Practice Overview",
    emptied=("practice_admins",),
    colleagues=("e2e-fresh-overview-colleague@example.com",),
)
# A practice with two clinicians, for the spec about colleagues' calendars:
# the owner goes away, the colleague covers, sees the covered client's visit
# and starts its session. Its own, because a level and away dates would change
# what every other clinician of the shared practice sees.
FRESH_CALENDARS = SeededPractice(
    id="e2e-fresh-calendars",
    schema="practice_e2e_fresh_calendars",
    email="e2e-fresh-calendars@example.com",
    name="Fresh Practice Calendars",
    emptied=("clinician_calendar_visibility",),
    colleagues=("e2e-fresh-calendars-colleague@example.com",),
)
# Three practices for the membership specs (frontend/e2e/specs/membership.spec.ts):
# an account is granted into one, re-granted to another, and moved between
# them, and the third is deactivated and brought back. Their own, because a
# grant, a revoke or a deactivation in a practice another spec signs into
# would change what that spec sees.
FRESH_MEMBERSHIP_ONE = SeededPractice(
    id="e2e-fresh-membership-one",
    schema="practice_e2e_fresh_membership_one",
    email="e2e-fresh-membership-one@example.com",
    name="Fresh Practice Membership One",
)
FRESH_MEMBERSHIP_TWO = SeededPractice(
    id="e2e-fresh-membership-two",
    schema="practice_e2e_fresh_membership_two",
    email="e2e-fresh-membership-two@example.com",
    name="Fresh Practice Membership Two",
)
FRESH_MEMBERSHIP_GONE = SeededPractice(
    id="e2e-fresh-membership-gone",
    schema="practice_e2e_fresh_membership_gone",
    email="e2e-fresh-membership-gone@example.com",
    name="Fresh Practice Membership Gone",
)
# A practice for the invitation spec (frontend/e2e/specs/practice-invite.spec.ts):
# its owner invites an address and another account accepts. Its own, because
# each run adds a member, and the admins spec reads its practice's members.
FRESH_INVITES = SeededPractice(
    id="e2e-fresh-invites",
    schema="practice_e2e_fresh_invites",
    email="e2e-fresh-invites@example.com",
    name="Fresh Practice Invites",
)
# A practice for the eligibility refresh spec
# (frontend/e2e/specs/eligibility-refresh.spec.ts): its owner imports
# insurance for its clients and runs a refresh over every active client with
# coverage. Its own, because a refresh reads the whole practice, so clients
# other specs insure would land in its report.
FRESH_REFRESH = SeededPractice(
    id="e2e-fresh-refresh",
    schema="practice_e2e_fresh_refresh",
    email="e2e-fresh-refresh@example.com",
    name="Fresh Practice Refresh",
)
# A practice for the panel applications spec
# (frontend/e2e/specs/panel-applications-self-filed.spec.ts): its owner adds
# and updates applications. Its own, because the credentialing screen of the
# shared clinician renders differently once any application exists.
FRESH_PANELS = SeededPractice(
    id="e2e-fresh-panels",
    schema="practice_e2e_fresh_panels",
    email="e2e-fresh-panels@example.com",
    name="Fresh Practice Panels",
)
# A practice for the practice hold spec (frontend/e2e/specs/practice-hold.spec.ts):
# the spec holds it, so every request its owner makes is refused until the
# spec releases it. Its own, because a hold on a shared practice would refuse
# every other spec signed into it.
FRESH_HOLD = SeededPractice(
    id="e2e-fresh-hold",
    schema="practice_e2e_fresh_hold",
    email="e2e-fresh-hold@example.com",
    name="Fresh Practice Hold",
)
# A practice with two clinicians, for the spec about merging two records of one
# client (frontend/e2e/specs/client-merge.spec.ts): the owner merges two of the
# colleague's records and undoes it, and the colleague, neither owner nor admin,
# is refused. Its own, because a merge changes who sees which record.
FRESH_MERGE = SeededPractice(
    id="e2e-fresh-merge",
    schema="practice_e2e_fresh_merge",
    email="e2e-fresh-merge@example.com",
    name="Fresh Practice Merge",
    emptied=("practice_admins",),
    colleagues=("e2e-fresh-merge-colleague@example.com",),
)
# A practice registered under no owner address, with two clinicians, for the
# spec about who owns such a practice (practice-unowned.spec.ts): the first to
# sign in is its owner, and the colleague may neither export it nor sign its
# agreement. Its own, because the shared practice's owner is fixed at seed
# time (SHARED_OWNER_EMAIL).
FRESH_UNOWNED = SeededPractice(
    id="e2e-fresh-unowned",
    schema="practice_e2e_fresh_unowned",
    email="e2e-fresh-unowned@example.com",
    name="Fresh Practice Unowned",
    emptied=("practice_admins",),
    colleagues=("e2e-fresh-unowned-colleague@example.com",),
    unowned=True,
)
# A practice of one clinician for the specs that edit that clinician's own
# services (services.spec.ts, appointment-type-booking-window.spec.ts). Its own,
# because an owner whose practice has a colleague gets the practice's services
# instead, and other specs sign colleagues into the shared practice.
FRESH_SERVICES = SeededPractice(
    id="e2e-fresh-services",
    schema="practice_e2e_fresh_services",
    email="e2e-fresh-services@example.com",
    name="Fresh Practice Services",
    emptied=("availability_rules",),
)
# The worker's clinician (frontend/e2e/fixtures/auth.ts, workers: 1) owns the
# shared practice by address, so ownership cannot drift to whichever account a
# shard happens to sign in first.
SHARED_OWNER_EMAIL = "e2e-clinician-0@example.com"

SEEDED = (
    SECOND_PRACTICE,
    FRESH_YES,
    FRESH_NO,
    FRESH_MESSAGES,
    FRESH_FEED,
    FRESH_DOMAINS,
    FRESH_HOSTED,
    FRESH_RESERVED,
    FRESH_HOURS,
    FRESH_WEEK,
    FRESH_WHOSE_WEEK,
    FRESH_TWO_WEEK,
    FRESH_CONSENT,
    FRESH_RETENTION,
    FRESH_AWAY,
    FRESH_ADMINS,
    FRESH_COVERAGE,
    FRESH_TRANSFER,
    FRESH_SELF_BOOKING,
    FRESH_OVERVIEW,
    FRESH_CALENDARS,
    FRESH_MEMBERSHIP_ONE,
    FRESH_MEMBERSHIP_TWO,
    FRESH_MEMBERSHIP_GONE,
    FRESH_INVITES,
    FRESH_REFRESH,
    FRESH_PANELS,
    FRESH_HOLD,
    FRESH_MERGE,
    FRESH_UNOWNED,
    FRESH_SERVICES,
)

# Kept for anything that still reads the second practice by its old names.
SECOND_PRACTICE_ID = SECOND_PRACTICE.id
SECOND_PRACTICE_SCHEMA = SECOND_PRACTICE.schema
SECOND_PRACTICE_EMAIL = SECOND_PRACTICE.email


def _seed(practice: SeededPractice) -> bool:
    """Register *practice*, map its address onto it, allow the address.

    Returns False when the address already resolves somewhere else — the
    specs that use it would then run in the wrong practice and prove nothing.
    """
    from app.db import create_standalone_session
    from app.db.platform_models import (
        EmailTenantMappingRow,
        PlatformAllowedEmailRow,
        PortalPracticeSlugRow,
        PracticePortalSettingsRow,
        PracticeRow,
    )
    from app.utcnow import utc_now

    now = utc_now()
    session = create_standalone_session()
    try:
        if session.get(PracticeRow, practice.id) is None:
            session.add(
                PracticeRow(
                    id=practice.id,
                    name=practice.name,
                    schema_name=practice.schema,
                    tenant_id=practice.id,
                    owner_email="" if practice.unowned else practice.email,
                    owner_user_id=None,
                    product="pablo",
                    status="active",
                    is_active=True,
                    created_at=now,
                )
            )
            logger.info("registered practice %s", practice.id)

        for email in (practice.email, *practice.colleagues):
            existing = session.get(EmailTenantMappingRow, email)
            if existing is None:
                session.add(
                    EmailTenantMappingRow(
                        email=email,
                        tenant_id=practice.id,
                        practice_id=practice.id,
                        created_at=now,
                    )
                )
                logger.info("mapped %s onto %s", email, practice.id)
            elif existing.practice_id != practice.id:
                # Loud, because the alternative is a suite that silently proves
                # nothing: the isolation spec would sign both users into the same
                # practice and its "cannot reach" assertions would pass vacuously.
                logger.error(
                    "%s already resolves to %s, not %s -- the specs using it would "
                    "run in the wrong practice and pass without proving anything",
                    email,
                    existing.practice_id,
                    practice.id,
                )
                return False

            if session.get(PlatformAllowedEmailRow, email) is None:
                # Without this the address passes the sign-up gate and is then
                # refused on every API call, which is a confusing way to discover
                # the same fact.
                session.add(
                    PlatformAllowedEmailRow(
                        email=email,
                        practice_id=practice.id,
                        added_by="e2e-seed",
                        added_at=now,
                    )
                )

        if practice.slug is not None and session.get(PortalPracticeSlugRow, practice.slug) is None:
            session.add(
                PortalPracticeSlugRow(
                    slug=practice.slug,
                    practice_id=practice.id,
                    display_name=practice.name,
                    created_at=now,
                )
            )
            logger.info("gave %s the portal address %s", practice.id, practice.slug)

        if practice.unanswered:
            answered = session.get(PracticePortalSettingsRow, practice.id)
            if answered is not None:
                session.delete(answered)
                logger.info("cleared the portal answer of %s", practice.id)

        session.commit()
    finally:
        session.close()
    return True


def _own_shared_practice() -> bool:
    """Name the worker's clinician as the shared practice's owner, if it names nobody."""
    from app.db import DEFAULT_PRACTICE_ID, create_standalone_session
    from app.db.platform_models import PracticeRow

    session = create_standalone_session()
    try:
        practice = session.get(PracticeRow, DEFAULT_PRACTICE_ID)
        if practice is None:
            logger.error("the shared practice %s is not registered", DEFAULT_PRACTICE_ID)
            return False
        if not practice.owner_email.strip():
            practice.owner_email = SHARED_OWNER_EMAIL
            session.commit()
            logger.info("named %s owner of %s", SHARED_OWNER_EMAIL, DEFAULT_PRACTICE_ID)
    finally:
        session.close()
    return True


def main() -> int:
    from app.db import get_engine
    from app.db.provisioning import create_practice_schema

    if not _own_shared_practice():
        return 1
    for practice in SEEDED:
        if not _seed(practice):
            return 1
        # Commits on its own connection, so the rows above are committed
        # first: a consistency check that looks sees a matching pair rather
        # than a schema with no practice behind it. Reconciling, so safe to
        # call on every boot.
        create_practice_schema(get_engine(), practice.schema)
        if practice.emptied:
            _empty(practice)
        logger.info("practice %s ready: schema %s", practice.id, practice.schema)
    return 0


def _empty(practice: SeededPractice) -> None:
    """Empty the tables a spec leaves behind, and whatever hangs off them.

    After the schema exists, so the first bring-up finds the tables too. The
    cascade takes the rows of tables that reference these (a session, a
    note) along with them; a test practice has nothing worth keeping.
    """
    from app.db import create_standalone_session
    from sqlalchemy import text

    tables = ", ".join(f"{practice.schema}.{table}" for table in practice.emptied)
    session = create_standalone_session()
    try:
        session.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
        session.commit()
    finally:
        session.close()
    logger.info("emptied %s in %s", ", ".join(practice.emptied), practice.id)


if __name__ == "__main__":
    sys.exit(main())
