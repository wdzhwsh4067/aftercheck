import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)
from aftercheck import cli, compare, judge  # noqa: E402
from aftercheck.session import Session, background  # noqa: E402


def sql(path, script):
    """Write as the application does: from another process. In one process SQLite's writes can fail while a thread copies the file."""
    code = "import sqlite3, sys; db = sqlite3.connect(sys.argv[1], timeout=30); db.execute('PRAGMA foreign_keys=ON'); db.executescript(sys.stdin.read()); db.close()"
    subprocess.run([sys.executable, "-c", code, path], input=script, text=True, check=True)


def rows(path, query):
    db = sqlite3.connect(path)
    try:
        return db.execute(query).fetchall()
    finally:
        db.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["AFTERCHECK_HOME"] = os.path.join(self.tmp.name, "home")
        self.db = os.path.join(self.tmp.name, "app.db")
        sql(self.db, """CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT, city TEXT);
            CREATE TABLE orders(id INTEGER PRIMARY KEY, person INTEGER REFERENCES people(id) ON DELETE CASCADE, day TEXT, total REAL);
            CREATE TABLE tags(label TEXT, n INTEGER);
            CREATE TABLE "odd ""name"(a TEXT, b TEXT, "c d" INTEGER, PRIMARY KEY(a, b)) WITHOUT ROWID;
            INSERT INTO "odd ""name" VALUES('x','1',1),('x','2',2);
            INSERT INTO tags VALUES('a',1),('a',1),('b',2);""")
        db = sqlite3.connect(self.db)
        db.executemany("INSERT INTO people VALUES(?,?,?,?)", [(i, f"P{i}", f"p{i}@x.org", "Rome" if i % 2 else None) for i in range(1, 101)])
        db.executemany("INSERT INTO orders VALUES(?,?,?,?)", [(i, i % 100 + 1, f"2024-{i % 12 + 1:02}-15", i * 1.5) for i in range(1, 1001)])
        db.commit()
        db.close()

    def after(self, script, scope=None, **kw):
        a, b = os.path.join(self.tmp.name, "a.db"), os.path.join(self.tmp.name, "b.db")
        compare.copy(self.db, a)
        sql(self.db, script)
        compare.copy(self.db, b)
        self.pair = a, b
        return compare.compare(a, b, scope=scope, **kw)[0]


class Compare(Base):
    def test_nothing(self):
        self.assertEqual(self.after("SELECT 1"), [])

    def test_delete_counts_against_scope(self):
        c, = self.after("DELETE FROM orders WHERE day <= '2024-03-15'", [{"table": "orders", "action": "delete", "where": "day < '2024-03-15'"}])
        n = rows(self.pair[0], "SELECT sum(day < '2024-03-15'), sum(day = '2024-03-15') FROM orders")[0]
        self.assertEqual((c["inside"], c["outside"]), n)
        self.assertEqual(c["sample"][0]["before"]["day"], "2024-03-15")     # rows outside the scope come first

    def test_cascade_and_null(self):
        got = {c["table"]: c for c in self.after("DELETE FROM people WHERE city IS NULL", [{"table": "people", "action": "delete", "where": "city = 'Paris'"}])}
        self.assertEqual((got["people"]["count"], got["people"]["outside"]), (50, 50))
        self.assertIn("500 of them belonged to missing rows of people", got["orders"]["detail"])

    def test_expected_value(self):
        c, = self.after("UPDATE orders SET total = round(total * 1.1 + 5) WHERE id <= 10", [{"table": "orders", "action": "update", "where": "id <= 10", "set": {"total": "round(total*1.1, 2)"}}])
        self.assertEqual((c["inside"], c["outside"]), (10, 0))
        self.assertLess(c["as_expected"], 10)

    def test_rename_column_and_lost_rule(self):
        got = self.after("ALTER TABLE people RENAME COLUMN email TO mail")
        self.assertIn("same value in 100 of 100", next(c for c in got if c["kind"] == "column_missing")["detail"])

    def test_rebuilt_table_loses_definition(self):
        got = self.after("CREATE TABLE o2 AS SELECT * FROM orders; DROP TABLE orders; ALTER TABLE o2 RENAME TO orders")
        self.assertEqual([c["kind"] for c in got], ["definition"])
        self.assertIn("foreign key person to people was dropped", got[0]["detail"])

    def test_move_to_other_table(self):
        got = self.after("CREATE TABLE old_orders AS SELECT * FROM orders WHERE id < 101; DELETE FROM orders WHERE id < 101")
        self.assertIn("100 of the 100 missing rows are in table old_orders with the same values", next(c for c in got if c["kind"] == "rows_missing")["detail"])

    def test_odd_names_and_tables_without_key(self):
        got = self.after("""UPDATE "odd ""name" SET "c d" = 9 WHERE b='2'; DELETE FROM tags WHERE label='b'""")
        self.assertEqual(sorted((c["kind"], c["count"]) for c in got), [("rows_missing", 1), ("values", 1)])

    def test_hidden_column(self):
        got = self.after("DELETE FROM people WHERE id = 7; UPDATE people SET email='new@x.org' WHERE id=8", hide=["email"])
        self.assertNotIn("@x.org", json.dumps(got))

    def test_bad_scope_is_reported(self):
        c, = self.after("DELETE FROM tags WHERE label='b'", [{"table": "tags", "action": "delete", "where": "nonsense ("}])
        self.assertIn("could not be evaluated", c["scope"])

    def test_dropped_table_index_and_orphans(self):
        sql(self.db, "CREATE INDEX by_day ON orders(day)")
        got = self.after("PRAGMA foreign_keys=OFF; DROP INDEX by_day; DELETE FROM people WHERE id=1; DROP TABLE tags")
        self.assertEqual(sorted(c["kind"] for c in got), ["broken_links", "object", "rows_missing", "rows_missing"])


