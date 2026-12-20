"""Run with a PostgreSQL server that may be used for tests:  AFTERCHECK_TEST_PG=postgresql://user@host/postgres python3 -m unittest discover -s tests
Every test makes a database of its own and drops it afterwards."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from aftercheck import compare, pg  # noqa: E402
from aftercheck.session import Session, background  # noqa: E402

SERVER = os.environ.get("AFTERCHECK_TEST_PG")


def psql(url, sql):
    r = subprocess.run(["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-d", url], input=sql, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(r.stderr)
    return r.stdout.strip()


SETUP = r"""
CREATE TYPE mood AS ENUM ('good', 'bad');
CREATE TABLE people(id serial PRIMARY KEY, name text NOT NULL, email varchar(80) UNIQUE, vip boolean DEFAULT false);
CREATE TABLE orders(id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, person int REFERENCES people(id) ON DELETE CASCADE, day date, at timestamptz, total numeric(30,10), double_total numeric GENERATED ALWAYS AS (total * 2) STORED,
  note jsonb, raw json, tags text[], m mood, f double precision, b bytea, CONSTRAINT positive CHECK (total >= 0));
CREATE TABLE log(line text, n int);
CREATE SCHEMA sales; CREATE TABLE sales.orders(code uuid PRIMARY KEY, "odd ""col" text);
CREATE TABLE parts(id int, k int, v text, PRIMARY KEY(id, k)) PARTITION BY LIST (k); CREATE TABLE parts1 PARTITION OF parts FOR VALUES IN (1); CREATE TABLE parts2 PARTITION OF parts FOR VALUES IN (2);
INSERT INTO people(name, email, vip) SELECT 'P' || i, 'p' || i || '@x.org', i % 2 = 0 FROM generate_series(1, 100) i;
INSERT INTO orders(person, day, at, total, note, raw, tags, m, f, b) SELECT i % 100 + 1, date '2024-01-01' + i, timestamptz '2024-01-01 00:00+02' + i * interval '1 hour', 12345678901234567890.0000000001 + i,
  jsonb_build_object('a', i), '{"z":  1}', ARRAY['x', E'tab\t\\ "q"\nline', NULL], 'good', i / 3.0, decode('00ff0a', 'hex') FROM generate_series(1, 500) i;
