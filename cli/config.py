"""Project configuration: `bloodflow.json`.

Paths in the file are resolved relative to the directory that holds the config,
so commands work from any subdirectory and tests never need to change the
process working directory.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .errors import ConfigError
from .schema import DIALECTS, normalize_dialect

DEFAULT_FILENAMES = ("bloodflow.json", "bloodflow.config.json")
DEFAULT_MIGRATIONS_DIR = "migrations"
DEFAULT_SCHEMA_ENTRIES = ("schema",)
DEFAULT_HISTORY_TABLE = "bloodflow_migrations"

KNOWN_KEYS = (
    "dialect",
    "schema",
    "out",
    "meta",
    "db",
    "dbUrl",
    "db_url",
    "dbEnv",
    "db_url_env",
    "snapshotVersion",
    "strict",
    "allowDestructive",
    "studio",
    "projectName",
    "historyTable",
    "ignoreTables",
    "telemetry",
)
_DIALECT_KEYS = ("dialect",)


def discover(start: str = None, filenames=DEFAULT_FILENAMES):
    """Walk upwards from `start` (default cwd) looking for a config file."""
    current = Path(start or os.getcwd()).resolve()
    for directory in [current] + list(current.parents):
        for name in filenames:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def default_document(dialect: str = "sqlite", db_url: str = "", migrations_dir: str = DEFAULT_MIGRATIONS_DIR,
                     schema_entries=None, project_name: str = "") -> dict:
    document = {
        "dialect": normalize_dialect(dialect, "config"),
        "schema": list(schema_entries or DEFAULT_SCHEMA_ENTRIES),
        "out": migrations_dir,
        "dbEnv": "BLOODFLOW_DB_URL",
    }
    if project_name:
        document["projectName"] = project_name
    if db_url:
        document["db"] = db_url
    document["snapshotVersion"] = 7
    document["allowDestructive"] = False
    document["studio"] = {"host": "127.0.0.1", "port": 4929}
    return document


class Config:
    def __init__(self, data: dict, path=None, load_error: str = None):
        self.data = dict(data or {})
        self.path = Path(path) if path else None
        self.root = self.path.parent if self.path else Path(os.getcwd()).resolve()
        self.load_error = load_error

    @classmethod
    def _unreadable(cls, message: str, strict: bool) -> "Config":
        """Commands that need a config raise; `check` reports the failure as a finding."""
        if strict:
            raise ConfigError(message)
        return cls({}, None, load_error=message)

    @classmethod
    def load(cls, path: str = None, start: str = None, strict: bool = True) -> "Config":
        if path:
            candidate = Path(path)
            if candidate.is_dir():
                found = discover(str(candidate))
                if not found:
                    return cls._unreadable("%s: no %s found" % (candidate, ", ".join(DEFAULT_FILENAMES)), strict)
                candidate = found
            if not candidate.is_file():
                return cls._unreadable("%s: config file not found" % candidate, strict)
        else:
            candidate = discover(start)
            if not candidate:
                return cls({}, None)
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except ValueError as exc:
            return cls._unreadable("%s: invalid JSON (%s)" % (candidate, exc), strict)
        if not isinstance(raw, dict):
            return cls._unreadable("%s: config must be a JSON object" % candidate, strict)
        return cls(raw, candidate)

    @property
    def exists(self) -> bool:
        return self.path is not None and self.load_error is None

    def require(self) -> "Config":
        if self.load_error:
            raise ConfigError(
                self.load_error,
                hint="Fix the file, or run `bloodflow init` to create a project config.",
            )
        if not self.exists:
            raise ConfigError(
                "no bloodflow.json found",
                hint="Run `bloodflow init` first, or pass --config /path/to/bloodflow.json.",
            )
        return self

    def _get(self, *names, default=None):
        for name in names:
            if name in self.data and self.data[name] is not None:
                return self.data[name]
        return default

    def _pick(self, *names, default=None):
        """Like `_get`, but an empty string/empty list also falls through to the default."""
        for name in names:
            if name in self.data and self.data[name] not in (None, "", [], {}):
                return self.data[name]
        return default

    def resolve(self, value) -> Path:
        p = Path(str(value))
        return p if p.is_absolute() else self.root / p

    @property
    def dialect(self) -> str:
        value = self._get(*_DIALECT_KEYS)
        if value is None:
            url = self._get("db", "dbUrl", "db_url")
            if url:
                from .db import dialect_from_url

                return dialect_from_url(url)
            return ""
        return normalize_dialect(value, str(self.path or "config"))

    @property
    def schema_entries(self) -> list:
        value = self._get("schema", default=list(DEFAULT_SCHEMA_ENTRIES))
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            raise ConfigError("%s: \"schema\" must be a string or list" % (self.path or "config"))
        return [str(v) for v in value]

    @property
    def migrations_dir(self) -> Path:
        return self.resolve(self._get("out", default=DEFAULT_MIGRATIONS_DIR))

    @property
    def meta_dir(self) -> Path:
        value = self._get("meta")
        if value:
            return self.resolve(value)
        return self.migrations_dir / "meta"

    @property
    def snapshot_version(self) -> int:
        value = self._get("snapshotVersion", default=7)
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ConfigError("%s: snapshotVersion must be an integer" % (self.path or "config"))

    @property
    def strict(self) -> bool:
        return bool(self._get("strict", default=False))

    @property
    def allow_destructive(self) -> bool:
        return bool(self._get("allowDestructive", default=False))

    @property
    def history_table(self) -> str:
        """Table the migrate scope records applied migrations in (a scope-14 detail).

        It is a database object like any other, but it is never part of the user schema,
        so the live commands exclude it. `""` means "no bookkeeping table".
        """
        return str(self._pick("historyTable", default=DEFAULT_HISTORY_TABLE))

    def live_ignore_tables(self, extra=None) -> list:
        """Ordered, de-duplicated table names to drop from introspected schemas."""
        configured = self._get("ignoreTables", default=[])
        extras = list(configured) if isinstance(configured, list) else []
        names = []
        for value in [self.history_table] + extras + list(extra or []):
            name = str(value or "").strip()
            if name and name not in names:
                names.append(name)
        return names

    @property
    def project_name(self) -> str:
        return str(self._get("projectName", default=""))

    @property
    def studio(self) -> dict:
        value = self._get("studio", default={}) or {}
        if not isinstance(value, dict):
            raise ConfigError("%s: \"studio\" must be an object" % (self.path or "config"))
        host = str(value.get("host", "127.0.0.1"))
        try:
            port = int(value.get("port", 4929))
        except (TypeError, ValueError):
            raise ConfigError("%s: studio.port must be an integer" % (self.path or "config"))
        return {"host": host, "port": port, "readOnly": bool(value.get("readOnly", True))}

    def db_url(self, cli_value: str = None) -> str:
        """CLI flag beats environment variable beats config file."""
        if cli_value:
            return cli_value
        env_name = self._get("dbEnv", "db_url_env", default="")
        if env_name and os.environ.get(str(env_name)):
            return os.environ[str(env_name)]
        configured = self._get("db", "dbUrl", "db_url", default="")
        if configured:
            return str(configured)
        return ""

    def issues(self) -> list:
        """Validation findings about the config document itself."""
        findings = []
        if self.load_error:
            findings.append({"severity": "error", "path": "bloodflow.json", "message": self.load_error})
            return findings
        if not self.exists:
            findings.append({"severity": "error", "path": "bloodflow.json", "message": "config file not found"})
            return findings
        for key in sorted(set(self.data) - set(KNOWN_KEYS)):
            findings.append({"severity": "warning", "path": "%s.%s" % (self.path, key),
                             "message": "unknown config key (ignored)"})
        dialect = self._get("dialect")
        if dialect is None:
            findings.append({"severity": "warning", "path": str(self.path),
                             "message": "dialect is missing; it will be inferred from the connection URL"})
        else:
            try:
                normalize_dialect(dialect, str(self.path))
            except Exception as exc:  # SchemaError surface as a config finding
                findings.append({"severity": "error", "path": "%s.dialect" % self.path, "message": str(exc)})
        if not self._get("schema"):
            findings.append({"severity": "warning", "path": "%s.schema" % self.path,
                             "message": "no schema paths configured; defaulting to %s" % list(DEFAULT_SCHEMA_ENTRIES)})
        history = self._get("historyTable")
        if history is not None and not isinstance(history, str):
            findings.append({"severity": "error", "path": "%s.historyTable" % self.path,
                             "message": "must be a table name (string) or null"})
        ignored = self._get("ignoreTables")
        if ignored is not None and (not isinstance(ignored, list)
                                    or any(not isinstance(name, str) or not name for name in ignored)):
            findings.append({"severity": "error", "path": "%s.ignoreTables" % self.path,
                             "message": "must be a list of table names"})
        if not (self._get("db", "dbUrl", "db_url") or self._get("dbEnv", "db_url_env")):
            findings.append({"severity": "warning", "path": str(self.path),
                             "message": "no connection URL configured (db/dbEnv); online commands need --db-url"})
        return findings

    def to_dict(self) -> dict:
        out = dict(self.data)
        out.setdefault("resolved", {})
        out["resolved"].update(
            {
                "root": str(self.root),
                "config": str(self.path) if self.path else None,
                "dialect": self.dialect or None,
                "schemaFiles": [str(p) for p in self.schema_entries],
                "migrationsDir": str(self.migrations_dir),
                "metaDir": str(self.meta_dir),
                "supportedDialects": list(DIALECTS),
            }
        )
        return out
