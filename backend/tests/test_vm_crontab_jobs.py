# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every job the operations guide's job table lists is scheduled in the VM crontab."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OPERATIONS = REPO_ROOT / "docs" / "self-hosting" / "operations.md"
CRONTAB = REPO_ROOT / "deploy" / "vm" / "crontab"


def _documented_jobs() -> set[str]:
    section = OPERATIONS.read_text().split("## Scheduled jobs", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `(\w+)`", section, re.M))


def _scheduled_jobs() -> set[str]:
    return set(re.findall(r"^[^#\n].*\bpablo-job (\w+)", CRONTAB.read_text(), re.M))


def test_operations_guide_lists_jobs() -> None:
    assert "hard_purge_cron" in _documented_jobs()


def test_every_documented_job_is_in_the_crontab() -> None:
    missing = _documented_jobs() - _scheduled_jobs()
    assert not missing, f"in operations.md's job table, not in deploy/vm/crontab: {sorted(missing)}"
