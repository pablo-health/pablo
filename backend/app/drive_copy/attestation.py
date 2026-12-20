# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""What an administrator confirms before Pablo copies the practice into their Drive.

Versioned so an audit row stays evidence of what was agreed to at the time:
add a new version for a copy change, never edit an existing one. The settings
screen reads the statement from the status endpoint, so the words beside the
checkbox and the words in the audit row come from this one table.
"""

from __future__ import annotations

CURRENT_ATTESTATION_VERSION = "v1"

ATTESTATION_STATEMENTS: dict[str, str] = {
    "v1": (
        "I confirm this Google Workspace account is covered by my practice\u2019s "
        "business associate agreement with Google."
    ),
}
