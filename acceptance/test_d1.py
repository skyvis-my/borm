"""Cross-package checks using the real Kit journal and generated Blood SQL."""
from pathlib import Path
import sqlite3
from unittest.mock import patch

from d1kit import (MigrationHistory, OutcomeUnknown, apply_plan, load_migrations,
                   plan_source, stmt, IndeterminateError)
from d1kit.tests._support import NoNetworkCase
from introspect import pull


class D1Catalog(NoNetworkCase):
    def test_journal_to_catalog(self):
        self.exercise(load_migrations(Path("fixtures/upstream/stable/sqlite")))

    def test_blood_to_catalog(self):
        self.exercise(self.migrations([
            ("0001_notices.sql", Path("build/notices.sqlite.sql").read_text()),
            ("0002_upgrade.sql", "ALTER TABLE notices ADD COLUMN seen INTEGER DEFAULT 0;"),
        ], journal=False))

    def exercise(self, source):
        server = self.make_server()
        remote = self.make_remote(server)
        local = self.local()
        for db in (remote, local):
            history = MigrationHistory(db)
            plan = plan_source(source, history, for_d1=True)
            self.assertTrue(plan.steps)
            self.assertTrue(apply_plan(plan, db, history).ok)
            self.assertFalse(plan_source(source, history, for_d1=True).steps)
        observed = pull(fetch=remote.client.raw_rows, dialect="sqlite")
        self.assertEqual([t["name"] for t in observed["tables"]], ["notices"])
        self.assertEqual(observed["tables"][0]["indexes"][0]["name"], "notices_title")
        with sqlite3.connect(self.tmp / "local.sqlite") as conn:
            self.assertEqual(observed, pull(conn))

    def test_short_batch_is_not_success(self):
        client = self.make_client(self.make_server())
        with patch.object(client, "batch", return_value=[]), self.assertRaises(OutcomeUnknown):
            client.execute_atomic([stmt("CREATE TABLE t(x)")])

    def test_write_cte_is_never_retried(self):
        server = self.make_server()
        client = self.make_client(server)
        server.timeout_next(commit=False)
        with self.assertRaises(IndeterminateError):
            client.query("WITH s AS (SELECT 1) INSERT INTO t SELECT * FROM s")
        self.assertEqual(client.request_count, 1)
