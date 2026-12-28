"""Shared command runtime: configuration, sibling access, output, connections."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import config as config_module
from . import schema as schema_module
from .db import dialect_from_url, open_database
from .errors import CliError, InvalidError
from .siblings import Siblings


class Context:
    """One command invocation.

    Tests construct it with in-memory streams and injected sibling doubles, so no
    command reads global state other than the environment for the db URL.
    """

    def __init__(self, *, command: str = None, config_path: str = None, json_mode: bool = False,
                 quiet: bool = False, verbose: bool = False, siblings: Siblings = None, stdout=None, stderr=None,
                 cwd: str = None):
        self.command = command
        self.config_path = config_path
        self.json_mode = json_mode
        self.quiet = quiet
        self.verbose = verbose
        self.siblings = siblings if siblings is not None else Siblings()
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self.cwd = str(cwd or Path.cwd())
        self._config = None
        self._connections = []
        self.notes = []

    # ---------------------------------------------------------------- config
    @property
    def config(self):
        if self._config is None:
            self._config = config_module.Config.load(self.config_path, start=self.cwd, strict=False)
        return self._config

    def require_config(self):
        return self.config.require()

    @property
    def root(self) -> Path:
        return self.config.root

    def dialect(self, fallback: str = "") -> str:
        value = self.config.dialect or fallback
        if not value:
            url = self.config.db_url()
            if url:
                value = dialect_from_url(url)
        if not value:
            raise InvalidError(
                "dialect is unknown",
                hint="Set \"dialect\" in bloodflow.json (sqlite, postgresql or d1) or pass --dialect.",
            )
        return value

    def display(self, path) -> str:
        """Shortest readable form: project-relative when the file is inside the project."""
        try:
            return str(Path(str(path)).resolve().relative_to(self.config.root.resolve()))
        except (ValueError, OSError):
            return str(path)

    # ---------------------------------------------------------------- output
    def write(self, text: str = "") -> None:
        self.stdout.write(text + "\n")

    def info(self, text: str = "") -> None:
        if not self.quiet and not self.json_mode:
            self.write(text)

    def note(self, text: str) -> None:
        """A finding that belongs in both human and JSON output."""
        self.notes.append(text)
        if not self.quiet and not self.json_mode:
            self.write("note: %s" % text)

    def warn(self, text: str) -> None:
        if not self.quiet:
            self.stderr.write("warning: %s\n" % text)

    def debug(self, text: str) -> None:
        if self.verbose and not self.json_mode:
            self.stderr.write("debug: %s\n" % text)

    def fail(self, message: str, hint: str = "", exit_code: int = None):
        raise CliError(message, hint=hint, exit_code=exit_code)

    def emit(self, payload: dict, lines=None) -> None:
        """JSON payload when --json, otherwise the rendered lines."""
        if self.json_mode:
            document = dict(payload) if isinstance(payload, dict) else {"result": payload}
            if self.notes and "notes" not in document:
                document["notes"] = self.notes
            self.write(json.dumps(document, indent=2, sort_keys=False, default=str))
            return
        if lines is None:
            lines = _default_lines(payload)
        elif callable(lines):
            lines = lines(payload)
        for line in lines:
            self.write(line)

    # -------------------------------------------------------------- schemas
    def schema_paths(self, override=None) -> list:
        entries = list(override) if override else self.config.schema_entries
        return [str(self.config.resolve(entry)) for entry in entries]

    def target_schema(self, paths=None, dialect: str = "") -> dict:
        """Merge the configured (or given) schema files into one canonical schema."""
        if not paths:
            self.require_config()
        entries = paths or self.config.schema_entries
        merged = schema_module.load_paths(self.config.root, entries, dialect=dialect or self.config.dialect)
        if not merged.get("dialect"):
            merged["dialect"] = self.config.dialect or "sqlite"
        return merged

    def read_schema(self, path, source_label: str = None):
        """Read a schema *or* snapshot document, preferring `snapshots.load`."""
        path = Path(path)
        if not path.is_absolute():
            path = self.config.root / path
        label = source_label or str(path)
        raw = None
        used = None
        if self.siblings.has("snapshots"):
            try:
                raw = self.siblings.snapshots.load(str(path))
                used = "snapshots.load"
            except Exception as exc:  # sibling rejected the document
                self.debug("snapshots.load(%s) failed: %s; falling back to plain JSON" % (path, exc))
                raw = None
        if raw is None:
            raw = schema_module.load_file(path)
            used = "json"
        unwrapped = schema_module.unwrap_snapshot(raw, label)
        return schema_module.validate(unwrapped, label), used

    def snapshot_schema(self, path) -> dict:
        return self.read_schema(path)[0]

    def latest_snapshot_schema(self):
        """Newest snapshot in the meta directory, or None when absent."""
        from . import history

        path = history.latest_snapshot(self.config.meta_dir)
        if not path:
            return None
        return self.snapshot_schema(path), path

    def empty_schema(self, dialect: str = None) -> dict:
        return schema_module.empty(dialect or self.config.dialect or "sqlite")

    # --------------------------------------------------------- connections
    def open(self, url: str = None, read_only: bool = False, dialect: str = None):
        configured_url = self.config.db_url(url)
        if not configured_url:
            raise InvalidError(
                "no connection URL for this command",
                hint="Pass --db-url, set the dbEnv variable, or add \"db\" to bloodflow.json.",
            )
        requested = dialect or self.config.dialect
        if requested == schema_module.DIALECT_D1 and dialect_from_url(configured_url) == schema_module.DIALECT_SQLITE:
            # The documented escape hatch: a d1 project is still verifiable against a local
            # sqlite file. Live D1 itself belongs to scopes 10 (d1) and 16 (d1kit).
            requested = schema_module.DIALECT_SQLITE
            self.note("treating %s as sqlite: a d1 project can be verified locally, but the CLI "
                      "never connects to live D1" % configured_url)
        database = open_database(
            dialect=requested,
            url=configured_url,
            root=str(self.root),
            read_only=read_only,
        )
        self._connections.append(database)
        self.debug("connected to %s (%s)" % (database.display, database.driver))
        return database

    def close(self) -> None:
        while self._connections:
            self._connections.pop().close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def _default_lines(payload: dict) -> list:
    if not isinstance(payload, dict):
        return [str(payload)]
    lines = []
    for key, value in payload.items():
        if key in ("notes", "plan", "steps"):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            lines.append("%s: %s" % (key, "-" if value is None else value))
    return lines
