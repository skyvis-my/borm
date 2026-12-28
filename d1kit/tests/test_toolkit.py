"""Helpers around the edges: transport plumbing, local introspection, recovery reports."""

from __future__ import annotations

import json
import socket
import unittest
import urllib.error

import d1kit
from d1kit import (
    BatchResult,
    IndeterminateError,
    MigrationHistory,
    Request,
    Response,
    UrllibTransport,
    detect_inconsistencies,
    exec_sequential,
    local_info,
    object_names_in_db,
    reconcile,
    require_consistent,
    stmt,
    table_names,
)
from d1kit.database import MAX_STATEMENTS_PER_BATCH, TransactionFailed
from d1kit.errors import AtomicityViolation
from d1kit.testing import migration

from ._support import NoNetworkCase


class FakeOpener:
    """Stand-in for ``urllib.request.OpenerDirector``."""

    def __init__(self, *, error: Exception | None = None, payload: bytes = b"{}",
                 status: int = 200) -> None:
        self.error = error
        self.payload = payload
        self.status = status
        self.seen: list = []

    def open(self, request, timeout=None):
        self.seen.append((request, timeout))
        if self.error is not None:
            raise self.error

        class Handle:
            headers = {"Content-Type": "application/json"}

            def __init__(self, body: bytes, status: int) -> None:
                self._body = body
                self.status = status

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        return Handle(self.payload, self.status)


class TransportTest(NoNetworkCase):
    def test_success_becomes_a_response(self) -> None:
        opener = FakeOpener(payload=json.dumps({"success": True}).encode())
        transport = UrllibTransport(opener=opener)
        response = transport.send(Request("POST", "https://api.test/x", body=b"{}"))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.ok())
        self.assertEqual(response.json(), {"success": True})
        self.assertEqual(response.content_type, "application/json")

    def test_timeout_maps_to_indeterminate(self) -> None:
        transport = UrllibTransport(opener=FakeOpener(error=socket.timeout("timed out")))
        with self.assertRaises(IndeterminateError) as caught:
            transport.send(Request("GET", "https://api.test/x"))
        self.assertIn("reconcile", str(caught.exception))

    def test_url_error_maps_to_indeterminate(self) -> None:
        transport = UrllibTransport(
            opener=FakeOpener(error=urllib.error.URLError("connection reset by peer"))
        )
        with self.assertRaises(IndeterminateError):
            transport.send(Request("GET", "https://api.test/x"))

    def test_http_error_still_returns_the_envelope(self) -> None:
        body = json.dumps({"success": False, "errors": [{"code": 7404, "message": "nope"}]}).encode()
        error = urllib.error.HTTPError("https://api.test/x", 404, "Not Found",
                                       {"Content-Type": "application/json"},
                                       _Reader(body))
        transport = UrllibTransport(opener=FakeOpener(error=error))
        response = transport.send(Request("GET", "https://api.test/x"))
        self.assertEqual(response.status, 404)
        self.assertFalse(response.ok())
        self.assertEqual(response.json()["errors"][0]["code"], 7404)
        self.assertEqual(response.header("content-type"), "application/json")
        self.assertIsNone(response.header("missing"))

    def test_insecure_requires_opt_in(self) -> None:
        with self.assertRaises(d1kit.TransportError):
            UrllibTransport().send(Request("GET", "http://api.test/x"))
        opener = FakeOpener()
        UrllibTransport(allow_insecure=True, opener=opener).send(
            Request("GET", "http://api.test/x")
        )
        self.assertEqual(len(opener.seen), 1)

    def test_encode_query_skips_none(self) -> None:
        query = UrllibTransport.encode_query({"page": 2, "name": "a b", "skip": None})
        self.assertIn("page=2", query)
        self.assertIn("name=a+b", query)
        self.assertNotIn("skip", query)


class _Reader:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def close(self) -> None:
        pass


class ResponseTest(unittest.TestCase):
    def test_json_on_bad_payload_raises(self) -> None:
        from d1kit.errors import D1KitError

        with self.assertRaises(D1KitError):
            Response(status=200, body=b"not json").json()

    def test_text_handles_missing_body(self) -> None:
        self.assertEqual(Response(status=204).text(), "")

    def test_request_safe_and_redaction(self) -> None:
        request = Request("GET", "https://x/y", headers={"Authorization": "Bearer secret"})
        self.assertTrue(request.safe())
        self.assertEqual(request.redacted_headers()["Authorization"], "[redacted]")
        self.assertNotIn("secret", repr(request.redacted_headers()))


