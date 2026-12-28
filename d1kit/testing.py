"""Test doubles: an in-process Cloudflare D1 REST endpoint and a temp migration tree.

Nothing here opens a socket.  :class:`FakeD1Server` implements the
``send(request)`` surface of :class:`d1kit.http.HttpTransport` and answers with
real Cloudflare envelopes, so :class:`d1kit.d1.D1Client` cannot tell it apart
from the API.  Behind it sits a throwaway SQLite file, so a failing batch really
does roll back — the atomic behaviour the applier depends on is exercised rather
than asserted in a comment.

Fault injection covers the cases that matter for migration safety::

    server.fail_next(status=500, code=7503, message="D1_EXEC_ERROR: ...")  # refused
    server.timeout_next(commit=True)   # landed, answer lost
    server.timeout_next(commit=False)  # never landed, answer lost
    server.throttle_next(retry_after=0.01)

Each fault can be scoped with ``only="write" | "read" | "any"`` so an injected
failure cannot hijack the reconciliation reads that follow it.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from .d1 import DEFAULT_BASE_URL
from .errors import IndeterminateError
from .http import Request, Response
from .journal import Journal, JournalEntry, write_journal
from .migrations import Migration
from .sqlsplit import is_transaction_control, split_statements

__all__ = ["FakeD1Server", "Fault", "make_migration_dir", "migration", "ACCOUNT_ID"]

ACCOUNT_ID = "023e105f4ecef8ad9ca31a8372d0c353"
_READ_KEYWORDS = {"select", "with", "pragma", "explain"}


class Fault:
    """One queued failure mode."""

    __slots__ = ("kind", "times", "status", "code", "message", "commit", "retry_after", "only")

    def __init__(self, kind: str, *, times: int = 1, status: int = 500, code: int = 7503,
                 message: str = "D1_ERROR: simulated failure", commit: bool = False,
                 retry_after: float | None = None, only: str = "any") -> None:
        self.kind = kind  # "status" | "timeout" | "throttle"
        self.times = times
        self.status = status
        self.code = code
        self.message = message
        self.commit = commit
        self.retry_after = retry_after
        self.only = only  # "any" | "write" | "read"

    def matches(self, *, is_read: bool) -> bool:
        if self.only == "any":
            return True
        return self.only == "read" if is_read else self.only == "write"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Fault(kind={self.kind!r}, times={self.times}, only={self.only!r})"


class FakeD1Server:
    """Mock Cloudflare D1 API backed by a disposable SQLite database."""

    def __init__(
        self,
        *,
        account_id: str = ACCOUNT_ID,
        database_id: str = "11111111-2222-3333-4444-555555555555",
        api_token: str = "test-token",
        base_url: str = DEFAULT_BASE_URL,
        max_batch_statements: int | None = 100,
        max_statement_bytes: int | None = None,
    ) -> None:
        self.account_id = account_id
        self.database_id = database_id
        self.api_token = api_token
        self.base_url = base_url
        self.max_batch_statements = max_batch_statements
        self.max_statement_bytes = max_statement_bytes

        self.root = Path(tempfile.mkdtemp(prefix="d1kit-fake-"))
        self.db_path = self.root / f"{self.database_id}.sqlite"
        self._conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self.databases: dict[str, str] = {database_id: "bloodflow-test"}

        self.requests: list[Request] = []
        self.faults: list[Fault] = []
        self.query_calls = 0
        self.read_calls = 0
        self.batch_calls = 0
        self.admin_calls = 0
        self.export_calls = 0
        self.closed = False

    # -- lifecycle --------------------------------------------------------
    def close(self) -> None:
        if not self.closed:
            self._conn.close()
            self.closed = True
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> "FakeD1Server":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    @property
    def request_count(self) -> int:
        return len(self.requests)

    # -- fault injection --------------------------------------------------
    def fail_next(self, *, times: int = 1, status: int = 500, code: int = 7503,
                  message: str = "D1_ERROR: simulated failure", commit: bool = False,
                  only: str = "any") -> Fault:
        """Answer with an error envelope.  ``commit=True`` applies the SQL first."""
        return self._queue(Fault("status", times=times, status=status, code=code,
                                 message=message, commit=commit, only=only))

    def timeout_next(self, *, times: int = 1, commit: bool = True, only: str = "any",
                     message: str = "simulated client timeout") -> Fault:
        """Lose the response; ``commit`` decides whether the write landed."""
        return self._queue(Fault("timeout", times=times, commit=commit, message=message, only=only))

    def throttle_next(self, *, times: int = 1, retry_after: float = 0.0,
                      only: str = "any") -> Fault:
        return self._queue(Fault("throttle", times=times, retry_after=retry_after, only=only,
                                 message="D1 DB is overloaded. Too many requests queued."))

    def _queue(self, fault: Fault) -> Fault:
        self.faults.append(fault)
        return fault

    def reset_faults(self) -> None:
        self.faults.clear()

    def _take_fault(self, *, is_read: bool) -> Fault | None:
        for fault in self.faults:
            if fault.times > 0 and fault.matches(is_read=is_read):
                fault.times -= 1
                if fault.times <= 0:
                    self.faults.remove(fault)
                return fault
        return None

    # -- direct inspection (bypasses HTTP) --------------------------------
    def rows(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cursor = self._conn.execute(sql, tuple(params))
        try:
            return [dict(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def object_names(self) -> set[str]:
        rows = self.rows(
            "SELECT name FROM sqlite_master WHERE type IN ('table','index','view','trigger')"
        )
        return {str(row["name"]) for row in rows}

    def history_rows(self, table: str = "_bloodflow_migrations") -> list[dict[str, Any]]:
        if not self.rows("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)):
            return []
        return self.rows(f'SELECT * FROM "{table}" ORDER BY rowid')

    def apply_statements(self, statements: Sequence[tuple[str, tuple]]) -> "tuple[int, str] | None":
        """Run a statement list as one transaction, bypassing the HTTP layer."""
        return self._apply([(sql, tuple(params)) for sql, params in statements])

    @property
    def write_calls(self) -> int:
        """Requests that could have changed data (batches and non-read queries)."""
        return self.batch_calls + self.query_calls

    def execute_local(self, sql: str, params: Sequence[Any] = ()) -> None:
        """Apply SQL out-of-band, e.g. to simulate manual drift."""
        self._conn.execute(sql, tuple(params))

    # -- transport surface ------------------------------------------------
    def send(self, request: Request) -> Response:
        self.requests.append(request)
        path = request.url.split(self.base_url, 1)[-1].split("?", 1)[0]
        is_query = path.endswith(("/query", "/raw"))

        if request.headers.get("Authorization") != f"Bearer {self.api_token}":
            return self._envelope(
                status=403, success=False,
                errors=[{"code": 7003, "message": "Invalid authentication credentials"}],
            )

        payload: Any = None
        if request.body:
            try:
                payload = json.loads(request.body.decode("utf-8"))
            except json.JSONDecodeError:
                return self._envelope(
                    status=400, success=False,
                    errors=[{"code": 10000, "message": "invalid JSON body"}],
                )

        statements = self._statements_from(payload) if is_query else []
        is_read = (not is_query) or bool(statements) and all(
            _is_read(sql) for sql, _params in statements
        )
        if is_query:
            # Counted before fault injection: a request that timed out still was a
            # batch, and the tests need to see it.
            if len(statements) > 1:
                self.batch_calls += 1
            elif is_read:
                self.read_calls += 1
            else:
                self.query_calls += 1
        fault = self._take_fault(is_read=is_read)

        if fault is not None and fault.kind == "throttle":
            headers = {"Retry-After": str(fault.retry_after)} if fault.retry_after else {}
            return self._envelope(
                status=429, success=False,
                errors=[{"code": 7429, "message": fault.message}], headers=headers,
            )
        if fault is not None and fault.kind == "timeout":
            if fault.commit:
                # Landed on the server, but the answer never reaches the client.
                error = self._apply(statements)
                if error is not None:  # pragma: no cover - test helper guard
                    raise AssertionError(f"committed fault injected onto failing SQL: {error}")
            raise IndeterminateError(fault.message)
        if fault is not None and fault.kind == "status" and not fault.commit:
            # Refused before execution: nothing from the request touched the database.
            return self._envelope(
                status=fault.status, success=False,
                errors=[{"code": fault.code, "message": fault.message}],
            )

        handler = self._route(request.method.upper(), path)
        if handler is None:
            return self._envelope(
                status=404, success=False,
                errors=[{"code": 7003, "message": "No route for the URI"}],
            )
        response = handler(request, payload, statements)

        if fault is not None and fault.kind == "status":
            # Executed, then answered with an error: the ambiguous case.
            return self._envelope(
                status=fault.status, success=False,
                errors=[{"code": fault.code, "message": fault.message}],
            )
        return response

    def _route(self, method: str, path: str):
        prefix = f"/accounts/{self.account_id}/d1/database"
        if path == prefix:
            return self._handle_databases if method in {"GET", "POST"} else None
        if not path.startswith(prefix + "/"):
            return None
        parts = [p for p in path[len(prefix) + 1 :].split("/") if p]
        if len(parts) == 2 and parts[1] == "raw" and method == "POST":
            return self._handle_raw
        if len(parts) == 2 and parts[1] == "query" and method == "POST":
            return self._handle_query
        if len(parts) == 2 and parts[1] == "export" and method == "POST":
            return self._handle_export
        if len(parts) == 1 and method == "GET":
            return self._handle_get_database
        if len(parts) == 1 and method == "DELETE":
            return self._handle_delete_database
        return None

    # -- admin ------------------------------------------------------------
    def _handle_databases(self, request: Request, payload: Any, _stmts: Sequence[Any]) -> Response:
        self.admin_calls += 1
        if request.method.upper() == "POST":
            name = str((payload or {}).get("name", "")).strip()
            if not name:
                return self._envelope(
                    status=400, success=False,
                    errors=[{"code": 10000, "message": "name is required"}],
                )
            new_id = f"db-{len(self.databases) + 1:04d}"
            self.databases[new_id] = name
            return self._envelope(status=200, success=True, result=self._describe(new_id, name))
        listed = [self._describe(uuid, name) for uuid, name in self.databases.items()]
        return self._envelope(
            status=200, success=True, result=listed,
            result_info={"count": len(listed), "page": 1, "per_page": 100,
                         "total_count": len(listed)},
        )

    def _handle_get_database(self, request: Request, _payload: Any, _stmts: Sequence[Any]) -> Response:
        self.admin_calls += 1
        uuid = self._uuid_from(request.url)
        name = self.databases.get(uuid)
        if name is None:
            return self._envelope(
                status=404, success=False,
                errors=[{"code": 7404, "message": "Database not found"}],
            )
        return self._envelope(status=200, success=True, result=self._describe(uuid, name))

    def _handle_delete_database(self, request: Request, _payload: Any, _stmts: Sequence[Any]) -> Response:
        self.admin_calls += 1
        uuid = self._uuid_from(request.url)
        if uuid not in self.databases:
            return self._envelope(
                status=404, success=False,
                errors=[{"code": 7404, "message": "Database not found"}],
            )
        self.databases.pop(uuid, None)
        return self._envelope(status=200, success=True, result={"uuid": uuid, "deleting": True})

    def _uuid_from(self, url: str) -> str:
        tail = url.split("/database/", 1)[-1]
        return tail.split("/", 1)[0].split("?", 1)[0]

    def _describe(self, uuid: str, name: str) -> dict[str, Any]:
        return {
            "uuid": uuid,
            "name": name,
            "created_at": "2026-01-01T00:00:00.000000Z",
            "version": "production",
            "jurisdiction": None,
            "file_size": self.db_path.stat().st_size if uuid == self.database_id else 0,
        }

    # -- SQL execution ----------------------------------------------------
    def _statements_from(self, payload: Mapping[str, Any] | None) -> list[tuple[str, tuple]]:
        body = payload or {}
        sql = body.get("sql", "")
        params = tuple(body.get("params") or ())
        if "batch" in body:
            decoded = body["batch"]
            return [
                (str(item.get("sql", "")), tuple(item.get("params") or ()))
                for item in decoded
                if isinstance(item, Mapping) and str(item.get("sql", "")).strip()
            ]
        chunks = split_statements(str(sql))
        if not chunks:
            return []
        return [(chunks[0], params)] if len(chunks) == 1 else [(c, ()) for c in chunks]

    def _handle_raw(self, request, payload, statements):
        sql, params = statements[0]
        cursor = self._conn.execute(sql, params)
        return self._envelope(status=200, success=True, result=[{
            "success": True, "results": {
                "columns": [desc[0] for desc in cursor.description],
                "rows": [list(row) for row in cursor.fetchall()],
            },
        }])

    def _handle_query(self, request: Request, payload: Any,
                      statements: Sequence[tuple[str, tuple]]) -> Response:
        if not statements:
            return self._envelope(
                status=400, success=False,
                errors=[{"code": 10000, "message": "No SQL statements detected."}],
            )
        if len(statements) > 1:
            if self.max_batch_statements is not None and len(statements) > self.max_batch_statements:
                return self._envelope(
                    status=400, success=False,
                    errors=[{"code": 10000, "message": "Batch size exceeds the maximum allowed"}],
                )

        error = self._apply(statements)
        if error is not None:
            index, message = error
            return self._envelope(
                status=500,
                success=False,
                errors=[
                    {
                        "code": 7503,
                        "message": (
                            f"D1_EXEC_ERROR: Error in line {index + 1}: "
                            f"{_first_line(statements[index][0])}: sql error: {message}"
                        ),
                    }
                ],
            )
        return self._ok_batch(statements)

    def _apply(self, statements: Sequence[tuple[str, tuple]]) -> tuple[int, str] | None:
        """Run statements as one transaction; return ``(index, error)`` on failure."""
        failed = 0
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            for index, (sql, params) in enumerate(statements):
                failed = index
                if (
                    self.max_statement_bytes is not None
                    and len(sql.encode("utf-8")) > self.max_statement_bytes
                ):
                    raise sqlite3.OperationalError("statement exceeds the maximum SQL length")
                if is_transaction_control(sql):
                    raise sqlite3.OperationalError(
                        'near "begin": transaction control statements are not allowed'
                    )
                self._conn.execute(sql, tuple(params))
            self._conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback(self._conn)
            return (failed, str(exc))
        return None

    def _ok_batch(self, statements: Sequence[tuple[str, tuple]]) -> Response:
        results: list[dict[str, Any]] = []
        for sql, params in statements:
            rows = self.rows(sql, params) if _is_read(sql) else []
            results.append(
                {
                    "success": True,
                    "meta": {
                        "duration": 0.5,
                        "changes": self._conn.total_changes,
                        "rows_read": len(rows),
                        "rows_written": 0,
                        "served_by_primary": True,
                        "served_by": "d1kit-fake",
                    },
                    "results": rows,
                }
            )
        return self._envelope(status=200, success=True, result=results)

    def _handle_export(self, request: Request, payload: Any, _stmts: Sequence[Any]) -> Response:
        self.export_calls += 1
        bookmark = (payload or {}).get("current_bookmark")
        if not bookmark:
            return self._envelope(
                status=202,
                success=True,
                result={
                    "status": "active",
                    "type": "export",
                    "success": True,
                    "at_bookmark": f"bm-{self.export_calls}",
                    "messages": ["starting export"],
                },
            )
        filename = f"{self.database_id}.dump.sql"
        (self.root / filename).write_text("".join(self._conn.iterdump()), encoding="utf-8")
        return self._envelope(
            status=200,
            success=True,
            result={
                "status": "complete",
                "type": "export",
                "success": True,
                "at_bookmark": bookmark,
                "result": {"filename": filename, "signed_url": f"https://fake.invalid/{filename}"},
            },
        )

    # -- envelope ---------------------------------------------------------
    def _envelope(self, *, status: int, success: bool, result: Any = None,
                  errors: Sequence[Mapping[str, Any]] = (),
                  result_info: Mapping[str, Any] | None = None,
                  headers: Mapping[str, str] | None = None) -> Response:
        payload: dict[str, Any] = {
            "success": success,
            "errors": list(errors),
            "messages": [],
            "result": result if success else None,
        }
        if result_info is not None:
            payload["result_info"] = dict(result_info)
        merged = {"Content-Type": "application/json"}
        if headers:
            merged.update(headers)
        return Response(status=status, headers=merged, body=json.dumps(payload).encode("utf-8"))


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _is_read(sql: str) -> bool:
    stripped = sql.lstrip()
    head = stripped.split(None, 1)[0].lower() if stripped else ""
    return head in _READ_KEYWORDS


def _first_line(sql: str, limit: int = 90) -> str:
    lines = sql.strip().splitlines()
    return (lines[0] if lines else "")[:limit]


def migration(name: str, sql: str, *, order: int | None = None) -> Migration:
    """Build a migration in memory, without touching the filesystem."""
    return Migration.from_bytes(sql.encode("utf-8"), name=name, order_no=order)


def make_migration_dir(
    root: str | Path,
    files: Sequence[tuple[str, str]],
    *,
    journal: bool = True,
    journal_entries: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    """Write ``[(filename, sql), ...]`` under ``root``, plus ``meta/_journal.json``."""
    target = Path(root)
    target.mkdir(parents=True, exist_ok=True)
    for filename, sql in files:
        (target / filename).write_text(sql, encoding="utf-8")
    if journal:
        (target / "meta").mkdir(parents=True, exist_ok=True)
        entries = list(journal_entries) if journal_entries else [
            {"idx": index, "version": "7", "when": 1700000000000 + index,
             "tag": Path(name).stem, "breakpoints": True}
            for index, (name, _sql) in enumerate(files)
        ]
        write_journal(target, Journal(entries=tuple(JournalEntry.from_json(e) for e in entries)))
    return target
