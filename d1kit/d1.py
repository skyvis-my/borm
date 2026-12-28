"""Cloudflare D1 over its REST API: administration, queries and atomic batches.

Endpoints used (all under ``/client/v4``):

======================================  =========================================
``GET    /accounts/{a}/d1/database``     list / find databases
``POST   /accounts/{a}/d1/database``     create a database
``GET    /accounts/{a}/d1/database/{d}`` database details
``DELETE /accounts/{a}/d1/database/{d}`` delete a database
``POST   /accounts/{a}/d1/database/{d}/query``  query or atomic batch
``POST   /accounts/{a}/d1/database/{d}/export`` async SQL export (polled)
======================================  =========================================

A migration transaction is sent as one batch request.  D1 runs batch statements
in order inside a single SQLite transaction, so the migration SQL and its
``_bloodflow_migrations`` INSERT commit together.

Only the standard library is used, and every request goes through an injected
:class:`d1kit.http.HttpTransport`, so tests can drive the whole client without a
socket.  Behaviour against the live API is **not** verified from this repository
(see ``d1kit/README.md``, "Verified versus unverified").
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .database import BatchResult, Database, Statement, OutcomeUnknown, TransactionFailed
from .errors import (
    ApiError,
    D1KitError,
    IndeterminateError,
    SqlExecutionError,
    TransportError,
)
from .http import DEFAULT_TIMEOUT, HttpTransport, Request, Response, UrllibTransport
from .sqlsplit import leading_keyword, split_statements

__all__ = [
    "D1Client",
    "D1Config",
    "RemoteD1Database",
    "QueryResult",
    "RetryPolicy",
    "RETRYABLE_STATUS",
    "RETRYABLE_CODES",
    "batch_sql",
    "parse_failed_statement_index",
]

DEFAULT_BASE_URL = "https://api.cloudflare.com/client/v4"
#: HTTP statuses worth retrying.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504, 520, 522, 524})
#: Cloudflare error codes worth retrying (7429 = DB overloaded).
RETRYABLE_CODES = frozenset({7429, 10015})
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_FAILED_LINE_RE = re.compile(r"(?:Error in line|at line)\s+(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with jitter, capped by a total deadline."""

    max_attempts: int = 4
    base_delay: float = 0.25
    max_delay: float = 8.0
    multiplier: float = 2.0
    jitter: float = 0.2
    deadline: float | None = None

    def delay_before(self, attempt: int, retry_after: float | None = None) -> float:
        """Seconds to wait before ``attempt`` (1-based)."""
        if retry_after is not None and retry_after > 0:
            return min(retry_after, self.max_delay)
        raw = self.base_delay * (self.multiplier ** max(attempt - 1, 0))
        raw = min(raw, self.max_delay)
        spread = raw * self.jitter
        return max(0.0, raw + random.uniform(-spread, spread))


@dataclass(frozen=True)
class D1Config:
    """What you need to talk to one D1 database."""

    account_id: str
    database_id: str
    api_token: str | Callable[[], str] = field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    database_name: str | None = None
    transaction_mode: str = "batch"  # "batch" | "sequence"

    def __post_init__(self) -> None:
        if not self.account_id or not str(self.account_id).strip():
            raise D1KitError("account_id is required")
        if not self.database_id or not str(self.database_id).strip():
            raise D1KitError("database_id is required")
        if not _IDENTIFIER_RE.match(str(self.database_id)):
            raise D1KitError(
                "database_id must be a bare identifier (letters, digits, '_' or '-'), "
                "not a path or query fragment"
            )
        if not _IDENTIFIER_RE.match(str(self.account_id)):
            raise D1KitError("account_id must be a bare identifier (letters, digits, '_' or '-')")

    def token(self) -> str:
        value = self.api_token() if callable(self.api_token) else self.api_token
        if not value:
            raise D1KitError(
                "no API token available; pass api_token or a callable that returns one"
            )
        return str(value)

    def redacted(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "database_id": self.database_id,
            "database_name": self.database_name,
            "base_url": self.base_url,
            "transaction_mode": self.transaction_mode,
            "api_token": "[redacted]" if self.api_token else None,
        }