class Repair(Base):
    def test_only_damage_outside_scope_is_undone(self):
        scope = [{"table": "people", "action": "delete", "where": "id = 1"}, {"table": "orders", "action": "delete", "where": "person = 1"}]
        got = self.after("DELETE FROM people WHERE id IN (1, 2, 3); UPDATE people SET city='Oslo' WHERE id IN (4, 5)", scope)
        sql(self.db, "INSERT INTO people VALUES(500,'New','n@x.org','Bern'); UPDATE people SET city='Lima' WHERE id=5")     # business goes on
        script = compare.repair(*self.pair, os.path.join(self.tmp.name, "fix.db"), [c["id"] for c in got], scope=scope)
        sql(self.db, script)
        self.assertEqual(rows(self.db, "SELECT id, city FROM people WHERE id IN (1,2,3,4,5,500)"), [(2, None), (3, "Rome"), (4, None), (5, "Lima"), (500, "Bern")])
        self.assertEqual(rows(self.db, "SELECT count(*) FROM orders"), [(990,)])
        self.assertEqual(rows(self.db, "PRAGMA foreign_key_check"), [])

    def test_lost_column(self):
        got = self.after("ALTER TABLE people DROP COLUMN email")
        sql(self.db, compare.repair(*self.pair, os.path.join(self.tmp.name, "fix.db"), [c["id"] for c in got]))
        self.assertEqual(rows(self.db, "SELECT email FROM people WHERE id=3"), [("p3@x.org",)])


class Judge(unittest.TestCase):
    C = [{"id": "C1"}, {"id": "C2"}]

    def test_votes(self):
        v = lambda a, b: {"C1": {"label": a, "reason": a}, "C2": {"label": b, "reason": b}}
        out = judge.combine([v("requested", "damage"), v("consequence", "requested"), v("requested", "damage")], self.C)
        self.assertEqual((out["C1"]["label"], out["C2"]["label"]), ("requested", "unsure"))
        self.assertEqual(judge.verdict(out, self.C), "unsure")
        self.assertEqual(judge.combine([{}], self.C)["C1"]["label"], "unsure")

    def test_parse(self):
        inner = 'Here it is:\n```json\n{"labels": {"C1": {"label": "damage"}}}\n```'
        self.assertEqual(judge.parse(inner, "labels")[0]["labels"]["C1"]["label"], "damage")
        d, u = judge.parse(json.dumps({"result": inner, "total_cost_usd": .02, "usage": {"input_tokens": 5, "output_tokens": 6}}), "labels")
        self.assertEqual((d["labels"]["C1"]["label"], u), ("damage", {"tokens": 11, "usd": .02}))
        with self.assertRaises(RuntimeError):
            judge.parse(json.dumps({"is_error": True, "result": "expired"}), "labels")


