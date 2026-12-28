"""Normalizers for the loosely specified sibling return shapes.

Scopes 12-15 fix their exact return types; the CLI accepts the documented shapes
plus the Drizzle flavoured variants and reports anything unexpected instead of
guessing.
"""

from __future__ import annotations

from .errors import InvalidError

_NAME_KEYS = ("name", "tag", "file", "migration", "migration_id", "id")
_TIME_KEYS = ("appliedAt", "applied_at", "executedAt", "when", "ts", "timestamp")
_CHECKSUM_KEYS = ("checksum", "hash", "sha256")


def _named(item):
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in _NAME_KEYS:
            if item.get(key):
                return str(item[key])
    return str(item)


def _optional(item, keys):
    if not isinstance(item, dict):
        return None
    for key in keys:
        if item.get(key) is not None:
            return item[key]
    return None


def _entry(item, state: str) -> dict:
    return {
        "name": _named(item),
        "state": state,
        "checksum": _optional(item, _CHECKSUM_KEYS),
        "appliedAt": _optional(item, _TIME_KEYS),
        "details": item if isinstance(item, dict) else None,
    }


def _lists(payload, applied_keys, pending_keys):
    applied, pending = [], []
    for key in applied_keys:
        value = payload.get(key)
        if isinstance(value, dict) and all(isinstance(v, bool) for v in value.values()) and value:
            applied += [_entry({"name": name}, "applied") for name, ok in value.items() if ok]
            pending += [_entry({"name": name}, "pending") for name, ok in value.items() if not ok]
        elif isinstance(value, (list, tuple)):
            applied += [_entry(item, "applied") for item in value]
    for key in pending_keys:
        value = payload.get(key)
        if isinstance(value, (list, tuple)):
            pending += [_entry(item, "pending") for item in value]
    return applied, pending


def normalize_status(raw, source: str = "migrate.status()") -> dict:
    if hasattr(raw, "to_dict"):
        raw = raw.to_dict()
    """Return {"applied": [...], "pending": [...], "reported": bool}."""
    if raw is None:
        raise InvalidError("%s returned nothing" % source)
    if isinstance(raw, (list, tuple)):
        applied = [_entry(item, "applied") for item in raw]
        return {"applied": applied, "pending": [], "reported": True, "shape": "list"}
    if not isinstance(raw, dict):
        raise InvalidError("%s returned %s" % (source, type(raw).__name__))
    applied, pending = _lists(raw, ("applied", "appliedMigrations", "history", "migrationsState"),
                              ("pending", "pendingMigrations", "toApply"))
    if not applied and not pending:
        # A bare {name: bool} map, as returned by drizzle-kit style helpers.
        if raw and all(isinstance(value, bool) for value in raw.values()):
            applied = [_entry({"name": name}, "applied") for name, ok in raw.items() if ok]
            pending = [_entry({"name": name}, "pending") for name, ok in raw.items() if not ok]
    if not applied and not pending and "migrations" in raw:
        raise InvalidError("%s returned a \"migrations\" list without applied/pending markers" % source)
    return {"applied": applied, "pending": pending, "reported": bool(applied or pending), "shape": "dict"}


def normalize_apply(raw, source: str = "migrate.apply()") -> dict:
    if hasattr(raw, "to_dict"):
        raw = raw.to_dict()
    """Return {"applied": [...], "count": int|None, "error": str|None, "reported": bool}."""
    if raw is None:
        return {"applied": [], "count": None, "error": None, "reported": False, "shape": "none"}
    if isinstance(raw, int):
        return {"applied": [], "count": int(raw), "error": None, "reported": True, "shape": "int"}
    if isinstance(raw, (list, tuple)):
        applied = [_entry(item, "applied") for item in raw]
        error = next((str(item["error"]) for item in raw if isinstance(item, dict) and item.get("error")), None)
        return {"applied": applied, "count": len(applied), "error": error, "reported": True, "shape": "list"}
    if not isinstance(raw, dict):
        raise InvalidError("%s returned %s" % (source, type(raw).__name__))
    applied_entries, _pending = _lists(raw, ("applied", "appliedMigrations", "results", "migrations"), ())
    count = raw.get("count") if isinstance(raw.get("count"), int) else None
    error = raw.get("error") or raw.get("transactErr") or raw.get("failure") or None
    if error is None:
        for key in ("results", "applied", "appliedMigrations", "migrations"):
            entries = raw.get(key)
            if isinstance(entries, (list, tuple)):
                error = next((str(item["error"]) for item in entries
                              if isinstance(item, dict) and item.get("error")), None)
                if error:
                    break
    if isinstance(error, dict):
        error = str(error.get("message") or error)
    if error is not None and not isinstance(error, str):
        error = str(error)
    return {
        "applied": applied_entries,
        "count": count if count is not None else (len(applied_entries) if applied_entries else None),
        "error": error,
        "reported": True,
        "shape": "dict",
    }


def normalize_baseline(raw, source: str = "migrate.baseline()") -> dict:
    if hasattr(raw, "to_dict"):
        raw = raw.to_dict()
    if raw is None:
        return {"marked": [], "count": None, "reported": False}
    if isinstance(raw, int):
        return {"marked": [], "count": int(raw), "reported": True}
    if isinstance(raw, (list, tuple)):
        entries = [_entry(item, "baseline") for item in raw]
        return {"marked": entries, "count": len(entries), "reported": True}
    if isinstance(raw, dict):
        entries, _ = _lists(raw, ("applied", "marked", "baselined", "entries"), ())
        count = raw.get("count") if isinstance(raw.get("count"), int) else None
        return {"marked": entries, "count": count if count is not None else (len(entries) or None),
                "reported": True}
    raise InvalidError("%s returned %s" % (source, type(raw).__name__))


def index_by_name(entries) -> dict:
    return {entry["name"]: entry for entry in entries}


def merge_states(files, status) -> list:
    """Join on-disk files with the database history: returns (rows, orphans)."""
    applied = index_by_name(status["applied"])
    pending = index_by_name(status["pending"])
    rows = []
    for migration in files:
        candidates = (migration["name"], migration["stem"], "%s.sql" % migration["stem"])
        match = next((applied.get(key) for key in candidates if key in applied), None)
        pending_match = next((pending.get(key) for key in candidates if key in pending), None)
        state = "applied" if match else ("pending" if pending_match or not status["reported"] else "unknown")
        rows.append(
            {
                "name": migration["name"],
                "state": state,
                "checksum": (match or {}).get("checksum") if isinstance(match, dict) else None,
                "localChecksum": migration["checksum"],
                "appliedAt": (match or {}).get("appliedAt") if isinstance(match, dict) else None,
                "statements": len(migration["statements"]),
            }
        )
    orphans = [entry["name"] for entry in status["applied"]
               if entry["name"] not in {row["name"] for row in rows}
               and not any(entry["name"] == stem for stem in (m["stem"] for m in files))]
    return rows, orphans
