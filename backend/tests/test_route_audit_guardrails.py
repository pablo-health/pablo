# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Guardrail tests: route handlers must declare and call AuditService.

These enforce CLAUDE.md guardrail #1 (PHI access without an audit entry is a
HIPAA § 164.312(b) gap) in CI, so regressions don't require a human reviewer
to spot them.

The actual checks live in ``backend/scripts/check_route_audit.py`` — a
pure-stdlib AST script with no app/DB/network dependency — so the exact same
logic runs in CI (here), in a git pre-commit hook, and in a Claude Code
PostToolUse hook fired when a route file is edited. This test is a thin
delegator so the script and the CI gate can never drift.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_route_audit.py"
_spec = importlib.util.spec_from_file_location("check_route_audit", _SCRIPT)
assert _spec is not None
assert _spec.loader is not None
guardrail = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guardrail)

_ALL_ROUTE_FILES = guardrail._route_files(None)


def test_no_underscore_prefixed_audit_or_http_request_params() -> None:
    violations = guardrail.underscore_param_violations(_ALL_ROUTE_FILES)
    assert not violations, (
        "Underscore-prefixed `_audit` / `_http_request` parameters in a route handler "
        "tell Python and every linter the value is intentionally unused — a silent "
        "bypass of guardrail #1. Rename to `audit` / `http_request` and call them, "
        "or remove the parameter entirely.\n\n" + "\n".join(violations)
    )


def test_routes_injecting_audit_service_must_call_it() -> None:
    violations = guardrail.injected_but_uncalled_violations(_ALL_ROUTE_FILES)
    assert not violations, (
        "Route handlers that inject AuditService must call it — otherwise the "
        "injection is dead weight and the PHI access is unaudited.\n\n" + "\n".join(violations)
    )


def test_every_route_audits_or_is_classified() -> None:
    """Fail-closed: every handler must inject+call the tenant AuditService, OR be
    a reviewed PHI-marker exemption, OR be an explicit non-PHI classification.
    An unrecognized route is a violation, not a silent pass."""
    violations = guardrail.fail_closed_audit_violations(_ALL_ROUTE_FILES)
    assert not violations, (
        "Every route handler must audit PHI access or be explicitly classified "
        "non-PHI. Inject `audit: AuditService` and log the access, or add "
        "(method, mounted_path) to AUDIT_EXEMPT_NON_PHI_ROUTES with a reason. A "
        "PHI-marker path may only go in the reviewed AUDIT_EXEMPT_PHI_ROUTES list. "
        "The platform PlatformAuditService does NOT satisfy this — PHI must hit the "
        "tenant AuditService.\n\n" + "\n".join(violations)
    )


def test_no_phi_marker_path_is_lazily_exempted() -> None:
    """Backstop: a PHI-marker path may never appear in AUDIT_EXEMPT_NON_PHI_ROUTES.
    Such a path must be audited, or — if genuinely metadata-only — go in the
    heavily-reviewed AUDIT_EXEMPT_PHI_ROUTES list instead."""
    violations = guardrail._exempt_config_violations()
    assert not violations, (
        "A PHI-marker path was lazily exempted in AUDIT_EXEMPT_NON_PHI_ROUTES.\n\n"
        + "\n".join(violations)
    )


def test_full_scan_is_clean() -> None:
    """End-to-end: the whole route surface passes every rule today."""
    assert not guardrail.find_violations(None)


