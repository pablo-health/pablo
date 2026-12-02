# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Reserved test-identity email shapes shared by the app and the pentest tooling.

Both prefixes live under the real ``pablo.health`` domain with an 8-hex
suffix, so a collision with any real account is statistically impossible
and visually obvious to auditors. Real signups matching either pattern
are rejected server-side; the bypass that honors them (``auth.service``)
is gated on ``reserved_identities_honoured`` below.

This module is deliberately stdlib-only. The pentest runner imports it
from a container that has none of the app's dependencies installed, and
the app imports it instead of reaching into ``app.jobs.pentest_*`` — the
product image must never need the pentest tooling (PABLO-8gna.24).
"""

import re
from typing import Protocol


class _Guards(Protocol):
    """The two settings that decide whether reserved addresses are honoured."""

    allow_reserved_test_identities: bool

    @property
    def is_prod_project(self) -> bool: ...


PENTEST_EMAIL_PREFIX = "pentestuser-"
PENTEST_EMAIL_DOMAIN = "pablo.health"
PENTEST_EMAIL_PATTERN = re.compile(
    rf"^{re.escape(PENTEST_EMAIL_PREFIX)}[0-9a-f]{{8}}@{re.escape(PENTEST_EMAIL_DOMAIN)}$"
)

E2E_EMAIL_PATTERN = re.compile(r"^e2etest-[0-9a-f]{8}@pablo\.health$")


def is_reserved_address(email: str) -> bool:
    """Whether *email* has the shape of a reserved pentest or e2e identity."""
    return bool(PENTEST_EMAIL_PATTERN.match(email) or E2E_EMAIL_PATTERN.match(email))


def reserved_identities_honoured(settings: _Guards) -> bool:
    """Whether this deployment honours the reserved addresses.

    They skip the sign-up allowlist and email verification, so two guards
    both have to pass. The deployment must ask for them
    (``ALLOW_RESERVED_TEST_IDENTITIES``, off by default): that is for one
    that runs the end-to-end or pentest suites and holds no real records.
    And it must not be a production project, whatever the setting says. The
    project name alone is not enough, because a self-hosted install holds
    real records in a project named whatever its owner chose.
    """
    return settings.allow_reserved_test_identities and not settings.is_prod_project
