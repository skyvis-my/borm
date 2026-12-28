"""A disposable PostgreSQL cluster for the migration tests.

Everything lives in a fresh directory under ``/tmp``: its own data directory, its own unix
socket directory, a port chosen by the OS, ``trust`` auth and ``listen_addresses=''`` so the
postmaster never binds a TCP port. It cannot see, and cannot be reached by, any other server
on the machine -- in particular not one the developer is running.

The module is inert unless ``initdb``/``pg_ctl`` and psycopg 3 are all present, so the test
suite skips instead of failing on a machine without them. ``BLOODFLOW_PG_BIN`` pins which
server binaries are used, so the same tests can be run against each supported major version.
"""

from __future__ import annotations

import atexit
import os
import shutil
import socket
import tempfile
import time

TOOLS = ("initdb", "pg_ctl", "postgres")

#: Set to a directory containing the three tools to pin the server version under test.
BIN_ENV = "BLOODFLOW_PG_BIN"

#: Package-manager layouts, checked before anything on PATH.
SEARCH_DIRS = (
    "/opt/homebrew/opt",
    "/usr/local/opt",
    "/usr/lib/postgresql",
    "/usr/pgsql",
    "/Library/PostgreSQL",
    "/Applications/Postgres.app/Contents/Versions",
    "/opt/homebrew/bin",
    "/usr/local/bin",
)


def find_bin_dir() -> str | None:
    """Directory holding initdb, pg_ctl and postgres, or None.

    ``BLOODFLOW_PG_BIN`` pins the version under test; without it the newest install wins.
    """
    override = os.environ.get(BIN_ENV)
    if override:
        path = os.path.abspath(os.path.expanduser(override))
        if all(os.path.exists(os.path.join(path, t)) for t in TOOLS):
            return path
        return None
    candidates: list[str] = []
    for root in SEARCH_DIRS:
        if not os.path.isdir(root):
            continue
        if os.path.basename(root) == "bin" and all(
            os.path.exists(os.path.join(root, t)) for t in TOOLS
        ):
            candidates.append(root)
        for entry in sorted(os.listdir(root), reverse=True):  # newest version first
            for tail in ("bin", os.path.join(entry, "bin"), os.path.join(entry, "bin")):
                path = os.path.join(root, tail)
                if all(os.path.exists(os.path.join(path, t)) for t in TOOLS):
                    candidates.append(path)
    on_path = shutil.which("initdb")
    if on_path:
        candidates.append(os.path.dirname(on_path))
    for path in candidates:
        if all(os.path.exists(os.path.join(path, t)) for t in TOOLS):
            return path
    return None


def psycopg_version() -> str | None:
    try:
        import psycopg  # noqa: F401  (availability probe)
    except Exception:
        return None
    return getattr(psycopg, "__version__", "unknown")


def unsupported_reason() -> str | None:
    """Why PostgreSQL cannot be tested here, or None when it can."""
    if find_bin_dir() is None:
        pinned = os.environ.get(BIN_ENV)
        if pinned:
            return f"{BIN_ENV}={pinned} does not contain {' '.join(TOOLS)}"
        return "PostgreSQL server binaries (initdb, pg_ctl, postgres) are not installed"
    if psycopg_version() is None:
        return "psycopg 3 is not installed in this interpreter"
    return None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Cluster:
    """One throwaway postmaster."""

    def __init__(self, keep: bool = False) -> None:
        self.user = "bfmig"
        self.keep = keep
        self.root = tempfile.mkdtemp(prefix="bfpg.", dir="/tmp")
        self.data = os.path.join(self.root, "data")
        self.sock = os.path.join(self.root, "sock")
        os.makedirs(self.sock)
        self.log = os.path.join(self.root, "postmaster.log")
        self.bin = find_bin_dir()
        assert self.bin is not None, "find_bin_dir() said PostgreSQL was unavailable"
        self.port = 0
        self.started = False

    # -- lifecycle -------------------------------------------------------------
    def _run(self, argv: list[str], timeout: float = 180.0) -> str:
        import subprocess

        env = dict(os.environ, LC_ALL="C", LANG="C", PG_OPTIONS="")
        env.pop("PGHOST", None)
        env.pop("PGPORT", None)
        env.pop("PGDATA", None)
        got = subprocess.run(
            argv, capture_output=True, text=True, env=env, timeout=timeout
        )
        if got.returncode != 0:
            raise RuntimeError(
                f"{os.path.basename(argv[0])} failed ({got.returncode})\n"
                f"cmd: {' '.join(argv)}\n{got.stdout}\n{got.stderr}"
            )
        return got.stdout

    def start(self) -> "Cluster":
        if self.started:
            return self
        self._run(
            [
                os.path.join(self.bin, "initdb"),
                "-D", self.data,
                "-U", self.user,
                "-A", "trust",
                "--no-sync",
                "-E", "UTF8",
            ]
        )
        options = (
            f"-p {self._port()} -c listen_addresses= "
            f"-c unix_socket_directories={self.sock} -c fsync=off "
            f"-c synchronous_commit=off -c full_page_writes=off "
            f"-c max_connections=40 -c log_min_messages=panic"
        )
        for attempt in range(3):
            try:
                self._run(
                    [
                        os.path.join(self.bin, "pg_ctl"),
                        "-D", self.data,
                        "-l", self.log,
                        "-w", "-t", "60",
                        "-o", options,
                        "start",
                    ],
                    timeout=120,
                )
            except RuntimeError:
                if attempt == 2:
                    raise
                self.port = 0
                shutil.rmtree(self.log, ignore_errors=True)
                continue
            self.started = True
            break
        return self

    def _port(self, *, new: bool = False) -> int:
        if new or not self.port:
            self.port = _free_port()
        return self.port

    def stop(self) -> None:
        if not self.started:
            return
        self.started = False
        try:
            self._run(
                [os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-m", "fast", "-w", "stop"],
                timeout=60,
            )
        except Exception:
            pass
        if not self.keep:
            shutil.rmtree(self.root, ignore_errors=True)

    # -- databases -------------------------------------------------------------
    def dsn(self, dbname: str = "postgres") -> str:
        return (
            f"host={self.sock} port={self.port} dbname={dbname} "
            f"user={self.user} connect_timeout=15"
        )

    def connect(self, dbname: str = "postgres", **kwargs):
        import psycopg

        return psycopg.connect(self.dsn(dbname), **kwargs)

    def new_database(self, name: str | None = None) -> str:
        name = name or f"bfmig_{os.getpid()}_{next(_COUNTER):04d}"
        conn = self.connect()
        conn.autocommit = True
        conn.execute(f'CREATE DATABASE "{name}"')
        conn.close()
        return name

    def drop_database(self, name: str) -> None:
        conn = self.connect()
        conn.autocommit = True
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        for _ in range(50):
            try:
                conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
                break
            except Exception:
                time.sleep(0.1)  # backends still exiting
        conn.close()


_COUNTER = iter(range(1, 100000))

_SHARED: Cluster | None = None


def shared() -> Cluster:
    """One cluster for the whole test module, stopped when the process exits."""
    global _SHARED
    if _SHARED is None:
        _SHARED = Cluster().start()
        atexit.register(_SHARED.stop)
    return _SHARED