class LocalIntrospectionTest(NoNetworkCase):
    def test_helpers_report_the_database(self) -> None:
        db = self.local()
        db.exec([stmt("CREATE TABLE t (a INTEGER);"), stmt("CREATE INDEX t_a ON t (a);")])
        self.assertEqual(table_names(db), {"t"})
        self.assertEqual(object_names_in_db(db), {("table", "t"), ("index", "t_a")})
        info = local_info(db)
        self.assertEqual(info.tables, ("t",))
        self.assertEqual(info.path, str(db.path))
        self.assertIn(info.journal_mode, {"delete", "wal", "memory", "journal"})
        self.assertEqual(info.user_version, 0)

    def test_parent_directory_is_created(self) -> None:
        db = d1kit.open_local(self.tmp / "deep" / "nested" / "x.sqlite")
        self.addCleanup(db.close)
        self.assertTrue(db.path.exists())

    def test_changes_counter(self) -> None:
        db = self.local()
        db.exec([stmt("CREATE TABLE t (a INTEGER);")])
        before = db.changes()
        db.exec([stmt("INSERT INTO t VALUES (1), (2);")])
        self.assertEqual(db.changes() - before, 2)


class ExecSequentialTest(NoNetworkCase):
    def test_groups_run_in_order_and_stop_at_failure(self) -> None:
        db = self.local()
        history = MigrationHistory(db)
        groups = [
            history.ensure_table_statements(),
            [stmt("CREATE TABLE ok (x INTEGER);")],
            [stmt("INSERTZ INTO ok VALUES (1);")],
            [stmt("CREATE TABLE never (x INTEGER);")],
        ]
        with self.assertRaises(TransactionFailed):
            exec_sequential(db, groups)
        self.assertEqual(table_names(db), {d1kit.DEFAULT_HISTORY_TABLE, "ok"})
        self.assertNotIn("never", table_names(db))

    def test_collects_results_when_not_stopping(self) -> None:
        db = self.local()
        results = exec_sequential(
            db,
            [[stmt("CREATE TABLE a (x INTEGER);")], [stmt("BROKENZ;")]],
            stop_on_error=False,
        )
        self.assertEqual(len(results), 2)
        self.assertIsInstance(results[1], BatchResult)
        self.assertEqual(results[1].outcome, "not_applied")

    def test_batch_limit_constant_is_sane(self) -> None:
        self.assertGreaterEqual(MAX_STATEMENTS_PER_BATCH, 1)


class ReconcileTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.db = self.local()
        self.history = MigrationHistory(self.db)

    def test_states_and_summary(self) -> None:
        applied = migration("0001_a", "CREATE TABLE a (x INTEGER);")
        pending = migration("0002_b", "CREATE TABLE b (x INTEGER);")
        self.db.exec(
            self.history.ensure_table_statements()
            + [stmt(applied.statements[0])]
            + self.history.insert_statements(applied)
        )
        report = reconcile(self.db, self.history, [applied, pending])
        self.assertEqual(report.committed, ("0001_a",))
        self.assertEqual(report.not_committed, ("0002_b",))
        self.assertEqual(report.target, self.db.label)
        self.assertEqual(report.history_table, d1kit.DEFAULT_HISTORY_TABLE)
        require_consistent(report)
        by_name = report.by_name()
        self.assertTrue(by_name["0001_a"].checksum_matches)
        self.assertEqual(by_name["0001_a"].present_objects, (("table", "a"),))

    def test_inconsistent_objects_stop_the_run(self) -> None:
        orphan = migration("0003_c", "CREATE TABLE c (x INTEGER);")
        self.db.exec([stmt(orphan.statements[0])])
        report = reconcile(self.db, self.history, [orphan])
        self.assertEqual(report.inconsistent, ("0003_c",))
        with self.assertRaises(AtomicityViolation):
            require_consistent(report)
        problems = detect_inconsistencies(self.db, self.history, [orphan])
        self.assertTrue(any("without a history row" in p for p in problems), problems)

    def test_healthy_database_has_no_problems(self) -> None:
        one = migration("0001_a", "CREATE TABLE a (x INTEGER);")
        self.db.exec(
            self.history.ensure_table_statements()
            + [stmt(one.statements[0])]
            + self.history.insert_statements(one)
        )
        self.assertEqual(detect_inconsistencies(self.db, self.history, [one]), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
