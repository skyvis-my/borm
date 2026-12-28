"""Run upstream migrations and the same behavior probes against both versions."""
import os
from pathlib import Path
import sqlite3
import unittest

import psycopg

ROOT = Path(__file__).resolve().parents[1] / "fixtures/upstream"


class Oracle(unittest.TestCase):
    def test_migrations(self):
        for dialect in ("postgresql", "sqlite"):
            for version in ("stable", "rc"):
                with self.subTest(dialect=dialect, version=version):
                    pg = dialect == "postgresql"
                    conn = (psycopg.connect(os.environ["BLOODFLOW_TEST_DSN"]) if pg
                            else sqlite3.connect(":memory:"))
                    try:
                        if pg:
                            conn.execute("CREATE SCHEMA oracle")
                            conn.execute("SET LOCAL search_path = oracle")
                        sql, = (ROOT / version / dialect).rglob("*.sql")
                        for statement in sql.read_text().split("--> statement-breakpoint"):
                            conn.execute(statement)
                        self.probe(conn, pg)
                    finally:
                        conn.rollback()
                        conn.close()

    def probe(self, conn, pg):
        bind = "%s" if pg else "?1"
        title = "Today's ?1 · $1"
        row = conn.execute(
            f"INSERT INTO notices(id,title) VALUES (1,{bind}) RETURNING *", (title,)
        ).fetchone()
        self.assertEqual(row, (1, title, None, 0))
        for values in ("1, 'duplicate'", "2, NULL"):
            conn.execute("SAVEPOINT invalid")
            with self.assertRaises(psycopg.IntegrityError if pg else sqlite3.IntegrityError):
                conn.execute(f"INSERT INTO notices(id,title) VALUES ({values})")
            conn.execute("ROLLBACK TO invalid")
            conn.execute("RELEASE invalid")
        self.assertEqual(conn.execute("SELECT count(*) FROM notices").fetchone(), (1,))
        self.assertEqual(conn.execute("UPDATE notices SET priority=1 RETURNING priority").fetchone(), (1,))
        self.assertEqual(conn.execute("DELETE FROM notices RETURNING id").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
