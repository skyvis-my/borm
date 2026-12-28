"""The D1 REST client driven entirely by an in-process mock: no sockets involved."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

from d1kit import (
    ApiError,
    D1Config,
    IndeterminateError,
    MigrationHistory,
    OutcomeUnknown,
    RemoteD1Database,
    RetryPolicy,
    TransactionFailed,
    batch_sql,
    stmt,
)
from d1kit.d1 import DEFAULT_BASE_URL, parse_failed_statement_index
from d1kit.testing import migration

from ._support import NoNetworkCase

QUERY_PATH = "/query"


class ConfigTest(NoNetworkCase):
    def test_required_ids(self) -> None:
        with self.assertRaises(Exception):
            D1Config(account_id="", database_id="x", api_token="t")
        with self.assertRaises(Exception):
            D1Config(account_id="a", database_id="", api_token="t")

    def test_database_id_cannot_smuggle_a_path(self) -> None:
        for bad in ("../../x", "a b", "x?y=1"):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                D1Config(account_id="a", database_id=bad, api_token="t")

    def test_redacted_never_leaks_the_token(self) -> None:
        config = D1Config(account_id="a", database_id="b", api_token="super-secret")
        self.assertNotIn("super-secret", json.dumps(config.redacted()))
        self.assertEqual(config.redacted()["api_token"], "[redacted]")

    def test_token_callable_is_consulted_per_request(self) -> None:
        tokens = iter(["first", "second"])
        server = self.make_server()
        client = self.make_client(server, api_token=lambda: next(tokens))
        server.api_token = "first"
        client.read("SELECT 1")
        server.api_token = "second"
        # a cached token would fail here: the server now expects the rotated one
        client.read("SELECT 1")
        self.assertEqual(client.request_count, 2)


class RequestShapeTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.client = self.make_client(self.server)

    def test_query_hits_the_documented_endpoint(self) -> None:
        self.client.read("SELECT 1")
        request = self.server.requests[-1]
        self.assertEqual(request.method, "POST")
        self.assertEqual(urlparse(request.url).path,
                         f"/client/v4/accounts/{self.server.account_id}/d1/database/"
                         f"{self.server.database_id}{QUERY_PATH}")
        self.assertTrue(request.url.startswith(DEFAULT_BASE_URL))
        self.assertEqual(request.headers["Authorization"], "Bearer test-token")
        self.assertEqual(request.headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(request.body)["sql"], "SELECT 1")

    def test_params_are_bound_not_interpolated(self) -> None:
        self.client.read("SELECT ? AS v", ("it's here",))
        body = json.loads(self.server.requests[-1].body)
        self.assertEqual(body["params"], ["it's here"])

    def test_batch_is_one_request_with_a_json_statement_array(self) -> None:
        statements = [stmt("CREATE TABLE a (x INTEGER);"), stmt("INSERT INTO a VALUES (1);")]
        self.client.batch(statements)
        self.assertEqual(self.server.batch_calls, 1)
        self.assertEqual(self.server.query_calls, 0)
        body = json.loads(self.server.requests[-1].body)
        self.assertEqual(set(body), {"batch"})
        decoded = body["batch"]
        self.assertEqual([item["sql"] for item in decoded],
                         ["CREATE TABLE a (x INTEGER);", "INSERT INTO a VALUES (1);"])

    def test_batch_sql_helper_drops_empty_entries(self) -> None:
        encoded = batch_sql([stmt(" SELECT 1 "), stmt("", ()), stmt("SELECT 2;", (1,))])
        decoded = encoded
        self.assertEqual(len(decoded), 2)
        self.assertEqual(decoded[1]["params"], [1])

    def test_request_log_and_repr_are_token_free(self) -> None:
        self.client.read("SELECT 1")
        request = self.client.requests[-1]
        self.assertNotIn(self.server.api_token, repr(request))
        self.assertNotIn(self.server.api_token, repr(self.client.config))
        self.assertIsNone(request.body)
        self.assertEqual(request.redacted_headers()["Authorization"], "[redacted]")
        self.assertIsInstance(request.safe(), bool)


class ReadWriteTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.client = self.make_client(self.server)

    def test_read_returns_rows(self) -> None:
        self.client.query("CREATE TABLE t (a INTEGER, b TEXT)")
        self.client.query("INSERT INTO t VALUES (1, 'x'), (2, 'y')")
        rows = self.client.read("SELECT a, b FROM t ORDER BY a")
        self.assertEqual(rows, [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}])
        self.assertEqual(self.server.read_calls, 1)

    def test_multiple_statements_report_per_statement_results(self) -> None:
        results = self.client.query("SELECT 1 AS a; SELECT 2 AS b")
        self.assertEqual([r.rows[0] for r in results], [{"a": 1}, {"b": 2}])
        self.assertTrue(all(r.success for r in results))

    def test_sql_error_raises_api_error_with_code_and_message(self) -> None:
        with self.assertRaises(ApiError) as caught:
            self.client.query("INSERTZ INTO t VALUES (1)")
        error = caught.exception
        self.assertEqual(error.status, 500)
        self.assertIn(7503, error.codes)
        self.assertIn("syntax error", str(error))
        self.assertNotIn("test-token", repr(error))

    def test_parse_failed_statement_index(self) -> None:
        message = "D1_EXEC_ERROR: Error in line 2: INSERTZ INTO t: sql error: syntax error"
        self.assertEqual(parse_failed_statement_index(message, 3), 1)
        self.assertIsNone(parse_failed_statement_index("no line here", 3))
        self.assertIsNone(parse_failed_statement_index("Error in line 9: x", 3))


class AtomicExecTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.db = self.make_remote(self.server)
        self.history = MigrationHistory(self.db)

    def test_exec_applies_whole_batch_in_one_request(self) -> None:
        result = self.db.exec(
            self.history.ensure_table_statements()
            + [stmt("CREATE TABLE users (id INTEGER);")]
            + self.history.insert_statements(migration("0001_users", "CREATE TABLE users (id INTEGER);"))
        )
        self.assertEqual(result.outcome, "applied")
        self.assertEqual(self.server.batch_calls, 1)
        self.assertEqual(self.history.latest_order(), 1)

    def test_failing_batch_is_reported_as_not_applied(self) -> None:
        statements = [
            stmt("CREATE TABLE a (x INTEGER);"),
            stmt("INSERTZ INTO a VALUES (1);"),
        ]
        with self.assertRaises(TransactionFailed) as caught:
            self.db.exec(statements)
        result = caught.exception.result
        self.assertEqual(result.outcome, "not_applied")
        self.assertEqual(result.failed_index, 1)
        self.assertEqual(self.server.object_names() & {"a"}, set())

    def test_transaction_control_is_rejected_by_the_api(self) -> None:
        with self.assertRaises(TransactionFailed) as caught:
            self.db.exec([stmt("BEGIN;"), stmt("SELECT 1")])
        self.assertIn("transaction control", str(caught.exception).lower())

    def test_lost_response_becomes_outcome_unknown(self) -> None:
        self.server.timeout_next(commit=False, only="write")
        with self.assertRaises(OutcomeUnknown) as caught:
            self.db.exec([stmt("CREATE TABLE gone (x INTEGER);")])
        self.assertEqual(caught.exception.result.outcome, "unknown")

    def test_definite_api_error_with_500_status_is_not_treated_as_committed(self) -> None:
        self.server.fail_next(
            status=500, code=7503, message="D1_EXEC_ERROR: Error in line 1: x: sql error: syntax error"
        )
        with self.assertRaises(TransactionFailed) as caught:
            self.db.exec([stmt("SELECT 1;")])
        self.assertEqual(caught.exception.result.outcome, "not_applied")

    def test_ambiguous_500_is_unknown(self) -> None:
        self.server.fail_next(status=502, code=10000, message="Bad gateway")
        with self.assertRaises(OutcomeUnknown):
            self.db.exec([stmt("CREATE TABLE ambig (x INTEGER);")])

    def test_sequence_mode_is_explicitly_partial(self) -> None:
        db = RemoteD1Database(self.make_client(self.server), transaction_mode="sequence")
        result = db.exec_non_atomic(
            [stmt("CREATE TABLE s1 (x INTEGER);"), stmt("INSERTZ INTO s1 VALUES (1);"),
             stmt("CREATE TABLE s2 (x INTEGER);")]
        )
        self.assertEqual(result.outcome, "partial")
        self.assertEqual(result.failed_index, 1)
        self.assertIn("s1", db_all_names(db))
        self.assertNotIn("s2", db_all_names(db))

    def test_all_raises_on_failed_read(self) -> None:
        with self.assertRaises(Exception):
            self.db.all("SELECT * FROM nope_not_here")


def db_all_names(db: RemoteD1Database) -> set[str]:
    return {str(row["name"]) for row in db.all(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )}


class RetryTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.delays: list[float] = []
        self.client = self.make_client(
            self.server,
            retry=RetryPolicy(max_attempts=3, base_delay=0.5, jitter=0.0),
            sleeper=self.delays.append,
        )

    def test_read_only_select_is_retried_until_success(self) -> None:
        self.server.throttle_next(times=2, only="read")
        rows = self.client.read("SELECT 1 AS v")
        self.assertEqual(rows, [{"v": 1}])
        self.assertEqual(self.client.request_count, 3)
        self.assertEqual(self.client.retry_count, 2)
        self.assertEqual(len(self.delays), 2)

    def test_write_is_never_retried(self) -> None:
        self.server.fail_next(status=503, code=10000, message="Service Unavailable")
        with self.assertRaises(ApiError):
            self.client.query("CREATE TABLE w (x INTEGER)")
        self.assertEqual(self.client.request_count, 1)
        self.assertEqual(self.delays, [])

    def test_write_timeout_surfaces_as_indeterminate(self) -> None:
        self.server.timeout_next(commit=False, only="write")
        with self.assertRaises(IndeterminateError):
            self.client.query("CREATE TABLE w2 (x INTEGER)")
        self.assertEqual(self.client.request_count, 1)

    def test_retry_after_header_sets_the_delay(self) -> None:
        self.server.throttle_next(retry_after=1.25, only="read")
        self.client.read("SELECT 1")
        self.assertEqual(self.delays, [1.25])

    def test_backoff_grows_and_is_capped(self) -> None:
        policy = RetryPolicy(max_attempts=9, base_delay=0.1, multiplier=2.0, jitter=0.0,
                             max_delay=1.0)
        self.assertEqual(
            [round(policy.delay_before(attempt), 4) for attempt in range(1, 6)],
            [0.1, 0.2, 0.4, 0.8, 1.0],
        )

    def test_deadline_stops_retrying(self) -> None:
        now = [0.0]
        client = self.make_client(
            self.server,
            retry=RetryPolicy(max_attempts=10, base_delay=1.0, jitter=0.0, deadline=2.0),
            sleeper=lambda delay: now.__setitem__(0, now[0] + delay),
            clock=lambda: now[0],
        )
        self.server.throttle_next(times=10, only="read")
        with self.assertRaises(ApiError):
            client.read("SELECT 1")
        self.assertLess(now[0], 4.0)


class AdminTest(NoNetworkCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = self.make_server()
        self.client = self.make_client(self.server)

    def test_list_and_find(self) -> None:
        listed = self.client.list_databases()
        self.assertEqual([d["name"] for d in listed], ["bloodflow-test"])
        self.assertEqual(self.client.find_database("bloodflow-test")["uuid"],
                         self.server.database_id)
        self.assertIsNone(self.client.find_database("absent"))
        query = parse_qs(urlparse(self.server.requests[-1].url).query)
        self.assertEqual(query["per_page"], ["100"])

    def test_create_get_delete(self) -> None:
        created = self.client.create_database("scratch", jurisdiction="eu")
        self.assertEqual(created["name"], "scratch")
        self.assertEqual(self.client.get_database(created["uuid"])["name"], "scratch")
        self.client.delete_database(created["uuid"])
        with self.assertRaises(ApiError) as caught:
            self.client.get_database(created["uuid"])
        self.assertEqual(caught.exception.status, 404)
        self.assertIn(7404, caught.exception.codes)

    def test_auth_failure_is_not_retried(self) -> None:
        client = self.make_client(self.server, api_token="wrong-token")
        with self.assertRaises(ApiError) as caught:
            client.list_databases()
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(client.request_count, 1)

    def test_export_polls_until_complete(self) -> None:
        result = self.client.export(poll_interval=0.0)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(sorted(result["result"]), ["filename", "signed_url"])
        self.assertGreaterEqual(self.server.export_calls, 2)
        payloads = [json.loads(r.body) for r in self.server.requests if r.body]
        self.assertTrue(all(p.get("output_format") == "polling" for p in payloads))
        self.assertIn("current_bookmark", payloads[-1])


class RemoteHistoryTest(NoNetworkCase):
    def test_managed_history_over_mock_http(self) -> None:
        server = self.make_server()
        db = self.make_remote(server)
        history = MigrationHistory(db, clock=lambda: "2026-01-01T00:00:00+00:00")
        self.assertFalse(history.exists())
        one = migration("0001_a", "CREATE TABLE a (x INTEGER);")
        db.exec(history.ensure_table_statements() + history.insert_statements(one))
        self.assertTrue(history.exists())
        self.assertEqual([r.name for r in history.records()], ["0001_a"])
        self.assertEqual(history.records()[0].applied_at, "2026-01-01T00:00:00+00:00")

    def test_pragma_table_info_round_trip(self) -> None:
        server = self.make_server()
        db = self.make_remote(server)
        history = MigrationHistory(db, table="app_history")
        db.exec(history.ensure_table_statements())
        self.assertEqual(len(history.columns()), 8)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
