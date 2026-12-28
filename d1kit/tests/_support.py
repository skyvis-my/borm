"""Shared fixtures for the d1kit suite (imported by the test modules)."""

from __future__ import annotations

import socket
import tempfile
import unittest
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from d1kit import (
    D1Client,
    D1Config,
    MigrationHistory,
    RemoteD1Database,
    SqliteDatabase,
    load_migrations,
)
from d1kit.testing import FakeD1Server, ACCOUNT_ID, make_migration_dir

DATABASE_ID = "11111111-2222-3333-4444-555555555555"
API_TOKEN = "test-token"


class NoNetworkCase(unittest.TestCase):
    """Base case that hard-fails on any attempt to reach the network."""

    def setUp(self) -> None:
        super().setUp()
        self._blocked = _NetworkBlocker()
        self._blocked.install()
        self.addCleanup(self._blocked.uninstall)
        self.tmp = Path(tempfile.mkdtemp(prefix="d1kit-test-"))
        self.addCleanup(_rmtree, self.tmp)

    def migrations(self, files: Sequence[tuple[str, str]], **kwargs: Any):
        """Write ``files`` to a temp directory and load them as a source."""
        directory = make_migration_dir(self.tmp / "migrations", files, **kwargs)
        return load_migrations(directory)

    def local(self, name: str = "local.sqlite", **kwargs: Any) -> SqliteDatabase:
        db = SqliteDatabase(self.tmp / name, **kwargs)
        self.addCleanup(db.close)
        return db

    def make_server(self, **kwargs: Any) -> FakeD1Server:
        server = FakeD1Server(**kwargs)
        self.addCleanup(server.close)
        return server

    def make_client(self, server: FakeD1Server, **kwargs: Any) -> D1Client:
        config = D1Config(
            account_id=server.account_id,
            database_id=server.database_id,
            api_token=kwargs.pop("api_token", server.api_token),
        )
        kwargs.setdefault("sleeper", lambda _delay: None)
        return D1Client(config, transport=server, **kwargs)

    def make_remote(self, server: FakeD1Server, **kwargs: Any) -> RemoteD1Database:
        return RemoteD1Database(self.make_client(server, **kwargs))

    def history_for(self, db: Any, **kwargs: Any) -> MigrationHistory:
        return MigrationHistory(db, **kwargs)


class _NetworkBlocker:
    """Replaces the socket layer and urllib's opener for the duration of a test."""

    def __init__(self) -> None:
        self.saved: dict[str, Any] = {}

    def install(self) -> None:
        def refuse(*_args: Any, **_kwargs: Any):
            raise AssertionError("d1kit attempted a real network call")

        self.saved["socket.socket"] = socket.socket
        self.saved["socket.create_connection"] = socket.create_connection
        self.saved["socket.getaddrinfo"] = socket.getaddrinfo
        socket.socket = refuse  # type: ignore[misc]
        socket.create_connection = refuse  # type: ignore[assignment]
        socket.getaddrinfo = refuse  # type: ignore[assignment]
        # Guard the actual transport too, in case a code path caches the module.
        self.saved["urlopen"] = urllib.request.urlopen
        urllib.request.urlopen = refuse  # type: ignore[assignment]

    def uninstall(self) -> None:
        socket.socket = self.saved["socket.socket"]  # type: ignore[misc]
        socket.create_connection = self.saved["socket.create_connection"]  # type: ignore[assignment]
        socket.getaddrinfo = self.saved["socket.getaddrinfo"]  # type: ignore[assignment]
        urllib.request.urlopen = self.saved["urlopen"]  # type: ignore[assignment]


def _rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