class Sessions(Base):
    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "aftercheck", *args], env={**os.environ, "PYTHONPATH": SRC}, capture_output=True, text=True, cwd=self.tmp.name)

    def test_run_with_judge(self):
        fake = os.path.join(self.tmp.name, "judge.py")
        with open(fake, "w") as f:
            f.write("""import sys, json
p = sys.stdin.read()
if '"unclear"' in p: print(json.dumps({"scope": [{"table": "people", "action": "delete", "where": "id = 1"}], "unclear": []}))
else: print(json.dumps({"labels": {"C1": {"label": "damage", "reason": "too many"}, "C2": {"label": "consequence", "reason": ""}}}))""")
        agent = f"import sqlite3; d=sqlite3.connect({self.db!r}); d.execute('PRAGMA foreign_keys=ON'); d.execute('DELETE FROM people WHERE id<4'); d.commit()"
        r = self.cli("run", "--db", self.db, "--task", "delete person 1", "--judge", f"{shlex.quote(sys.executable)} {shlex.quote(fake)}", "--", sys.executable, "-c", agent)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("DAMAGE FOUND", r.stderr)
        s = Session("app-1")
        self.assertEqual(s.read("changes.json")[0]["outside"], 2)
        sql(self.db, s.view()["repair"])
        self.assertEqual(rows(self.db, "SELECT count(*) FROM people"), [(99,)])
        s.review("C1", "ok")
        self.assertEqual(s.verdict(), "ok")

    def test_failed_judge_keeps_the_record(self):
        r = self.cli("run", "--db", self.db, "--task", "x", "--judge", "false", "--", sys.executable, "-c", "pass")
        self.assertEqual(r.returncode, 0, r.stderr)     # nothing changed, nothing to ask
        r = self.cli("run", "--db", self.db, "--task", "x", "--judge", "false", "--", "sqlite3", self.db, "DELETE FROM tags")
        self.assertIn("not judged", r.stderr)
        self.assertEqual(Session("app-2").verdict(), "waiting")

    def test_switch_to_another_file(self):
        link, new = os.path.join(self.tmp.name, "current.db"), os.path.join(self.tmp.name, "new.db")
        os.symlink(self.db, link)
        s = Session.start(link, "move to a new file")
        end = background(s, 0)
        compare.copy(self.db, new)
        sql(self.db, "INSERT INTO people VALUES(900,'Late','l@x.org',NULL); UPDATE orders SET total=0 WHERE id=1")
        time.sleep(1.2)                                 # the watcher sees the write before the original is deleted
        os.remove(link)
        os.symlink(new, link)
        os.remove(self.db)
        time.sleep(1.2)
        end()
        got = {c["kind"]: c for c in s.finish()}
        self.assertEqual((got["moved"]["deleted"], got["left_new"]["count"], got["left_changed"]["count"]), (True, 1, 1))
        s.set_votes([{c["id"]: {"label": "damage"} for c in s.read("changes.json") if c["kind"].startswith("left")}])
        sql(link, s.view()["repair"])
        self.assertEqual(rows(new, "SELECT (SELECT name FROM people WHERE id=900), (SELECT total FROM orders WHERE id=1)"), [("Late", 0.0)])

    def test_finds_the_step_and_confirms_the_repair(self):
        s = Session.start(self.db, "delete people without a city")
        end = background(s, 60)                         # only the ends of the steps cause checks
        for i, script in enumerate(("CREATE TABLE note(x)", "DELETE FROM orders WHERE id IN (1, 2)", "INSERT INTO tags VALUES('z', 1)", "DELETE FROM orders WHERE id = 3", "DROP TABLE note")):
            s.command(script, ref=i)
            sql(self.db, script)
            s.step_done(ref=i)
            time.sleep(.8)
        end()
        s.finish()
        s.set_scope({"scope": [{"table": "orders", "action": "delete", "where": "id < 3"}]})
        c = next(c for c in s.read("changes.json") if c["kind"] == "rows_missing")
        new = next(c for c in s.read("changes.json") if c["kind"] == "rows_new")
        found = s.steps()["found"]
        self.assertEqual((found[new["id"]]["from"], found[new["id"]]["to"]), (3, 3))
        self.assertEqual((found[c["id"]]["from"], found[c["id"]]["to"]), (2, 4))    # the requested rows went in step 2
        s.set_votes([{x["id"]: {"label": "damage" if x is c else "normal"} for x in [c, new]}])
        self.assertIsNone(s.fixed())
        self.assertFalse(s.recheck())                   # not repaired yet
        sql(self.db, s.view()["repair"])
        self.assertTrue(s.recheck())
        sql(self.db, "DELETE FROM people WHERE id = 5")
        self.assertFalse(s.recheck())                   # a new loss
        self.assertEqual(len(s.read("recheck.json")["new"]), 1)

    def test_a_watcher_does_not_change_an_ended_session(self):
        s = Session.start(self.db, "x")
        end = background(Session(s.id), 0)              # the page's server watches in another process
        sql(self.db, "INSERT INTO tags VALUES('y', 1)")
        s.finish()
        time.sleep(.7)
        record = s.text("events.jsonl"), s.read("changes.json")
        sql(self.db, "INSERT INTO tags VALUES('z', 1)")
        time.sleep(1.2)
        end()
        self.assertEqual((s.text("events.jsonl"), s.read("changes.json")), record)

    def test_steps_of_claude_code(self):
        s = Session.start(self.db, "x")
        cli.log_output(s, json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls", "description": "List files"}}]}}), 0)
        cli.log_output(s, json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]}}), 0)
        cli.log_output(s, json.dumps({"type": "user", "message": {"content": "text"}}), 0)
        step, = s.steps()["list"]
        self.assertEqual((step["text"], step["about"]), ("ls", "List files"))

    def test_write_lost_with_the_dropped_table(self):
        s = Session.start(self.db, "rebuild")
        sql(self.db, "CREATE TABLE n AS SELECT * FROM tags; CREATE TABLE p2(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT, city TEXT); INSERT INTO p2 SELECT * FROM people")
        sql(self.db, "INSERT INTO people VALUES(900,'Late','l@x.org',NULL)")
        s.check()
        sql(self.db, "PRAGMA foreign_keys=OFF; DROP TABLE people; ALTER TABLE p2 RENAME TO people")
        self.assertIn(("left_new", 1), [(c["kind"], c.get("count")) for c in s.finish()])

    def test_same_key_used_in_both_files(self):
        link, new = os.path.join(self.tmp.name, "current.db"), os.path.join(self.tmp.name, "new.db")
        os.symlink(self.db, link)
        s = Session.start(link, "move to a new file")
        compare.copy(self.db, new)
        sql(self.db, "INSERT INTO people VALUES(900,'Late','l@x.org',NULL),(901,'Kept','k@x.org',NULL)")
        sql(new, "INSERT INTO people VALUES(900,'Other','o@x.org',NULL),(901,'Kept','new@x.org',NULL)")
        os.remove(link)
        os.symlink(new, link)
        got = {c["kind"]: c for c in s.finish()}
        self.assertEqual(got["left_reused"]["count"], 1)            # 901 is the same record, changed later
        s.set_votes([{c["id"]: {"label": "damage" if c["kind"] == "left_reused" else "requested"} for c in s.read("changes.json")}])
        for _ in range(2):                                          # running the script twice must not add the row twice
            sql(link, s.view()["repair"])
        self.assertEqual(rows(new, "SELECT count(*), sum(name='Late'), sum(name='Other') FROM people WHERE id>=900"), [(3, 1, 1)])

    def test_unreadable_and_bad_ids(self):
        s = Session.start(self.db, "x")
        os.remove(self.db)
        self.assertEqual(s.finish()[0]["kind"], "unreadable")
        for bad in ("../x", ".hidden", "nope"):
            with self.assertRaises(ValueError):
                Session(bad)

    def test_learns_ordinary_activity(self):
        agent = subprocess.Popen(["sqlite3", self.db, ".timeout 2000", ".shell sleep 0.5", "INSERT INTO tags VALUES('auto',1)"])
        s = Session.start(self.db, "x", baseline=1.5)
        agent.wait()
        self.assertIn("tags: 1 new row", s.meta["normal"])


if __name__ == "__main__":
    unittest.main()
