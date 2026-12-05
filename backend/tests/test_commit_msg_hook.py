# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The committed commit-msg hook refuses what the public-content check refuses.

Each test builds a throwaway repository with the same layout as this one (the
hook under ``.beads/hooks``, the checker under ``backend/scripts``), points
``core.hooksPath`` at ``.beads/hooks`` the way a seat checkout does, and makes
a real commit. Forbidden strings are assembled from fragments, as in the
checker, so this file does not trip the check it tests.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_HOOK = _REPO / ".beads" / "hooks" / "commit-msg"
_CHECKER = _REPO / "backend" / "scripts" / "check_public_content.py"

_ASSISTANT = "Cla" + "ude"
_TRAILER = "Co-Authored-By: " + _ASSISTANT + " Opus <x@example.com>"
_FOOTER = "Generated with [" + _ASSISTANT + " Code](https://example.com)"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # S603/S607: fixed argv written in this file, run in a temp directory.
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".beads" / "hooks").mkdir(parents=True)
    (tmp_path / "backend" / "scripts").mkdir(parents=True)
    shutil.copy2(_HOOK, tmp_path / ".beads" / "hooks" / "commit-msg")
    shutil.copy2(_CHECKER, tmp_path / "backend" / "scripts" / "check_public_content.py")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _git(tmp_path, "config", "core.hooksPath", ".beads/hooks")
    (tmp_path / "f.txt").write_text("x\n")
    _git(tmp_path, "add", "f.txt")
    return tmp_path


def _commit(repo: Path, message: str) -> subprocess.CompletedProcess[str]:
    return _git(repo, "commit", "-q", "-m", message)


@pytest.mark.parametrize("line", [_TRAILER, _FOOTER])
def test_attribution_is_refused(repo: Path, line: str) -> None:
    result = _commit(repo, f"fix: a thing\n\n{line}\n")
    assert result.returncode != 0
    assert "AI attribution" in result.stderr
    assert _git(repo, "rev-parse", "--verify", "-q", "HEAD").returncode != 0


def test_clean_message_commits(repo: Path) -> None:
    result = _commit(repo, "fix: a thing\n\nSeat: Lulu\n")
    assert result.returncode == 0, result.stderr
    assert _git(repo, "rev-parse", "--verify", "-q", "HEAD").returncode == 0