@dataclass(frozen=True)
class QueryResult:
    """One statement's response from D1."""

    success: bool
    rows: tuple[dict[str, Any], ...] = ()
    meta: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def changes(self) -> int:
        return int(self.meta.get("changes", 0) or 0)

    @property
    def duration_ms(self) -> float:
        return float(self.meta.get("duration", 0.0) or 0.0)


def _envelope_error(payload: Mapping[str, Any], *, status: int, method: str, url: str,
                    retry_after: float | None) -> ApiError:
    errors = payload.get("errors") or []
    normalised = [
        e if isinstance(e, dict) else {"code": 0, "message": str(e)}
        for e in errors
        if isinstance(e, (dict, str))
    ]
    messages = [str(e.get("message", e)) for e in normalised]
    code = next((int(e.get("code", 0)) for e in normalised if e.get("code")), None)
    detail = "; ".join(m for m in messages if m) or f"HTTP {status}"
    return ApiError(
        f"D1 API call failed ({method} {url}): {detail}",
        status=status,
        method=method,
        url=_strip_query(url),
        errors=normalised,
        retry_after=retry_after,
    )


def _strip_query(url: str) -> str:
    return url.split("?", 1)[0]


#: Statements D1 can replay on its own because they cannot change data.
_READONLY_KEYWORDS = frozenset({"select", "explain"})


def _read_only(sql: str) -> bool:
    """True when every statement in ``sql`` is read-only."""
    statements = split_statements(sql)
    if not statements:
        return False
    return all(leading_keyword(statement) in _READONLY_KEYWORDS for statement in statements)


def batch_sql(statements: Sequence[Statement]) -> list[dict[str, Any]]:
    """Build the array for the D1 query endpoint's batch field."""
    return [{"sql": sql, "params": list(params)} for sql, params in statements if sql.strip()]


def parse_failed_statement_index(message: str, count: int) -> int | None:
    """Extract the failing statement index from a D1 batch error message."""
    match = _FAILED_LINE_RE.search(message or "")
    if not match:
        return None
    index = int(match.group(1)) - 1
    if index < 0 or (count and index >= count):
        return None
    return index


