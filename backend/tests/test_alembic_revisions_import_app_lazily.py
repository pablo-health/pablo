# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Guardrail: no Alembic revision imports ``app`` at module level.

A revision file is loaded in two ways. Running a migration goes through
``env.py``, which puts ``backend/`` on ``sys.path`` before any revision is
imported, so ``from app...`` resolves. Stamping a freshly provisioned schema at
head (``_stamp_alembic_at_head``) does not: it reads the whole script directory
to find the head, importing every revision file with only the process's own
``sys.path``. Where the engine is imported as ``backend.app``, a module-level
``from app...`` raises ``ModuleNotFoundError`` there, and every new practice
fails to provision while migrations still pass.

So an ``app`` import belongs inside ``upgrade()`` / ``downgrade()`` (with
``# noqa: PLC0415``), as every other revision already does it. This is a static
check: it parses each file and never imports one.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
_CHAINS = (_BACKEND / "alembic" / "versions", _BACKEND / "alembic_platform" / "versions")


def _imports_app(node: ast.stmt) -> bool:
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        return node.level == 0 and (module == "app" or module.startswith("app."))
    if isinstance(node, ast.Import):
        return any(a.name == "app" or a.name.startswith("app.") for a in node.names)
    return False


def _is_type_checking_block(node: ast.stmt) -> bool:
    test = node.test if isinstance(node, ast.If) else None
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def module_level_app_imports(source: str) -> list[int]:
    """Line numbers of ``app`` imports that run when the module is imported.

    Walks every statement that executes at import time: the module body and the
    bodies of top-level ``if`` / ``try`` / ``with`` blocks, but not function or
    class bodies, and not ``if TYPE_CHECKING:`` blocks.
    """
    lines: list[int] = []
    stack: list[ast.stmt] = list(ast.parse(source).body)
    while stack:
        node = stack.pop()
        if _imports_app(node):
            lines.append(node.lineno)
        elif isinstance(node, ast.If) and not _is_type_checking_block(node):
            stack.extend(node.body + node.orelse)
        elif isinstance(node, ast.Try):
            stack.extend(node.body + node.orelse + node.finalbody)
            for handler in node.handlers:
                stack.extend(handler.body)
        elif isinstance(node, ast.With):
            stack.extend(node.body)
    return sorted(lines)


def _revision_files() -> list[Path]:
    return sorted(p for chain in _CHAINS for p in chain.glob("*.py"))


def test_both_chains_have_revisions() -> None:
    # Keeps the parametrize below from passing on a mistyped directory.
    for chain in _CHAINS:
        assert any(chain.glob("*.py")), f"no revisions found under {chain}"


@pytest.mark.parametrize("path", _revision_files(), ids=lambda p: p.name)
def test_revision_imports_app_lazily(path: Path) -> None:
    lines = module_level_app_imports(path.read_text())
    assert not lines, (
        f"{path.name} imports app at module level (line {', '.join(map(str, lines))}). "
        "Move the import into upgrade()/downgrade(): stamping a new schema at head "
        "loads every revision without env.py, so app is not on sys.path there."
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from app.db import x\n", [1]),
        ("import app.db\n", [1]),
        ("try:\n    from app.db import x\nexcept ImportError:\n    pass\n", [2]),
        ("if True:\n    from app import y\n", [2]),
        ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from app.db import x\n", []),
        ("def upgrade():\n    from app.db import x\n", []),
        ("from .app import x\n", []),
        ("from application import x\n", []),
    ],
)
def test_the_check_reads_import_time_statements_only(source: str, expected: list[int]) -> None:
    assert module_level_app_imports(source) == expected
