"""Minimal stdlib HTTP transport used by :mod:`d1kit.d1`.

Kept separate from the D1 client so tests can substitute an in-process fake and
so no code path can silently reach the network: :class:`UrllibTransport` is the
only thing here that performs I/O, and it refuses non-TLS URLs by default.

Timeouts are reported as :class:`d1kit.errors.IndeterminateError` because a
request that timed out may still have been applied server-side.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import IndeterminateError, TransportError

__all__ = ["Request", "Response", "HttpTransport", "UrllibTransport", "SECRET_HEADER"]

SECRET_HEADER = "authorization"
DEFAULT_TIMEOUT = 30.0
DEFAULT_USER_AGENT = "d1kit/0.1 (Bloodflow D1 kit; Python stdlib)"


@dataclass(frozen=True)
class Request:
    """An HTTP request to send."""

    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes | None = None
    timeout: float = DEFAULT_TIMEOUT

    def safe(self) -> bool:
        """Whether repeating this request cannot change state."""
        return self.method.upper() in {"GET", "HEAD", "OPTIONS"}

    def redacted_headers(self) -> dict[str, str]:
        return {
            key: ("[redacted]" if key.lower() == SECRET_HEADER else value)
            for key, value in self.headers.items()
        }


@dataclass(frozen=True)
class Response:
    """An HTTP response."""

    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def content_type(self) -> str:
        for key, value in self.headers.items():
            if key.lower() == "content-type":
                return value.split(";")[0].strip().lower()
        return ""

    def json(self) -> Any:
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TransportError(
                f"response body is not valid JSON (status {self.status}): {exc}"
            ) from exc

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def header(self, name: str, default: str | None = None) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return default

    def ok(self) -> bool:
        return 200 <= self.status < 300


class HttpTransport:
    """Interface: turn a :class:`Request` into a :class:`Response`."""

    def send(self, request: Request) -> Response:  # pragma: no cover - interface
        raise NotImplementedError


class UrllibTransport(HttpTransport):
    """stdlib ``urllib`` transport with TLS enforcement and typed failures."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        allow_insecure: bool = False,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        self.timeout = timeout
        self.allow_insecure = allow_insecure
        self._opener = opener or urllib.request.build_opener()

    def send(self, request: Request) -> Response:
        if not self.allow_insecure and not request.url.lower().startswith("https://"):
            raise TransportError(
                f"refusing to send credentials over a non-TLS URL ({request.url!r}); "
                "pass allow_insecure=True only for a loopback test endpoint"
            )
        prepared = urllib.request.Request(
            request.url,
            data=request.body,
            method=request.method.upper(),
            headers=dict(request.headers),
        )
        timeout = request.timeout or self.timeout
        try:
            with self._opener.open(prepared, timeout=timeout) as handle:
                return Response(
                    status=int(getattr(handle, "status", 200) or 200),
                    headers=dict(handle.headers.items()),
                    body=handle.read(),
                )
        except urllib.error.HTTPError as exc:
            # An HTTP error still carries the server's response body/headers.
            try:
                payload = exc.read()
            except Exception:  # pragma: no cover - unreadable error body
                payload = b""
            return Response(
                status=int(exc.code), headers=dict(exc.headers.items() or {}), body=payload
            )
        except (TimeoutError, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            raise IndeterminateError(
                f"request to {request.url} did not complete ({reason!r}); the server may still "
                "have applied it, so reconcile before retrying"
            ) from exc
        except OSError as exc:  # socket-level reset mid-response
            raise IndeterminateError(
                f"connection to {request.url} broke ({exc}); reconcile before retrying"
            ) from exc

    @staticmethod
    def encode_query(params: Mapping[str, Any]) -> str:
        return urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