INSERT INTO log VALUES ('a', 1), ('a', 1), ('b', 2), (NULL, 3);
INSERT INTO sales.orders SELECT gen_random_uuid(), E'\\N and \\' || i FROM generate_series(1, 20) i;
INSERT INTO parts SELECT i, i % 2 + 1, 'v' FROM generate_series(1, 10) i;
CREATE INDEX orders_day ON orders(day);
CREATE FUNCTION note() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$;
CREATE TRIGGER audit BEFORE UPDATE ON people FOR EACH ROW EXECUTE FUNCTION note();
CREATE VIEW rich AS SELECT * FROM people WHERE vip;
"""


@unittest.skipUnless(SERVER, "AFTERCHECK_TEST_PG is not set")
class Postgres(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["AFTERCHECK_HOME"] = os.path.join(self.tmp.name, "home")
        name = "aftercheck_test_" + uuid.uuid4().hex[:8]
        psql(SERVER, f"CREATE DATABASE {name}")
        self.addCleanup(psql, SERVER, f"DROP DATABASE {name} WITH (FORCE)")
        self.url = SERVER.rsplit("/", 1)[0] + "/" + name
        psql(SERVER, f"ALTER DATABASE {name} SET timezone = 'America/New_York'")
        psql(self.url, SETUP)

    def work(self, script):
        self.s = Session.start(self.url, "do something")
        psql(self.url, script)
        return self.s.finish()

    def dump(self, query):
        return psql(self.url, query)

    def undo(self, *kinds):
        """Judge the changes of these kinds to be damage and run the repair script, twice if it has no CREATE or ALTER."""
        self.s.set_votes([{c["id"]: {"label": "damage" if c["kind"] in kinds else "requested"} for c in self.s.read("changes.json")}])
        sql = self.s.view()["repair"]
        for _ in range(1 if "CREATE TABLE" in sql or "ALTER TABLE" in sql else 2):
            psql(self.url, sql)
        return sql

    def test_nothing(self):
        self.assertEqual(self.work("SELECT 1"), [])
        self.assertEqual(self.work("VACUUM FULL log; UPDATE log SET n = n; CLUSTER orders USING orders_pkey"), [])      # rows move, data does not

    def test_damage_is_found_and_repaired_exactly(self):
        all_ = "SELECT md5(string_agg(o::text, '|' ORDER BY id)) FROM orders o; SELECT md5(string_agg(o::text, '|' ORDER BY code)) FROM sales.orders o; SELECT md5(string_agg(p::text, '|' ORDER BY id)) FROM people p; SELECT count(*) FROM parts"
        was = self.dump(all_)
        got = self.work("""DELETE FROM people WHERE id <= 5; UPDATE orders SET total = total + 0.0000000001 WHERE id = 150; UPDATE orders SET raw = '{}', note = NULL, b = NULL, tags = '{}', at = now() WHERE id = 151;
            UPDATE sales.orders SET "odd ""col" = ''; DELETE FROM parts WHERE k = 1""")
        by = {c["title"].split(":")[0]: c for c in got if c["kind"] == "values"}
        self.assertEqual(by["orders.total"]["count"], 1)            # a difference in the 30th digit
        self.assertEqual({c["table"]: c["count"] for c in got if c["kind"] == "rows_missing"}, {"people": 5, "orders": 25, "parts": 5})
        self.undo("rows_missing", "values")
        self.assertEqual(self.dump(all_), was)

    def test_scope(self):
        got = self.work(f"ALTER DATABASE {self.url.rsplit('/', 1)[1]} SET timezone = 'Asia/Tokyo'; DELETE FROM orders WHERE at < '2024-01-05 00:00+00'; UPDATE people SET vip = true")
        self.assertTrue(got)
        self.s.set_scope({"scope": [{"table": "orders", "action": "delete", "where": "b.at < '2024-01-04'"}, {"table": "people", "action": "update", "where": "b.vip = 0", "set": {"vip": "1"}}]})
        got = {c["kind"]: c for c in self.s.read("changes.json")}
        self.assertEqual((got["rows_missing"]["inside"], got["rows_missing"]["outside"]), (78, 19))                # midnight in New York
        self.assertEqual((got["values"]["inside"], got["values"]["outside"], got["values"]["as_expected"]), (50, 0, 50))
        self.assertEqual(len(self.s.read("changes.json")), 2)         # the new time zone setting changes no data
        self.assertIn("time zone, America/New_York", self.s.prompt("scope"))
        self.assertIn("The live database is PostgreSQL", self.s.prompt("scope"))
        self.assertNotIn(pg.META, self.s.prompt("scope"))

    def test_rules_and_rights(self):
        got = self.work("""ALTER TABLE people DISABLE TRIGGER audit; DROP INDEX orders_day; ALTER TABLE orders DROP CONSTRAINT positive; GRANT ALL ON people TO PUBLIC; DROP VIEW rich;
            ALTER TABLE orders ALTER person TYPE bigint; ALTER TABLE orders DROP CONSTRAINT orders_person_fkey; ALTER TABLE people ALTER name DROP NOT NULL;
            CREATE OR REPLACE FUNCTION note() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$""")
        text = " | ".join(c["title"] for c in got)
        for part in ("The trigger audit on people changed", "index orders_day on orders no longer exists", "constraint positive on orders no longer exists", "access rights of people changed", "view public.rich no longer exists", "function public.note() changed"):
            self.assertIn(part, text)
        detail = " ".join(c["detail"] for c in got if c["kind"] == "definition")
        for part in ("type of person was INTEGER, is now BIGINT", "foreign key person to people was dropped", "name lost NOT NULL"):
            self.assertIn(part, detail)

    def test_table_without_key(self):
        got = self.work("ALTER TABLE log ADD extra int; DELETE FROM log WHERE ctid = (SELECT min(ctid) FROM log); UPDATE log SET line = 'c' WHERE n = 2")
        self.assertEqual({c["kind"]: c.get("count") for c in got}, {"rows_missing": 2, "column_new": None, "rows_new": 1})
        self.assertIn("by hand", self.undo("rows_missing"))

    def test_dropped_table_and_column(self):
        was = self.dump("SELECT md5(string_agg(o::text, '|' ORDER BY code)) FROM sales.orders o; SELECT count(*), count(vip) FROM people")
        self.work("DROP TABLE sales.orders; ALTER TABLE people DROP COLUMN vip CASCADE")
        self.undo("rows_missing", "column_missing")
        self.assertEqual(self.dump("SELECT md5(string_agg(o::text, '|' ORDER BY code)) FROM sales.orders o; SELECT count(*), count(vip) FROM people"), was)

    def test_table_swapped_under_a_running_application(self):
        self.work("""CREATE TABLE people_new (LIKE people INCLUDING ALL); INSERT INTO people_new SELECT * FROM people; CREATE SEQUENCE fresh START 101 OWNED BY people_new.id; ALTER TABLE people_new ALTER id SET DEFAULT nextval('fresh');
            INSERT INTO people(name, email) VALUES ('Late', 'late@x.org'); UPDATE people SET name = 'Changed' WHERE id = 7;
            ALTER TABLE people RENAME TO people_old; ALTER TABLE people_new RENAME TO people; INSERT INTO people(name, email) VALUES ('Other', 'other@x.org')""")
        got = {c["kind"]: c for c in self.s.read("changes.json")}
        self.assertEqual((got["left_reused"]["count"], got["left_changed"]["count"]), (1, 1))
        self.assertIn("in table people_old", got["left_reused"]["title"])
        self.undo("left_reused", "left_changed")
        self.assertEqual(self.dump("SELECT string_agg(name, ',' ORDER BY id) FROM people WHERE id = 7 OR id > 100"), "Changed,Other,Late")

    def test_write_lost_with_the_dropped_table(self):
        s = self.s = Session.start(self.url, "widen")
        psql(self.url, "CREATE TABLE n (LIKE people INCLUDING ALL); INSERT INTO n SELECT * FROM people")
        s.check()
        psql(self.url, "INSERT INTO people(name) VALUES ('Late'); UPDATE people SET name = 'Changed' WHERE id = 7")
        s.check()                           # the watcher does this
        psql(self.url, "ALTER SEQUENCE people_id_seq OWNED BY NONE; DROP TABLE people CASCADE; ALTER TABLE n RENAME TO people")
        s.check()
        got = {c["kind"]: c for c in s.finish()}
        self.assertEqual((got["left_new"]["count"], got["left_changed"]["count"]), (1, 1))
        self.undo("left_new", "left_changed")
        self.assertTrue(s.recheck())
        self.assertEqual(self.dump("SELECT string_agg(name, ',' ORDER BY id) FROM people WHERE id = 7 OR id > 100"), "Changed,Late")

    def test_backup_table_is_no_damage(self):
        self.assertEqual([c["kind"] for c in self.work("INSERT INTO people(name) VALUES ('New'); CREATE TABLE people_backup AS SELECT * FROM people; UPDATE people SET name = 'X' WHERE id = 1")], ["values", "rows_new", "table_new"])

    def test_partitioning_keeps_indexes(self):
        got = self.work("""BEGIN; CREATE TABLE n (LIKE orders INCLUDING GENERATED INCLUDING IDENTITY) PARTITION BY RANGE (day); CREATE TABLE n_all PARTITION OF n DEFAULT; INSERT INTO n(id, person, day, at, total, note, raw, tags, m, f, b) OVERRIDING SYSTEM VALUE
            SELECT id, person, day, at, total, note, raw, tags, m, f, b FROM orders; DROP TABLE orders; ALTER TABLE n RENAME TO orders; CREATE INDEX other_name ON orders(day); COMMIT""")
        self.assertEqual({c["kind"] for c in got}, {"definition", "object", "sequence"})        # the key, the CHECK rule and the numbering are gone, no row is
        self.assertNotIn("index", " ".join(c["title"] for c in got))

    def test_sequence_behind(self):
        got = self.work("INSERT INTO people(id, name) VALUES (101, 'By hand')")
        self.assertEqual([c["kind"] for c in got], ["rows_new", "sequence"])
        self.undo("sequence")
        self.assertEqual(self.dump("INSERT INTO people(name) VALUES ('Next') RETURNING id"), "102")

    def test_watch_sees_writes_only(self):
        s = Session.start(self.url, "x")
        end = background(s, 0)
        time.sleep(1.2)
        psql(self.url, "SELECT count(*) FROM orders")
        time.sleep(1.2)
        quiet = [e["changes"] for e in s.events()]           # the server's own maintenance may cause a check, reading does not
        psql(self.url, "DELETE FROM log")
        time.sleep(2)
        end()
        self.assertEqual((sum(map(len, quiet)), len(quiet) < 2, s.read("changes.json")[0]["kind"]), (0, True, "rows_missing"))

    def test_errors(self):
        with self.assertRaises(ValueError):
            Session.start("postgresql://u:secret@h/db", "x")
        with self.assertRaises(OSError):
            compare.copy(self.url + "_nope", os.path.join(self.tmp.name, "x.db"))


if __name__ == "__main__":
    unittest.main()
