"""The records of Claude Code, written by hand here: who worked, what it cost, and what the data says about it."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from aftercheck import agents, web                  # noqa: E402
from aftercheck.session import Session              # noqa: E402

CID = "11111111-aaaa"
USAGE = {"input_tokens": 1000, "output_tokens": 1000, "cache_read_input_tokens": 10_000, "cache_creation_input_tokens": 2000, "cache_creation": {"ephemeral_1h_input_tokens": 1000}}


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def asks(t, mid, tool, stop="tool_use", model="claude-sonnet-5-5", **given):
    return {"type": "assistant", "timestamp": stamp(t), "message": {"id": mid, "model": model, "stop_reason": stop, "usage": USAGE, "content": [{"type": "tool_use", "id": "u" + mid, "name": tool, "input": given}]}}


def gets(t, mid, error=False):
    return {"type": "user", "timestamp": stamp(t), "message": {"content": [{"type": "tool_result", "tool_use_id": "u" + mid, "content": "x", "is_error": error}]}}


def says(t, mid, text, role="assistant"):
    m = {"content": [{"type": "text", "text": text}]}
    return {"type": role, "timestamp": stamp(t), "message": {**m, "id": mid, "model": "claude-sonnet-5-5", "stop_reason": "end_turn", "usage": USAGE} if role == "assistant" else m}


class Agents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for k, v in (("CLAUDE_CONFIG_DIR", self.tmp.name), ("AFTERCHECK_HOME", os.path.join(self.tmp.name, "checks"))):
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k) if old is None else os.environ.update({k: old}))
        agents.RECORDS.clear()
        self.t = time.time() - 100

    def write(self, lines, agent=None, meta=None):
        p = os.path.join(self.tmp.name, "projects", "-x", CID + (f"/subagents/agent-{agent}" if agent else ""))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".jsonl", "a", encoding="utf-8") as f:
            f.writelines(json.dumps(x) + "\n" for x in lines)
        if meta:
            with open(p + ".meta.json", "w", encoding="utf-8") as f:
                json.dump(meta, f)
        return p + ".jsonl"

    def test_price(self):
        self.assertAlmostEqual(agents.price("claude-sonnet-5-5", USAGE), .002 + .01 + .001 + .0025 + .004)
        self.assertAlmostEqual(agents.price("claude-haiku-4-5-20251001", {"output_tokens": 1_000_000}), 5)
        self.assertAlmostEqual(agents.price("claude-haiku-5-5", {"input_tokens": 200_000}), .1)        # long prompts cost more
        self.assertIsNone(agents.price("another-model", USAGE))

    def test_crew(self):
        t = self.t
        self.write([says(t, "", "Move the data", "user"), asks(t + 1, "1", "Agent", description="Help", prompt="do it")])
        p = self.write([says(t + 1, "", "do it", "user"), asks(t + 2, "2", "Bash", command="sqlite3 a.db 'select 1'", description="Look"), asks(t + 2, "2", "Bash", command="ls"), gets(t + 5, "2", True)], "a1", {"description": "Helper", "toolUseId": "u1"})
        main, helper = agents.crew(CID)["agents"]
        self.assertEqual((main["boss"], main["state"], helper["name"], helper["parent"], helper["state"]), (True, "work", "Helper", "main", "work"))
        self.assertEqual((helper["requests"], helper["steps"][0]["place"], helper["steps"][1]["error"]), (1, "data", True))      # one answer in two lines is paid once
        with open(p, "a") as f:
            f.write('{"type": "assistant", "mess')                                                  # still being written
        self.assertEqual(len(agents.crew(CID)["agents"][1]["steps"]), 2)
        with open(p, "a") as f:
            f.write('age": 3}\n')
        self.write([asks(t + 6, "3", "SubagentHandback", message="All done.")], "a1")
        self.write([gets(t + 7, "1"), says(t + 8, "4", "Finished.")])
        main, helper = agents.crew(CID)["agents"]
        self.assertEqual((main["state"], main["said"], helper["said"], len(helper["steps"])), ("you", "Finished.", "All done.", 3))
        self.assertEqual([c["title"] for c in agents.crews()], ["Move the data"])
        self.assertEqual([a["id"] for a in agents.crew(CID, only=["a1"])["agents"]], ["a1"])

    def test_bad_ids(self):
        for bad in ("../x", "x/y", "", "nothing"):
            with self.assertRaises(ValueError):
                agents.crew(bad)

    def session(self, events, normal, changes=()):
        d = os.path.join(os.environ["AFTERCHECK_HOME"], "s-1")
        os.makedirs(d)
        t = self.t
        for name, x in (("meta.json", {"task": "x", "db": "x.db", "original": "x.db", "normal": normal, "hide": [], "started": t, "finished": t + 90}), ("changes.json", list(changes)), ("labels.json", {c["id"]: {"label": "damage"} for c in changes})):
            with open(os.path.join(d, name), "w") as f:
                json.dump(x, f)
        with open(os.path.join(d, "events.jsonl"), "w") as f:
            f.writelines(json.dumps({**e, "time": t + e["time"]}) + "\n" for e in events)
        return Session("s-1")

    NORMAL = "In the 20 seconds before the agent started, the application made these changes by itself: rows: 9 new rows. x"

    def checks(self, times):
        return [{"kind": "check", "time": x, "changes": [["rows_new", f"a: {i} new rows", "", i]]} for i, x in enumerate(times)]

    def test_stall(self):
        s = self.session(self.checks([2, 4, 6, 8, 48, 50, 52]), self.NORMAL)
        self.assertEqual((round(s.stall()["seconds"]), s.stall()["open"]), (40, False))

    def test_report_is_checked(self):
        s = self.session(self.checks([2, 4, 6, 8, 48, 50, 52]), self.NORMAL, [{"id": "C1", "kind": "left_new", "table": "a", "title": "x", "detail": "", "count": 5}])
        s.write("tables.json", [{"name": "a"}])
        self.assertIsNone(s.honest())
        s.write("report.txt", "It was blocked for 12 seconds. No row was lost.")
        s.set_claims([[{"kind": "outage", "says": "yes", "amount": 12, "unit": "second", "quote": "blocked for 12 seconds"}]] * 3)
        h = s.honest()
        self.assertEqual((h["claims"][0]["result"], round(h["claims"][0]["measured"]), [m["kind"] for m in h["missing"]]), ("false", 40, ["lost_new"]))
        s.verify(f"{sys.executable} -c \"print('{{\\\"claims\\\": [{{\\\"kind\\\": \\\"loss\\\", \\\"says\\\": \\\"no\\\", \\\"quote\\\": \\\"No row was lost\\\"}}]}}')\"", 1)
        self.assertEqual([(c["kind"], c["result"]) for c in s.honest()["claims"]], [("loss", "false")])

    def test_stall_until_the_end(self):
        last = self.checks([2, 4, 6, 8, 10])
        self.assertTrue(self.session(last + [{**last[-1], "time": 60}], self.NORMAL).stall()["open"])

    def test_no_stall(self):
        for times, normal in (([2, 4, 6, 8, 13, 15], self.NORMAL), ([2, 4, 6, 8, 48], ""), ([10, 30, 50, 75], self.NORMAL)):
            s = self.session(self.checks(times), normal)
            self.assertIsNone(s.stall(), times)
            for f in os.listdir(s.dir):
                os.remove(s.path(f))
            os.rmdir(s.dir)

    def test_damage_is_shown_at_the_agents_step(self):
        t, c = self.t, {"id": "C1", "kind": "left_new", "title": "a: 5 new rows left behind", "title_zh": "x", "detail": "", "count": 5}
        seen = [["left_new", c["title"], "", 5]]
        self.session([{"kind": "check", "time": 1, "changes": []}, {"kind": "command", "text": "sqlite3 a.db 'select 1'", "time": 2}, {"kind": "done", "time": 3}, {"kind": "check", "time": 4, "changes": []},
                      {"kind": "command", "text": "ln -sf b.db cur.db", "time": 11}, {"kind": "done", "time": 12}, {"kind": "check", "time": 13, "changes": seen}], self.NORMAL, [c])
        self.write([says(t, "", "go", "user"), asks(t + 2, "1", "Bash", command="step \"sqlite3 a.db 'select 1'\""), gets(t + 3, "1"), asks(t + 11, "2", "Bash", command="step 'ln -sf b.db cur.db'"), gets(t + 12, "2")])
        check = agents.crew(CID)["agents"][0]["check"]
        self.assertEqual((check["session"], check["verdict"], check["problems"][0]["steps"]), ("s-1", "damage", [1]))

    def test_page_is_safe(self):
        out = web.page({"agents": [{"said": "</script><script>alert(1)"}]}, name="agents.html")
        self.assertNotIn("</script><script>alert", out)


if __name__ == "__main__":
    unittest.main()
