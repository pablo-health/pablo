# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Static guardrail: PHI-touching API routes must declare and call AuditService.

PHI access without an audit entry is a HIPAA § 164.312(b) gap. This is a
pure-stdlib AST check — no app import, no DB, no network — so it runs fast and
deterministically anywhere: CI (via ``test_route_audit_guardrails.py``, which
delegates here), a git pre-commit hook, or a Claude Code PostToolUse hook fired
when a route file is edited.

Rules 1-4 are enforced against the *mounted* path (router prefix + decorator
arg) so prefixed routers (``APIRouter(prefix="/api/patients")``) are not blind
spots; rule 5 covers every function under ``app/``:

  1. No route handler may use an underscore-prefixed ``_audit`` /
     ``_http_request`` parameter — that silences every linter and is a silent
     audit bypass.
  2. A handler that injects the tenant ``audit: AuditService`` must actually
     call ``audit.*`` — otherwise the injection is dead weight and the access
     is unaudited.
  3. **Fail-closed.** EVERY ``@router`` handler must either inject+call the
     tenant ``AuditService`` OR be explicitly classified non-PHI in
     ``AUDIT_EXEMPT_NON_PHI_ROUTES`` with a one-line reason. A route at an
     unrecognized path is NOT assumed safe — silence is a violation, not a
     pass. (Marker matching is kept as rule 4's backstop, not the gate.)
  4. A handler whose mounted path matches a PHI marker must inject the tenant
     ``AuditService`` and may NEVER be lazily exempted: it can only appear in
     the small, heavily-reviewed ``AUDIT_EXEMPT_PHI_ROUTES`` list, never in
     ``AUDIT_EXEMPT_NON_PHI_ROUTES``. The engine treats a marker-matching entry
     in the non-PHI list as a hard config error, so a lazy exemption cannot be
     used to dodge a PHI surface.
  5. No parameter whose name starts with ``_`` may be a ``Depends(...)`` /
     ``Security(...)`` dependency (default, ``Annotated`` metadata, or a type
     alias for such an ``Annotated``, defined in the module or imported from
     another one under ``app/``). Run a side-effect dependency from ``dependencies=[Depends(f)]`` instead. Sites
     older than the rule sit in ``underscore_depends_baseline.txt``, which can
     only shrink.

Note on the two ``*AuditService`` types: only the *tenant* ``AuditService``
(writes per-tenant ``audit_logs``, the HIPAA § 164.312(b) record) satisfies
this check. ``PlatformAuditService`` (the PHI-free cross-tenant ops stream) is
deliberately NOT accepted — a PHI route that wired the platform sink instead of
the tenant sink would otherwise pass while writing to the wrong, PHI-free log.

Run: ``python backend/scripts/check_route_audit.py`` (exits 1 with the list of
violations, 0 if clean). Optional args are file paths; any that are not under
``app/`` or ``saas/`` are ignored, so it is safe to pass an edited file straight
through from a hook. A route whose path it can't read (anything but a literal,
a module-level string constant, or an f-string or ``+`` of those) fails.
"""

from __future__ import annotations

import ast
import functools
import re
import runpy
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

_BACKEND = Path(__file__).resolve().parent.parent

# Every module under app/ and saas/ is scanned, so a router built in its own
# package (app/medications/, say) is seen wherever it lives. Only the roots
# that exist are used, so the identical engine runs in both repos.
ROUTE_ROOTS: tuple[Path, ...] = tuple(
    d for d in (_BACKEND / "app", _BACKEND / "saas") if d.is_dir()
)

# Path substrings that signal a route touches PHI or PHI-adjacent data.
# Extend this list whenever a new PHI surface is added.
PHI_PATH_MARKERS: tuple[str, ...] = (
    "/patients",
    "/sessions",
    "/appointments",
    "/transcript",
    "/audio",
    "/soap",
    "/notes",
    "/resolve-client",
    "/import-clients",
    "/claims",
    "/patient/chat",
    "/patient/messages",
    "/message-threads",
    # Refill requests, both surfaces: a request names a medication, and the
    # patient's list names every medication they take. Matches
    # /api/patient/refills and /api/refill-requests.
    "/refill",
    # The patient's own intake surface: the form carries their name, their
    # date of birth, why they came and how they have been feeling. Marked
    # PHI so a route added here cannot be classified as ordinary metadata —
    # the only exemptions it admits are the reviewed ones below.
    "/patient/intake",
    # The patient's own document surface. What somebody sends their practice
    # is chart content whatever it turns out to be — an insurance card, a
    # letter from a prior provider — and the routes hand back signed URLs to
    # the files themselves. Marked for the same reason as the line above.
    "/patient/documents",
    # The client's own homework: what their clinician asked them to work on,
    # and the note they leave when they finish it.
    "/patient/homework",
    # Who is waiting for a time with the clinician, and what they want.
    "/waitlist",
    # A client's medications, scored outcome measures and diagnostic
    # assessments, read and written by id outside the /patients prefix.
    "/medications",
    "/outcome-measures",
    "/diagnostic-assessments",
)

FORBIDDEN_UNDERSCORE_PARAMS: frozenset[str] = frozenset({"_audit", "_http_request"})

HTTP_METHODS: frozenset[str] = frozenset({"get", "post", "patch", "put", "delete"})
# Text a route decorator can't be written without: most modules lack it, and
# skipping them unparsed is most of a scan's speed.
_ROUTE_DECORATOR = re.compile(rf"@[\s\\]*\w+[\s\\]*\.[\s\\]*(?:{'|'.join(HTTP_METHODS)})\b")

# The two exemption tables, each entry with its reason. Loaded by path so this
# script works however it is imported (run directly, by file, or as a package).
_TABLES = runpy.run_path(str(Path(__file__).with_name("route_audit_exemptions.py")))
AUDIT_EXEMPT_PHI_ROUTES: frozenset[tuple[str, str]] = _TABLES["AUDIT_EXEMPT_PHI_ROUTES"]
AUDIT_EXEMPT_NON_PHI_ROUTES: frozenset[tuple[str, str]] = _TABLES["AUDIT_EXEMPT_NON_PHI_ROUTES"]


def _string_value(node: ast.expr | None, consts: dict[str, str]) -> str | None:
    """The string ``node`` always evaluates to, or ``None`` if it can't be read.

    Reads a literal, a name in ``consts``, an f-string or ``+`` made of those.
    """
    parts: list[ast.expr | None]
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        return consts.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [node.left, node.right]
    elif isinstance(node, ast.JoinedStr):
        parts = [_plain_field(value) for value in node.values]
    else:
        return None
    values = [_string_value(part, consts) for part in parts]
    return None if None in values else "".join(v for v in values if v is not None)


def _plain_field(node: ast.expr) -> ast.expr | None:
    """An f-string piece, unwrapped; ``None`` for a ``{x!r}`` or ``{x:>8}`` field."""
    if not isinstance(node, ast.FormattedValue):
        return node
    if node.conversion != -1 or node.format_spec is not None:
        return None
    return node.value


def _local_string_consts(tree: ast.Module, consts: dict[str, str]) -> dict[str, str]:
    """``consts`` plus every top-level ``NAME = <string>`` this module binds, in order."""
    out = dict(consts)
    for node in tree.body:
        if alias := _alias_target(node):
            name, value = alias[0], _string_value(alias[1], out)
            if value is not None:
                out[name] = value
            else:
                out.pop(name, None)
    return out


def _module_string_consts(py_file: Path, tree: ast.Module) -> dict[str, str]:
    """String constants usable in ``py_file``: its own, plus those it imports by
    name from another module under a route root (one hop)."""
    imported: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        source = next(
            (s for root in ROUTE_ROOTS if (s := _resolve_import(py_file, node, root))), None
        )
        if source is None:
            continue
        theirs = _own_string_consts(source.read_text())
        imported.update(
            {a.asname or a.name: theirs[a.name] for a in node.names if a.name in theirs}
        )
    return _local_string_consts(tree, imported)


def _router_prefixes(tree: ast.Module, consts: dict[str, str]) -> dict[str, str | None]:
    """Map each ``X = APIRouter(prefix=...)`` variable to its prefix (``None`` if
    the prefix can't be read).

    Route files use two styles: some put the full path in the decorator
    (``@router.get("/api/sessions")``), others use a router prefix plus a
    relative path (``APIRouter(prefix="/api/patients")`` + ``@router.get("")``).
    Resolving the prefix lets PHI-marker matching see the *mounted* path in
    both styles — without it, every prefixed router is invisible to the check.
    """
    prefixes: dict[str, str | None] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        func = node.value.func
        is_router_ctor = (isinstance(func, ast.Name) and func.id == "APIRouter") or (
            isinstance(func, ast.Attribute) and func.attr == "APIRouter"
        )
        if not is_router_ctor:
            continue
        prefix: str | None = ""
        for kw in node.value.keywords:
            if kw.arg == "prefix":
                prefix = _string_value(kw.value, consts)
        for target in node.targets:
            if isinstance(target, ast.Name):
                prefixes[target.id] = prefix
    return prefixes


def _decorator_path(dec: ast.Call, consts: dict[str, str]) -> str | None:
    if dec.args:
        return _string_value(dec.args[0], consts)
    path_kw = next((kw.value for kw in dec.keywords if kw.arg == "path"), None)
    return _string_value(path_kw, consts)


_Handler = ast.FunctionDef | ast.AsyncFunctionDef

# One scan reads each module many times; the memo lives only for that scan,
# since the app imports this module and should not keep every tree.
_SCAN_MEMO: ContextVar[dict[tuple[str, str], Any] | None] = ContextVar("_SCAN_MEMO", default=None)


def _one_scan[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run ``fn`` inside a scan, sharing the caller's if there is one."""

    @functools.wraps(fn)
    def scanned(*args: P.args, **kwargs: P.kwargs) -> R:
        if _SCAN_MEMO.get() is not None:
            return fn(*args, **kwargs)
        token = _SCAN_MEMO.set({})
        try:
            return fn(*args, **kwargs)
        finally:
            _SCAN_MEMO.reset(token)

    return scanned


def _per_scan[R](fn: Callable[[str], R]) -> Callable[[str], R]:
    """Memoize ``fn(source)`` for the current scan."""

    @functools.wraps(fn)
    def memoized(source: str) -> R:
        memo = _SCAN_MEMO.get()
        if memo is None:
            return fn(source)
        key = (fn.__name__, source)
        if key not in memo:
            memo[key] = fn(source)
        result: R = memo[key]
        return result

    return memoized


@_per_scan
def _parse(source: str) -> ast.Module:
    return ast.parse(source)


@_per_scan
def _own_string_consts(source: str) -> dict[str, str]:
    """``_local_string_consts`` of a module with nothing imported. Shared: don't mutate."""
    return _local_string_consts(ast.parse(source), {})


@_per_scan
def _route_decorators(source: str) -> tuple[tuple[_Handler, ast.Call, str, str], ...]:
    """``(function, decorator, router name, method)`` for every ``@<router>.<method>(...)``."""
    if not _ROUTE_DECORATOR.search(source):
        return ()
    tree = ast.parse(source)
    routers = _router_prefixes(tree, {})
    found: list[tuple[_Handler, ast.Call, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                continue
            if not isinstance(dec.func.value, ast.Name):
                continue
            router_name = dec.func.value.id
            # A decorator receiver counts as a router if it was assigned an
            # APIRouter in this file (robust to any variable name across the
            # SaaS overlay's many routers), with a name-convention fallback
            # for routers imported from elsewhere.
            if (
                router_name not in routers
                and router_name != "router"
                and not router_name.endswith("_router")
            ):
                continue
            if dec.func.attr in HTTP_METHODS:
                found.append((node, dec, router_name, dec.func.attr))
    return tuple(found)


def _iter_all_route_handlers(
    files: list[Path],
) -> list[tuple[str | None, str, _Handler, Path]]:
    """Return (mounted_path, method, function_node, file) for every
    ``@router.<method>`` handler in ``files``; the path is ``None`` when the
    prefix or the decorator's path can't be read statically."""
    handlers: list[tuple[str | None, str, _Handler, Path]] = []
    for py_file in files:
        source = py_file.read_text()
        found = _route_decorators(source)
        if not found:
            continue
        tree = _parse(source)
        consts = _module_string_consts(py_file, tree)
        prefixes = _router_prefixes(tree, consts)
        for node, dec, router_name, method in found:
            prefix = prefixes.get(router_name, "")
            path = _decorator_path(dec, consts)
            full_path = None if prefix is None or path is None else prefix + path
            handlers.append((full_path, method, node, py_file))
    return handlers


def _iter_route_handlers(
    files: list[Path],
) -> list[tuple[str, str, ast.FunctionDef | ast.AsyncFunctionDef, Path]]:
    """The handlers whose mounted path is known; the rest fail ``unreadable_path_violations``."""
    return [
        (path, method, func, py_file)
        for path, method, func, py_file in _iter_all_route_handlers(files)
        if path is not None
    ]


@_one_scan
def unreadable_path_violations(files: list[Path]) -> list[str]:
    """Fail-closed: a route whose path this check can't read is never skipped."""
    return [
        f"{py_file.name}::{func.name} ({method.upper()}) has a path this check can't "
        f"read. Use a string literal, a module-level string constant, or an f-string "
        f"made of those"
        for path, method, func, py_file in _iter_all_route_handlers(files)
        if path is None
    ]


def _param_names(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    return [arg.arg for arg in (*func.args.args, *func.args.kwonlyargs)]


def _param_annotations(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    return {
        arg.arg: ast.unparse(arg.annotation)
        for arg in (*func.args.args, *func.args.kwonlyargs)
        if arg.annotation is not None
    }


def _injects_tenant_audit(annotations: dict[str, str]) -> bool:
    """True if any parameter is annotated with the *tenant* ``AuditService``.

    The platform sink (``PlatformAuditService``) contains ``AuditService`` as a
    substring but writes the PHI-free cross-tenant ops log, not the per-tenant
    HIPAA ``audit_logs`` — so it must NOT satisfy the PHI check. Match each
    annotation individually so a handler that injects both services still
    counts on its tenant-``AuditService`` parameter.
    """
    return any(
        "AuditService" in ann and "PlatformAuditService" not in ann for ann in annotations.values()
    )


def _calls_audit(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True if the function body contains any ``audit.<attr>(...)`` call."""
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "audit"
        ):
            return True
    return False


def _is_route_file(p: Path) -> bool:
    rp = p.resolve()
    if rp.suffix != ".py" or rp.name == "__init__.py" or "__pycache__" in rp.parts:
        return False
    return any(root in rp.parents for root in ROUTE_ROOTS)


def _route_files(paths: list[Path] | None) -> list[Path]:
    """Resolve which route files to scan. ``None`` → every ``*.py`` under the
    detected route roots. Otherwise keep only inputs that live under a route
    root (so a hook can pass an arbitrary edited file and we no-op on non-route
    edits)."""
    if paths is None:
        found: set[Path] = set()
        for root in ROUTE_ROOTS:
            found.update(
                p
                for p in root.rglob("*.py")
                if p.name != "__init__.py" and "__pycache__" not in p.parts
            )
        return sorted(found)
    return [p.resolve() for p in paths if _is_route_file(p)]


@_one_scan
def underscore_param_violations(files: list[Path]) -> list[str]:
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        for name in _param_names(func):
            if name in FORBIDDEN_UNDERSCORE_PARAMS:
                out.append(
                    f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                    f"declares forbidden parameter `{name}` (underscore silences linters)"
                )
    return out


# Rule 5 (PABLO-8gna.19): no underscore-named dependency parameter anywhere
# under app/. ``_: None = Depends(f)`` / ``_ctx: TenantContext = Depends(...)``
# is the shape rule 1 bans for ``_audit``: it tells every linter the value is
# unused, so it reads as dead and invites deletion or quiet reuse. A dependency
# run only for its side effect belongs in ``dependencies=[Depends(f)]`` on the
# route decorator, or on the ``APIRouter`` when every route needs it (see
# routes/tasks.py). A value the body does read gets a real name.
#
# The sites that predate the rule are grandfathered in a committed baseline,
# one ``path:function:param`` per line. The baseline can only shrink: a new
# site fails, and so does a line naming a site that no longer exists.
APP_ROOT = _BACKEND / "app"
UNDERSCORE_DEPENDS_BASELINE = _BACKEND / "scripts" / "underscore_depends_baseline.txt"
_DEPENDS_CALLS: frozenset[str] = frozenset({"Depends", "Security"})


def _is_depends_call(node: ast.expr | None) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name in _DEPENDS_CALLS


def _annotated_depends(annotation: ast.expr | None) -> bool:
    """True for ``Annotated[T, Depends(f)]`` (or ``Security``) in any metadata slot."""
    if not isinstance(annotation, ast.Subscript):
        return False
    base = annotation.value
    base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
    if base_name != "Annotated" or not isinstance(annotation.slice, ast.Tuple):
        return False
    return any(_is_depends_call(meta) for meta in annotation.slice.elts[1:])


def _depends_defaults(func: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, ast.expr | None]:
    """Map every parameter name to its default expression (``None`` if it has none)."""
    args = func.args
    positional = [*args.posonlyargs, *args.args]
    pos_defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults))
    pos_defaults.extend(args.defaults)
    out = {arg.arg: default for arg, default in zip(positional, pos_defaults, strict=True)}
    out.update(
        {arg.arg: default for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)}
    )
    return out


def _alias_target(node: ast.stmt) -> tuple[str, ast.expr] | None:
    """``(name, value)`` for a module-level type alias: ``X = ...``,
    ``X: TypeAlias = ...`` or ``type X = ...``."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return target.id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
        return node.target.id, node.value
    if isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
        return node.name.id, node.value
    return None


def _local_depends_aliases(tree: ast.Module) -> set[str]:
    """Names this module binds to an ``Annotated[T, Depends(f)]`` at top level."""
    out: set[str] = set()
    for node in tree.body:
        alias = _alias_target(node)
        if alias and _annotated_depends(alias[1]):
            out.add(alias[0])
    return out


def _resolve_import(py_file: Path, node: ast.ImportFrom, root: Path) -> Path | None:
    """The file under ``root`` that a ``from X import ...`` names, if it is one.

    Handles relative imports and the absolute ``app.`` / ``backend.app.`` forms;
    anything outside the tree (FastAPI, third parties) resolves to ``None``.
    """
    parts = (node.module or "").split(".") if node.module else []
    if node.level:
        base = py_file.resolve().parent
        for _ in range(node.level - 1):
            base = base.parent
    else:
        for prefix in (["backend", root.name], [root.name]):
            if parts[: len(prefix)] == prefix:
                parts = parts[len(prefix) :]
                break
        else:
            return None
        base = root.resolve()
    target = base.joinpath(*parts) if parts else base
    for candidate in (target.with_suffix(".py"), target / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _depends_aliases(
    py_file: Path, tree: ast.Module, root: Path, cache: dict[Path, set[str]]
) -> set[str]:
    """Alias names usable in ``py_file`` that carry a ``Depends``: its own
    top-level aliases plus any it imports (under the same or an ``as`` name)
    from another module in the tree. One hop: a re-export of a re-export is
    not followed."""
    names = _local_depends_aliases(tree)
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        source = _resolve_import(py_file, node, root)
        if source is None:
            continue
        if source not in cache:
            cache[source] = _local_depends_aliases(ast.parse(source.read_text()))
        names.update(a.asname or a.name for a in node.names if a.name in cache[source])
    return names


def _names_alias(annotation: ast.expr | None, aliases: set[str]) -> bool:
    """True for ``Alias``, ``Alias | None`` and ``Optional[Alias]``."""
    if isinstance(annotation, ast.Name):
        return annotation.id in aliases
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _names_alias(annotation.left, aliases) or _names_alias(annotation.right, aliases)
    if isinstance(annotation, ast.Subscript):
        base = annotation.value
        base_name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
        if base_name == "Optional":
            return _names_alias(annotation.slice, aliases)
    return False


def underscore_depends_sites(files: list[Path], root: Path) -> list[tuple[str, int, str, str]]:
    """Return ``(path relative to root's parent, line, function, param)`` for every
    underscore-named parameter that FastAPI resolves as a dependency: its default
    is a ``Depends(...)`` / ``Security(...)`` call, its annotation is an
    ``Annotated[T, Depends(...)]``, or its annotation names a type alias for one
    (defined in the module or imported from another module under ``root``)."""
    sites: list[tuple[str, int, str, str]] = []
    alias_cache: dict[Path, set[str]] = {}
    for py_file in files:
        rel = py_file.resolve().relative_to(root.resolve().parent).as_posix()
        tree = ast.parse(py_file.read_text())
        aliases = _depends_aliases(py_file, tree, root, alias_cache)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            defaults = _depends_defaults(node)
            all_args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            for arg in all_args:
                if not arg.arg.startswith("_"):
                    continue
                if (
                    _is_depends_call(defaults.get(arg.arg))
                    or _annotated_depends(arg.annotation)
                    or _names_alias(arg.annotation, aliases)
                ):
                    sites.append((rel, arg.lineno, node.name, arg.arg))
    return sorted(sites)


def load_underscore_depends_baseline(path: Path = UNDERSCORE_DEPENDS_BASELINE) -> set[str]:
    """Read the grandfathered ``path:function:param`` lines (``#`` comments ignored)."""
    if not path.is_file():
        return set()
    lines = (line.strip() for line in path.read_text().splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def underscore_depends_violations(
    files: list[Path],
    *,
    root: Path = APP_ROOT,
    baseline: set[str] | None = None,
    full_scan: bool = True,
) -> list[str]:
    """New underscore Depends sites, plus (on a full scan) stale baseline lines."""
    if baseline is None:
        baseline = load_underscore_depends_baseline()
    out: list[str] = []
    seen: set[str] = set()
    for rel, line, func, param in underscore_depends_sites(files, root):
        key = f"{rel}:{func}:{param}"
        seen.add(key)
        if key in baseline:
            continue
        out.append(
            f"{rel}:{line} {func} declares dependency parameter `{param}` "
            f"(underscore silences linters). Move it to dependencies=[Depends(...)] on "
            f"the route decorator (or the APIRouter when every route needs it); if the "
            f"body reads it, give it a real name"
        )
    if full_scan:
        out.extend(
            f"{UNDERSCORE_DEPENDS_BASELINE.name} lists `{key}`, which no longer exists: "
            f"delete the line (the baseline only shrinks)"
            for key in sorted(baseline - seen)
        )
    return out


def _app_files(paths: list[Path] | None, root: Path = APP_ROOT) -> list[Path]:
    """Every ``*.py`` under ``root`` (``None``), or the given paths that live there."""
    if not root.is_dir():
        return []
    if paths is None:
        return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    resolved = root.resolve()
    return [p.resolve() for p in paths if p.suffix == ".py" and resolved in p.resolve().parents]


@_one_scan
def injected_but_uncalled_violations(files: list[Path]) -> list[str]:
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        annotations = _param_annotations(func)
        if not _injects_tenant_audit(annotations):
            continue
        if not _calls_audit(func):
            out.append(
                f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                f"injects AuditService but never calls audit.*"
            )
    return out


@_one_scan
def fail_closed_audit_violations(files: list[Path]) -> list[str]:
    """Every handler must audit, be a reviewed PHI-marker exemption, or be an
    explicit non-PHI classification. Anything else is a fail-closed violation."""
    out: list[str] = []
    for path, method, func, py_file in _iter_route_handlers(files):
        if _injects_tenant_audit(_param_annotations(func)):
            continue  # audits (injected-but-uncalled rule covers dead injection)
        marker = next((m for m in PHI_PATH_MARKERS if m in path), None)
        if marker is not None:
            # PHI-marker path: the reviewed marker list is the only escape.
            if (method, path) in AUDIT_EXEMPT_PHI_ROUTES:
                continue
            out.append(
                f"{py_file.name}::{func.name} ({method.upper()} {path}) "
                f"matches PHI marker '{marker}' but does not inject AuditService"
            )
            continue
        # No marker: fail-closed — must be explicitly classified non-PHI.
        if (method, path) in AUDIT_EXEMPT_NON_PHI_ROUTES:
            continue
        out.append(
            f"{py_file.name}::{func.name} ({method.upper()} {path}) "
            f"is unaudited and unclassified — inject the tenant AuditService, or "
            f"if it touches no patient PHI add (method, mounted_path) to "
            f"AUDIT_EXEMPT_NON_PHI_ROUTES with a reason"
        )
    return out


def _exempt_config_violations() -> list[str]:
    """Backstop: a PHI-marker path may never be lazily exempted. Any entry in
    AUDIT_EXEMPT_NON_PHI_ROUTES that matches a marker is a hard config error."""
    out: list[str] = []
    for method, path in sorted(AUDIT_EXEMPT_NON_PHI_ROUTES):
        marker = next((m for m in PHI_PATH_MARKERS if m in path), None)
        if marker is not None:
            out.append(
                f"AUDIT_EXEMPT_NON_PHI_ROUTES contains ({method!r}, {path!r}) which "
                f"matches PHI marker '{marker}' — a PHI-marker path may not be lazily "
                f"exempted. Audit it, or if it is genuinely metadata-only move it to "
                f"the reviewed AUDIT_EXEMPT_PHI_ROUTES list."
            )
    return out


@_one_scan
def iter_route_paths(paths: list[Path] | None = None) -> list[tuple[str, str]]:
    """Return sorted (method, mounted_path) pairs for every route handler.

    Same AST walk ``find_violations`` uses, exposed for callers that just want
    the route table (e.g. the pentest context pack) without the audit checks.
    """
    files = _route_files(paths)
    return sorted({(method, path) for path, method, _func, _file in _iter_route_handlers(files)})


@_one_scan
def find_violations(paths: list[Path] | None = None) -> list[str]:
    # Rule 5 covers every module under app/, not just route files, and checks
    # the baseline for stale lines only on a full scan (a hook passes one file).
    depends = underscore_depends_violations(_app_files(paths), full_scan=paths is None)
    files = _route_files(paths)
    if not files:
        # Non-route edit (e.g. a hook firing on an unrelated file) → only rule 5.
        # The static config check still runs on any real scan, since a full scan
        # or a route-file edit always yields files.
        return depends
    return [
        *depends,
        *_exempt_config_violations(),
        *unreadable_path_violations(files),
        *underscore_param_violations(files),
        *injected_but_uncalled_violations(files),
        *fail_closed_audit_violations(files),
    ]


_FIX_HINT = (
    "Fix: if the route touches patient PHI, inject `audit: AuditService = "
    "Depends(get_audit_service)` and log the access (e.g. audit.log_*_action(...)). "
    "If it touches NO patient PHI, add (method, mounted_path) to "
    "AUDIT_EXEMPT_NON_PHI_ROUTES in backend/scripts/route_audit_exemptions.py with a "
    "one-line reason. A PHI-marker path (e.g. /sessions, /patients) may only go in "
    "the reviewed AUDIT_EXEMPT_PHI_ROUTES list, never the non-PHI one. The platform "
    "PlatformAuditService does NOT satisfy this — PHI must hit the tenant AuditService. "
    "(CLAUDE.md guardrail #1 — PHI access without an audit entry is a HIPAA gap.) "
    "An underscore Depends parameter (rule 5) names its own fix in its line above."
)


def main(argv: list[str] | None = None) -> int:
    paths = [Path(a) for a in argv] if argv else None
    violations = find_violations(paths)
    if not violations:
        return 0
    print("Route-audit guardrail failed:", file=sys.stderr)
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    print(f"\n{_FIX_HINT}", file=sys.stderr)
    return 1


def run_hook() -> int:
    """Claude Code PostToolUse entry point.

    Reads the hook payload from stdin, acts only when the edited file is a
    route module, and exits 2 (the code that feeds stderr back to the agent)
    if that file introduces a guardrail violation. Any malformed payload or
    non-route edit is a silent exit 0 — the hook must never get in the way of
    unrelated edits.
    """
    import json

    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path:
        return 0
    violations = find_violations([Path(file_path)])
    if not violations:
        return 0
    print("Route-audit guardrail (edit-time):", file=sys.stderr)
    for v in violations:
        print(f"  - {v}", file=sys.stderr)
    print(f"\n{_FIX_HINT}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    if "--hook" in sys.argv[1:]:
        raise SystemExit(run_hook())
    raise SystemExit(main(sys.argv[1:]))
