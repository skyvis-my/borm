"""Lazy, checked access to the sibling scope modules.

Agreed interface (PLAN.md "Independent initial ownership"):

    snapshots.load(path) -> schema|snapshot document
    snapshots.dumps(schema) -> str
    introspect.pull(conn) -> schema
    diff.plan(before, after, renames=None) -> [{"sql", "destructive", "reason"}, ...]
    migrate.apply(conn, directory) -> applied history
    migrate.status(conn, directory) -> applied/pending
    migrate.baseline(conn, directory) -> marks history without executing

Nothing here imports the siblings at module import time: `bloodflow --help`
and the offline commands must work before scopes 12-15 exist, and tests inject
their own doubles.
"""

from __future__ import annotations

import importlib
import inspect
import sys

from .errors import SiblingUnavailableError

REQUIRED_CALLABLES = {
    "snapshots": ("load", "dumps"),
    "introspect": ("pull",),
    "diff": ("plan",),
    "migrate": ("apply", "status", "baseline"),
}

SCOPE_LABELS = {
    "snapshots": "scope 12 (snapshots)",
    "introspect": "scope 15 (introspect)",
    "diff": "scope 13 (diff)",
    "migrate": "scope 14 (migrate)",
}


class Resolution:
    """One sibling module plus how it was found."""

    def __init__(self, name: str, module, origin: str):
        self.name = name
        self.module = module
        self.origin = origin

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "Resolution(%r, origin=%r)" % (self.name, self.origin)


class Siblings:
    def __init__(self, modules: dict = None):
        self._injected = dict(modules or {})
        self._cache = {}

    def resolve(self, name: str) -> Resolution:
        if name in self._cache:
            return self._cache[name]
        module, origin = None, ""
        if name in self._injected:
            module, origin = self._injected[name], "injected"
        elif name in sys.modules and getattr(sys.modules[name], "__name__", "") == name:
            module, origin = sys.modules[name], "sys.modules"
        else:
            try:
                module = importlib.import_module(name)
                origin = "import"
            except ImportError as exc:
                raise SiblingUnavailableError(
                    "%s is not available (%s)" % (name, exc),
                    hint="%s must be importable; add it to PYTHONPATH or the project root."
                    % SCOPE_LABELS.get(name, name),
                ) from exc
        self._check(name, module)
        resolution = Resolution(name, module, origin)
        self._cache[name] = resolution
        return resolution

    def _check(self, name: str, module) -> None:
        if module is None:
            raise SiblingUnavailableError("%s is not available" % name)
        missing = [attr for attr in REQUIRED_CALLABLES.get(name, ()) if not hasattr(module, attr)]
        if missing:
            raise SiblingUnavailableError(
                "%s does not expose %s" % (name, ", ".join(missing)),
                hint="Expected interface: %s."
                % ", ".join("%s.%s()" % (name, attr) for attr in REQUIRED_CALLABLES.get(name, ())),
            )

    def has(self, name: str) -> bool:
        try:
            self.resolve(name)
            return True
        except SiblingUnavailableError:
            return False

    def probe(self, name: str) -> dict:
        """Availability report for `check`, `status` and `doctor` style output."""
        try:
            resolution = self.resolve(name)
        except SiblingUnavailableError as exc:
            return {"module": name, "available": False, "origin": None, "scope": SCOPE_LABELS.get(name),
                    "interface": list(REQUIRED_CALLABLES.get(name, ())), "error": exc.message, "hint": exc.hint}
        return {
            "module": name,
            "available": True,
            "origin": resolution.origin,
            "scope": SCOPE_LABELS.get(name),
            "interface": list(REQUIRED_CALLABLES.get(name, ())),
            "path": getattr(resolution.module, "__file__", None),
            "error": None,
        }

    @property
    def snapshots(self):
        module = self.resolve("snapshots").module
        return SnapshotAdapter(module) if hasattr(module, "Schema") else module

    @property
    def introspect(self):
        return self.resolve("introspect").module

    @property
    def diff(self):
        return self.resolve("diff").module

    @property
    def migrate(self):
        return self.resolve("migrate").module

    def report(self) -> dict:
        return {name: self.probe(name) for name in REQUIRED_CALLABLES}


def accepts_keyword(func, name: str) -> bool:
    """Whether `func` can take keyword `name` (best effort for C callables)."""
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return True
    if name in signature.parameters:
        return True
    for parameter in signature.parameters.values():
        if parameter.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def call(func, *args, **kwargs):
    """Call a sibling function, dropping keyword options it does not accept.

    Optional extras (filters, transaction flags, targets) degrade to the agreed
    minimum interface instead of failing the whole command.
    """
    dropped = [key for key in kwargs if not accepts_keyword(func, key)]
    kept = {key: value for key, value in kwargs.items() if key not in dropped}
    return func(*args, **kept), dropped


class SnapshotAdapter:
    def __init__(self, module):
        self.module = module

    def load(self, path):
        return self.module.load(path).to_dict()

    def dumps(self, document):
        from copy import deepcopy
        data = deepcopy(document)
        if data["dialect"] == "d1":
            data["dialect"] = "sqlite"
        for table in data["tables"]:
            pk = table.get("primaryKey")
            if pk and not pk["columns"]:
                table["primaryKey"] = None
            elif pk and not pk.get("name"):
                pk.pop("name", None)
            for key in table.get("foreignKeys", []):
                key["referencedTable"] = key.pop("table")
                key["referencedColumns"] = key.pop("foreignColumns")
                for field in ("onUpdate", "onDelete"):
                    if field in key:
                        key[field] = key[field].replace("_", " ")
        return self.module.dumps(self.module.Schema.from_dict(data))
