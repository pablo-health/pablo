# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Every route that takes a path parameter is accounted for, one clinician against another.

A practice can have more than one clinician. The risk this guards is clinician B
reaching clinician A's client by putting A's id in a path. The routes come from
the app: each path operation with any parameter in its path, whatever its name.
Each one is in ``ROUTES`` (``tests/id_route_table.py``) as a ``Case``, the
Postgres test where B asks for A's resource and gets the answer an unknown id
gets with nothing changed, as an ``Exempt`` with its reason, or as a ``Pending``
with the bead that adds its case. A new id route with none of them fails here,
before it ships.

Some routes pass by rule, because a dependency they carry already decides who
may call them, and no clinician of the practice is the caller the case would
test:

* platform staff (``require_admin``) and the practice's admins
  (``require_practice_admin``), who act across the practice by design;
* a client acting as themself (``get_patient_context``); one client against
  another is ``tests_integration/api/test_cross_patient_portal_routes.py``;
* intentionally public routes (``truly_public``) and service accounts.

Sibling to ``test_route_mfa_guardrails.py``: that one asks whether a route
declares who may call it, this one whether a test shows a colleague cannot use
it on someone else's client.
"""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

# conftest.py mocks the DB engine and session factory before any app code is
# imported, so this import does not need a live Postgres.
from app.auth.patient_context import get_patient_context
from app.auth.route_security import truly_public
from app.auth.service import (
    require_admin,
    require_cloud_tasks_invoker,
    require_mfa,
    require_pentest_runner,
)
from app.main import app
from app.route_introspection import iter_api_routes
from app.routes.users import require_practice_admin
from fastapi import APIRouter, Depends, FastAPI

from tests.dependency_tree import has_dependency
from tests.id_route_table import ROUTES, Case, Exempt, Pending

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.routing import APIRoute

_INTEGRATION = Path(__file__).parent.parent / "tests_integration"
_PATH_PARAM = re.compile(r"\{[^}]+\}")

#: A route carrying any of these is decided by it (see the module docstring).
BY_RULE: tuple[Callable[..., Any], ...] = (
    require_admin,
    require_practice_admin,
    get_patient_context,
    truly_public,
    require_pentest_runner,
    require_cloud_tasks_invoker,
)


def _param_routes(application: FastAPI) -> dict[str, APIRoute]:
    """``"METHOD /path"`` for every path operation with a parameter in its path."""
    found: dict[str, APIRoute] = {}
    for path, route in iter_api_routes(application):
        if not _PATH_PARAM.search(path):
            continue
        for method in sorted(route.methods or ()):
            if method != "HEAD":
                found[f"{method} {path}"] = route
    return found


def _by_rule(route: APIRoute) -> bool:
    return has_dependency(route.dependant, BY_RULE)


def _unaccounted(routes: dict[str, APIRoute]) -> list[str]:
    return sorted(key for key, route in routes.items() if key not in ROUTES and not _by_rule(route))


@cache
def _app_routes() -> dict[str, APIRoute]:
    return _param_routes(app)


@cache
def _test_names(module: str) -> frozenset[str]:
    """``function`` and ``Class::method`` for each test defined in ``module``."""
    tree = ast.parse((_INTEGRATION / module).read_text())
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            names.update(
                f"{node.name}::{item.name}"
                for item in node.body
                if isinstance(item, ast.FunctionDef)
            )
    return frozenset(names)


def test_the_id_routes_are_found() -> None:
    """A walk that found nothing would pass every check below."""
    routes = _app_routes()
    assert len(routes) > 200
    assert "GET /api/notes/{note_id}" in routes
    assert "GET /api/patients/{patient_id}" in routes


def test_every_id_route_has_a_case_an_exemption_or_a_bead() -> None:
    assert _unaccounted(_app_routes()) == []


def test_every_table_entry_is_a_mounted_route_a_clinician_reaches() -> None:
    """A removed or renamed route takes its entry with it, and no by-rule route is listed."""
    routes = _app_routes()
    assert sorted(set(ROUTES) - set(routes)) == []
    assert [key for key in ROUTES if _by_rule(routes[key])] == []


def _static_segments(key: str) -> list[str]:
    """``"GET /api/notes/{note_id}/signing"`` -> ``["/notes", "/signing"]``."""
    path = key.partition(" ")[2]
    return [f"/{part}" for part in path.split("/") if part and part != "api" and "{" not in part]


def test_every_case_names_an_integration_test_that_exists() -> None:
    missing = []
    for key, entry in ROUTES.items():
        if isinstance(entry, Case):
            module, _, name = entry.test.partition("::")
            if not (_INTEGRATION / module).is_file() or name not in _test_names(module):
                missing.append(f"{key} -> {entry.test}")
    assert missing == []


def test_every_case_cites_a_module_that_spells_its_route() -> None:
    """A Case copied onto the wrong route fails here, as a missing test does above.

    Each static segment of the route's path must appear in the cited module's
    source. It does not prove the test calls the route; it catches a miscitation.
    """
    miscited = []
    for key, entry in ROUTES.items():
        if isinstance(entry, Case):
            source = (_INTEGRATION / entry.test.partition("::")[0]).read_text()
            absent = [seg for seg in _static_segments(key) if seg not in source]
            if absent:
                miscited.append(f"{key} -> {entry.test} lacks {absent}")
    assert miscited == []


def test_every_exemption_gives_a_reason() -> None:
    short = [k for k, e in ROUTES.items() if isinstance(e, Exempt) and len(e.reason) < 40]
    assert short == []


def test_every_pending_route_names_its_bead() -> None:
    beads = {e.bead for e in ROUTES.values() if isinstance(e, Pending)}
    assert all(re.fullmatch(r"PABLO-[0-9a-z]+(\.[0-9]+)*", b) for b in beads), beads


def test_a_new_id_route_with_no_case_fails() -> None:
    planted = APIRouter(prefix="/api/planted")

    @planted.get("/{thing_id}", dependencies=[Depends(require_mfa)])
    def read_thing(thing_id: str) -> dict[str, str]:
        return {"id": thing_id}

    @planted.delete("/{thing_id}", dependencies=[Depends(require_practice_admin)])
    def delete_thing(thing_id: str) -> None:
        return None

    @planted.get("")
    def list_things() -> list[str]:
        return []

    fresh = FastAPI()
    fresh.include_router(planted)

    assert _unaccounted(_param_routes(fresh)) == ["GET /api/planted/{thing_id}"]