class D1Client:
    """Thin, retry-aware Cloudflare D1 REST client."""

    def __init__(
        self,
        config: D1Config,
        *,
        transport: HttpTransport | None = None,
        retry: RetryPolicy = RetryPolicy(),
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = "d1kit/0.1",
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.transport = transport or UrllibTransport(timeout=timeout)
        self.retry = retry
        self.timeout = timeout
        self.user_agent = user_agent
        self._sleep = sleeper
        self._clock = clock
        self.requests: list[Request] = []  # auditable log; headers may be large
        self.request_count = 0
        self.retry_count = 0

    # -- plumbing ---------------------------------------------------------
    def _url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        url = f"{self.config.base_url.rstrip('/')}{path}"
        if params:
            query = UrllibTransport.encode_query(params)
            if query:
                url = f"{url}?{query}"
        return url

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Any = None,
        params: Mapping[str, Any] | None = None,
        accept: str = "application/json",
        safe: bool | None = None,
    ) -> Response:
        token = self.config.token()
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": self.user_agent,
            "Accept": accept,
        }
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        url = self._url(path, params)
        is_safe = method.upper() in {"GET", "HEAD"} if safe is None else safe
        request = Request(
            method=method.upper(), url=url, headers=headers, body=body, timeout=self.timeout
        )
        started = self._clock()
        last_error: Exception | None = None
        retry_after: float | None = None
        for attempt in range(1, self.retry.max_attempts + 1):
            self.requests.append(Request(request.method, request.url, request.redacted_headers()))
            self.request_count += 1
            try:
                response = self.transport.send(request)
            except IndeterminateError as exc:
                # A read can be replayed; a write may or may not have been applied,
                # so it is surfaced to the caller instead of being retried blindly.
                if not is_safe:
                    raise
                last_error = exc
                retry_after = None
            else:
                retry_after = _parse_retry_after(response.header("retry-after"))
                if not self._should_retry(response, is_safe=is_safe):
                    return response
                last_error = _response_error(response, method=method, url=url,
                                             retry_after=retry_after)
            if attempt >= self.retry.max_attempts:
                break
            if self.retry.deadline is not None and (self._clock() - started) >= self.retry.deadline:
                break
            delay = self.retry.delay_before(attempt, retry_after)
            if self.retry.deadline is not None:
                delay = min(delay, max(self.retry.deadline - (self._clock() - started), 0.0))
            self.retry_count += 1
            self._sleep(delay)
        if isinstance(last_error, ApiError):
            raise last_error
        if last_error is not None:
            raise last_error
        raise TransportError(f"{method} {url} produced no response")  # pragma: no cover

    def _should_retry(self, response: Response, *, is_safe: bool) -> bool:
        """Only replay reads: a replayed write can double-apply."""
        if not is_safe:
            return False
        if response.status in RETRYABLE_STATUS:
            return True
        return response.status >= 400 and _has_retryable_code(response)

    # -- reads ------------------------------------------------------------
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[QueryResult]:
        """Run one or more ``;``-separated statements and return per-statement results.

        Read-only SQL is retryable (D1 itself retries it); anything that can
        write is sent once, because a replayed write may land twice.
        """
        payload = {"sql": sql, "params": list(params)}
        data = self._json("POST", f"/accounts/{self.config.account_id}/d1/database/"
                                  f"{self.config.database_id}/query", payload=payload,
                          safe=_read_only(sql))
        return _to_results(data)

    def read(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Read helper returning the first statement's rows."""
        results = self.query(sql, params)
        return list(results[0].rows) if results else []

    def raw_rows(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        """Read one statement as positional rows, preserving SQL column order."""
        path = f"/accounts/{self.config.account_id}/d1/database/{self.config.database_id}/raw"
        data = self._json("POST", path, payload={"sql": sql, "params": list(params)}, safe=_read_only(sql))
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], Mapping):
            raise D1KitError("Expected one D1 raw response")
        result = data[0].get("results")
        if data[0].get("success") is False or not isinstance(result, Mapping):
            raise D1KitError("D1 raw query failed")
        columns, rows = result.get("columns"), result.get("rows")
        if not isinstance(columns, list) or not isinstance(rows, list) or any(
            not isinstance(row, list) or len(row) != len(columns) for row in rows
        ):
            raise D1KitError("Malformed D1 raw result")
        return [tuple(row) for row in rows]

    def batch(self, statements: Sequence[Statement]) -> list[QueryResult]:
        """Send statements as one atomic batch (one D1 transaction)."""
        if not statements:
            return []
        payload = {"batch": batch_sql(statements)}
        if not payload["batch"]:
            return []
        data = self._json("POST", f"/accounts/{self.config.account_id}/d1/database/"
                                  f"{self.config.database_id}/query", payload=payload, safe=False)
        return _to_results(data)

    def _json(self, method: str, path: str, *, payload: Any = None,
              params: Mapping[str, Any] | None = None, safe: bool | None = None) -> Any:
        response = self._request(method, path, payload=payload, params=params, safe=safe)
        body = response.json()
        if not response.ok():
            raise _response_error(response, method=method, url=path,
                                  retry_after=_parse_retry_after(response.header("retry-after")))
        if not isinstance(body, Mapping):
            raise ApiError(
                f"unexpected D1 API response type {type(body).__name__}",
                status=response.status, method=method, url=path,
            )
        if body.get("success") is False:
            raise _envelope_error(
                body, status=response.status, method=method, url=path, retry_after=None
            )
        return body.get("result")

    # -- administration ---------------------------------------------------
    def list_databases(self, *, name: str | None = None, page: int = 1,
                       per_page: int = 100) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if name:
            params["name"] = name
        result = self._json(
            "GET", f"/accounts/{self.config.account_id}/d1/database", params=params, safe=True
        )
        if isinstance(result, Mapping):
            return list(result.get("databases", []))
        return list(result or [])

    def find_database(self, name: str) -> dict[str, Any] | None:
        for database in self.list_databases(name=name):
            if database.get("name") == name:
                return database
        return None

    def get_database(self, database_id: str | None = None) -> dict[str, Any]:
        target = database_id or self.config.database_id
        result = self._json(
            "GET", f"/accounts/{self.config.account_id}/d1/database/{target}", safe=True
        )
        return dict(result or {})

    def create_database(self, name: str, *, jurisdiction: str | None = None,
                        location_hint: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if jurisdiction:
            payload["jurisdiction"] = jurisdiction
        if location_hint:
            payload["primary_location_hint"] = location_hint
        result = self._json(
            "POST", f"/accounts/{self.config.account_id}/d1/database", payload=payload, safe=False
        )
        return dict(result or {})

    def delete_database(self, database_id: str) -> dict[str, Any]:
        result = self._json(
            "DELETE",
            f"/accounts/{self.config.account_id}/d1/database/{database_id}",
            safe=False,
        )
        return dict(result or {})

    def export(self, *, bookmark: str | None = None, timeout: float = 120.0,
               poll_interval: float = 1.0, dump_options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Start or continue a SQL export, polling until it completes.

        Export is a stateful job: the first call without ``bookmark`` starts it and
        returns ``status="active"`` plus an ``at_bookmark``; subsequent calls pass
        that bookmark to poll.  This loop keeps polling until ``complete``/``error``
        or ``timeout`` elapses, so an interrupted export is never mistaken for one
        that finished.
        """
        path = (f"/accounts/{self.config.account_id}/d1/database/"
                f"{self.config.database_id}/export")
        deadline = self._clock() + timeout
        current = bookmark
        last: dict[str, Any] = {}
        while True:
            payload: dict[str, Any] = {"output_format": "polling"}
            if current:
                payload["current_bookmark"] = current
            if dump_options:
                payload["dump_options"] = dict(dump_options)
            result = self._json("POST", path, payload=payload, safe=False)
            last = dict(result or {})
            status = str(last.get("status", ""))
            if status in {"complete", "error"}:
                return last
            current = last.get("at_bookmark") or current
            if self._clock() >= deadline:
                raise D1KitError(
                    f"D1 export did not finish within {timeout}s (last status {status!r}); "
                    "resume it by passing the returned at_bookmark"
                )
            self._sleep(poll_interval)

    # -- write transaction ------------------------------------------------
    def execute_atomic(self, statements: Sequence[Statement], *, context: str = "") -> BatchResult:
        """Apply ``statements`` as one D1 batch; raise on failure or lost response."""
        statements = [entry for entry in statements if entry[0].strip()]
        if not statements:
            return BatchResult("applied", 0)
        started = time.monotonic()
        try:
            results = self.batch(statements)
        except ApiError as exc:
            if _may_have_committed(exc):
                raise OutcomeUnknown(
                    BatchResult(
                        "unknown",
                        len(statements),
                        error=str(exc),
                        duration_ms=round((time.monotonic() - started) * 1000, 3),
                    ),
                    context=context,
                ) from exc
            index = parse_failed_statement_index(str(exc), len(statements))
            raise TransactionFailed(
                BatchResult(
                    "not_applied",
                    len(statements),
                    failed_index=index,
                    error=str(exc),
                    duration_ms=round((time.monotonic() - started) * 1000, 3),
                ),
                context=context,
            ) from exc
        except IndeterminateError as exc:
            raise OutcomeUnknown(
                BatchResult(
                    "unknown",
                    len(statements),
                    error=str(exc),
                    duration_ms=round((time.monotonic() - started) * 1000, 3),
                ),
                context=context,
            ) from exc

        duration = round((time.monotonic() - started) * 1000, 3)
        for index, result in enumerate(results):
            if not result.success:
                raise TransactionFailed(
                    BatchResult(
                        "not_applied",
                        len(statements),
                        failed_index=index,
                        error=result.error or "D1 reported a failed statement",
                        duration_ms=duration,
                        meta=result.meta,
                    ),
                    context=context,
                )
        if len(results) != len(statements):
            raise OutcomeUnknown(BatchResult("unknown", len(statements),
                error="Incomplete D1 batch response", duration_ms=duration), context=context)
        meta = dict(results[-1].meta)
        return BatchResult("applied", len(statements), duration_ms=duration, meta=meta)


def _may_have_committed(exc: ApiError) -> bool:
    """True when an API error says nothing about whether the write landed."""
    text = str(exc).lower()
    definite = (
        "d1_exec_error",
        "d1_error",
        "error in line",
        "sql error",
        "syntax error",
        "constraint failed",
        "no such table",
        "already exists",
    )
    if any(marker in text for marker in definite):
        # The database rejected the statement, so the batch rolled back.
        return False
    if 400 <= exc.status < 500:
        return False
    if exc.status in {500, 502, 503, 504, 520, 522, 524}:
        return True
    return any(
        needle in text
        for needle in (
            "network connection lost",
            "overloaded",
            "timeout",
            "timed out",
            "reset",
            "transient issue",
            "object to be reset",
        )
    )


def _has_retryable_code(response: Response) -> bool:
    try:
        body = response.json()
    except D1KitError:
        return False
    if not isinstance(body, Mapping):
        return False
    for entry in body.get("errors") or []:
        if isinstance(entry, Mapping) and int(entry.get("code", 0) or 0) in RETRYABLE_CODES:
            return True
    return False


def _response_error(response: Response, *, method: str, url: str,
                    retry_after: float | None) -> ApiError:
    try:
        body = response.json()
    except D1KitError:
        body = None
    if isinstance(body, Mapping):
        return _envelope_error(body, status=response.status, method=method, url=url,
                               retry_after=retry_after)
    return ApiError(
        f"D1 API call failed ({method} {url}): HTTP {response.status} "
        f"{response.text()[:200]}",
        status=response.status,
        method=method,
        url=_strip_query(url),
        retry_after=retry_after,
    )


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _to_results(payload: Any) -> list[QueryResult]:
    if payload is None:
        return []
    items = payload if isinstance(payload, list) else [payload]
    results: list[QueryResult] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        rows = item.get("results") or []
        normalised = tuple(r if isinstance(r, Mapping) else {"value": r} for r in rows)
        error = item.get("error")
        if error is None and item.get("success") is False:
            error = str((item.get("messages") or ["unnamed D1 failure"])[0])
        results.append(
            QueryResult(
                success=bool(item.get("success", error is None)),
                rows=tuple(dict(row) for row in normalised),
                meta=dict(item.get("meta") or {}),
                error=str(error) if error is not None else None,
            )
        )
    return results


class RemoteD1Database(Database):
    """``Database`` adapter so planning and applying work identically remote/local."""

    def __init__(self, client: D1Client, *, transaction_mode: str | None = None) -> None:
        self.client = client
        self.label = f"d1:{client.config.database_id}"
        self.transaction_mode = transaction_mode or client.config.transaction_mode

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        results = self.client.query(sql, params)
        if not results:
            return []
        if not results[0].success:
            raise SqlExecutionError(
                results[0].error or "D1 query failed", sql=sql.splitlines()[0][:120]
            )
        return [dict(row) for row in results[0].rows]

    def exec(self, statements: Sequence[Statement]) -> BatchResult:
        if self.transaction_mode == "sequence":
            return self._exec_sequence(statements)
        return self.client.execute_atomic(statements, context=self.label)

    def exec_non_atomic(self, statements: Sequence[Statement]) -> BatchResult:
        """One request per statement: no rollback guarantee across the list."""
        return self._exec_sequence(statements)

    def _exec_sequence(self, statements: Sequence[Statement]) -> BatchResult:
        """One request per statement.

        Fallback for endpoints that reject batch payloads.

        Not atomic: the first failure leaves earlier statements committed, which is
        reported as ``outcome="partial"`` so callers reconcile instead of assuming a
        clean rollback.
        """
        started = time.monotonic()
        statements = [entry for entry in statements if entry[0].strip()]
        for index, (sql, params) in enumerate(statements):
            try:
                results = self.client.query(sql, params)
            except (ApiError, IndeterminateError) as exc:
                outcome = "unknown" if isinstance(exc, IndeterminateError) else "partial"
                return BatchResult(
                    outcome,
                    len(statements),
                    failed_index=index,
                    error=str(exc),
                    duration_ms=round((time.monotonic() - started) * 1000, 3),
                )
            if not results or not results[0].success:
                return BatchResult(
                    "partial",
                    len(statements),
                    failed_index=index,
                    error=(results[0].error if results else "no result returned"),
                    duration_ms=round((time.monotonic() - started) * 1000, 3),
                )
        return BatchResult("applied", len(statements),
                           duration_ms=round((time.monotonic() - started) * 1000, 3))