def test_a_scan_keeps_no_parsed_modules_once_it_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app imports this check, so a scan's memo must not outlive the call."""
    route = tmp_path / "r.py"
    route.write_text('router = APIRouter()\n\n@router.get("/x")\ndef h(): ...\n')
    seen: list[object] = []
    real = guardrail._router_prefixes

    def spy(tree: object, consts: dict[str, str]) -> object:
        seen.append(guardrail._SCAN_MEMO.get())
        return real(tree, consts)

    monkeypatch.setattr(guardrail, "_router_prefixes", spy)
    guardrail.unreadable_path_violations([route])
    assert seen
    assert all(seen)
    assert guardrail._SCAN_MEMO.get() is None


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_a_router_outside_app_routes_is_seen() -> None:
    medications = guardrail.ROUTE_ROOTS[0] / "medications" / "router.py"
    assert medications in _ALL_ROUTE_FILES
    paths = {path for path, *_ in guardrail._iter_route_handlers([medications])}
    assert "/api/patients/{patient_id}/medications" in paths


def test_constant_and_f_string_paths_are_resolved(tmp_path: Path) -> None:
    _write(tmp_path / "paths.py", 'SHARED = "/shared"\n')
    route = _write(
        tmp_path / "routes.py",
        "from fastapi import APIRouter\n"
        "from .paths import SHARED as OTHER\n"
        'BASE = "/api/things"\n'
        "_ONE = '/{thing_id}'\n"
        "router = APIRouter(prefix=BASE)\n"
        "@router.get(_ONE)\n"
        "def a(): ...\n"
        '@router.put(f"{_ONE}/parts/{{part_id}}")\n'
        "def b(): ...\n"
        '@router.post(_ONE + "/sign")\n'
        "def c(): ...\n"
        "@router.delete(path=OTHER)\n"
        "def d(): ...\n",
    )
    found = {(method, path) for path, method, *_ in guardrail._iter_route_handlers([route])}
    assert found == {
        ("get", "/api/things/{thing_id}"),
        ("put", "/api/things/{thing_id}/parts/{part_id}"),
        ("post", "/api/things/{thing_id}/sign"),
        ("delete", "/api/things/shared"),
    }
    assert not guardrail.unreadable_path_violations([route])


def test_a_path_it_cannot_read_fails(tmp_path: Path) -> None:
    route = _write(
        tmp_path / "routes.py",
        "from fastapi import APIRouter\n"
        "from elsewhere import PATH\n"
        'KNOWN = "/known"\n'
        "router = APIRouter()\n"
        "other_router = APIRouter(prefix=make_prefix())\n"
        "@router.get(PATH)\n"
        "def imported_from_outside(): ...\n"
        '@router.get(f"/api/{KNOWN!r}")\n'
        "def converted(): ...\n"
        '@other_router.get("/x")\n'
        "def bad_prefix(): ...\n"
        "@router.get()\n"
        "def no_path(): ...\n",
    )
    violations = guardrail.unreadable_path_violations([route])
    assert [v.split(" ", 1)[0] for v in violations] == [
        "routes.py::imported_from_outside",
        "routes.py::converted",
        "routes.py::bad_prefix",
        "routes.py::no_path",
    ]
    assert not guardrail._iter_route_handlers([route])


def test_the_gate_fails_on_a_path_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guardrail, "ROUTE_ROOTS", (tmp_path,))
    route = _write(
        tmp_path / "routes.py",
        "from fastapi import APIRouter\nrouter = APIRouter()\n@router.get(make())\ndef h(): ...\n",
    )
    assert any("can't read" in v for v in guardrail.find_violations([route]))
    assert guardrail.main([str(route)]) == 1


def test_every_group_notes_route_is_held_to_its_audit_call(tmp_path: Path) -> None:
    """Each group-notes path is built from a constant; with its audit calls gone,
    every one of its handlers must fail."""
    source = (guardrail.ROUTE_ROOTS[0] / "routes" / "group_notes.py").read_text()
    route = _write(tmp_path / "group_notes.py", source.replace("audit.", "not_audit."))
    failing = {v.split(" ", 1)[0] for v in guardrail.injected_but_uncalled_violations([route])}
    assert failing == {
        "group_notes.py::get_group_notes_view",
        "group_notes.py::save_group_summary",
        "group_notes.py::save_member_note",
        "group_notes.py::resolve_member_name",
        "group_notes.py::sign_group_notes",
    }
