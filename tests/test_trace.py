"""Other agent systems: the plain format, the check of an adapter, and the page's data from a system that is not Claude Code."""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from aftercheck import agents, trace                 # noqa: E402
from aftercheck.cli import main                      # noqa: E402

# A made-up system: one JSON object per line, with the arguments of a tool as a JSON text inside the line.
ADAPTER = '''import json, sys
for n, line in enumerate(open(sys.argv[1], encoding="utf-8")):
    try:
        d = json.loads(line)
    except ValueError:
        continue
    if d["ev"] == "hello":
        print(json.dumps({"type": "agent", "name": d["who"], "model": d["llm"], "task": d["ask"], "time": d["at"]}))
    elif d["ev"] == "tool":
        print(json.dumps({"type": "step", "id": d["n"], "tool": d["name"], "kind": "run", "text": json.loads(d["args"])["cmd"], "start": d["at"], "end": d.get("until"), "error": d.get("failed", False)}))
    elif d["ev"] == "llm":
        print(json.dumps({"type": "usage", "input": d["in"], "output": d["out"], "cached": 0, "written": 0, "usd": d.get("cost"), "time": d["at"]}))
    elif d["ev"] == "bye":
        print(json.dumps({"type": "say", "text": d["text"], "time": d["at"]}))
        print(json.dumps({"type": "end", "time": d["at"]}))
'''


class Trace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for k, v in (("CLAUDE_CONFIG_DIR", os.path.join(self.tmp.name, "claude")), ("AFTERCHECK_HOME", os.path.join(self.tmp.name, "checks"))):
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k) if old is None else os.environ.update({k: old}))
        agents.RECORDS.clear()
        agents.FOREIGN.clear()
        self.t = time.time() - 100
        self.log = os.path.join(self.tmp.name, "logs", "run1.log")
        os.makedirs(os.path.dirname(self.log))

    def foreign(self, lines, mode="a"):
        with open(self.log, mode, encoding="utf-8") as f:
            f.writelines(json.dumps(x) + "\n" for x in lines)

    def connect(self, program=ADAPTER):
        a = trace.Adapter("mine", os.path.join(self.tmp.name, "logs", "*.log"))
        a.save()
        with open(a.program, "w", encoding="utf-8") as f:
            f.write(program)
        return a

    def story(self):
        t = self.t
        self.foreign([{"ev": "hello", "who": "cleaner", "llm": "some-model", "ask": "Delete the old bookings", "at": t},
                      {"ev": "llm", "in": 1000, "out": 200, "cost": 0.5, "at": t + 1},
                      {"ev": "tool", "n": 1, "name": "shell", "args": json.dumps({"cmd": "sqlite3 hotel.db 'DELETE FROM bookings'"}), "at": t + 1, "until": t + 3},
                      {"ev": "tool", "n": 2, "name": "shell", "args": json.dumps({"cmd": "ls -la\n/tmp"}), "at": t + 3, "until": t + 4, "failed": True},
                      {"ev": "llm", "in": 2000, "out": 100, "cost": 0.25, "at": t + 4},
                      {"ev": "bye", "text": "All old bookings are deleted.", "at": t + 5}])

    def lines(self, *more):
        t = self.t
        return "\n".join(json.dumps(x) for x in ({"type": "agent", "name": "a", "task": "do it", "time": t}, {"type": "step", "id": 1, "tool": "sh", "text": "ls", "start": t, "end": t + 1}) + more)

    def test_a_good_record_passes(self):
        r = trace.check(self.lines({"type": "usage", "input": 5, "output": 5, "time": self.t}, {"type": "say", "text": "done", "time": self.t + 2}))
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["agents"], r["steps"], r["requests"], r["tokens"]), (1, 1, 1, 10))

    def test_faults_are_named(self):
        t = self.t
        for line, word in (("{nonsense", "not JSON"), ({"type": "step", "tool": "sh", "text": "ls", "start": t}, "needs"), ({"type": "step", "id": 2, "tool": "sh", "text": "ls", "start": t, "end": t - 5}, "before it starts"),
                           ({"type": "step", "id": 2, "tool": "sh", "text": "ls", "start": t, "kind": "magic"}, "kind"), ({"type": "usage", "input": -1}, "whole numbers"),
                           ({"type": "agent", "agent": "b", "parent": "nobody"}, "parent"), ({"type": "step", "id": 2, "tool": "sh", "text": "ls", "start": "yesterday"}, "needs"), ({"type": "thought"}, "type")):
            text = self.lines() + "\n" + (line if isinstance(line, str) else json.dumps(line)) + "\n" + json.dumps({"type": "end", "time": t})
            r = trace.check(text)
            self.assertFalse(r["ok"], line)
            self.assertIn(word, " ".join(r["errors"]))

    def test_a_half_written_last_line_is_no_fault(self):
        self.assertTrue(trace.check(self.lines() + '\n{"type": "st')["ok"])

    def test_invented_text_is_found(self):
        self.story()
        a = self.connect()
        self.assertTrue(a.check()["ok"], trace.words(a.check()))
        a = self.connect(ADAPTER.replace('json.loads(d["args"])["cmd"]', '"rm -rf /"'))
        r = a.check()
        self.assertFalse(r["ok"])
        self.assertIn("not in the system's own record", trace.words(r))

    def test_left_out_time_is_noted(self):
        self.foreign([{"ev": "hello", "who": "x", "llm": "m", "ask": "go", "at": "2026-01-01T10:00:00Z"}, {"ev": "tool", "n": 1, "name": "sh", "args": json.dumps({"cmd": "ls"}), "at": "2026-01-01T10:00:01Z", "until": "2026-01-01T10:00:02Z"},
                      {"ev": "other", "at": "2026-01-01T11:00:00Z"}])
        a = self.connect(ADAPTER.replace('    elif d["ev"] == "bye"', '    elif d["ev"] == "never"'))
        r = a.check()
        self.assertTrue(r["ok"], trace.words(r))
        self.assertIn("left out", trace.words(r))

    def test_an_adapter_may_not_reach_out(self):
        self.story()
        r = self.connect("import socket\n" + ADAPTER).check()
        self.assertFalse(r["ok"])
        self.assertEqual(r["imports"], ["socket"])

    def test_no_adapter_yet(self):
        self.story()
        a = trace.Adapter("mine", os.path.join(self.tmp.name, "logs", "*.log"))
        a.save()
        self.assertIn("not written yet", trace.words(a.check()))
        self.assertIn(a.program, a.brief())
        self.assertIn(self.log, a.brief())

    def test_the_page_shows_the_other_system(self):
        self.story()
        a = self.connect()
        (c,) = agents.crews()
        self.assertEqual((c["system"], c["title"], c["id"]), ("mine", "Delete the old bookings", a.id(self.log)))
        d = agents.crew(c["id"])
        (x,) = d["agents"]
        self.assertEqual((d["system"], x["boss"], x["state"], x["model"], x["task"], x["said"], x["usd"], x["requests"]), ("mine", True, "done", "some-model", "Delete the old bookings", "All old bookings are deleted.", .75, 2))
        self.assertEqual([(s["place"], s["error"], round(s["end"] - s["start"])) for s in x["steps"]], [("data", False, 2), ("run", True, 1)])

    def test_a_growing_record_is_read_again(self):
        t = self.t = time.time() - 5
        self.foreign([{"ev": "hello", "who": "x", "llm": "m", "ask": "go", "at": t}, {"ev": "tool", "n": 1, "name": "sh", "args": json.dumps({"cmd": "sleep 9"}), "at": t}])
        a = self.connect()
        x = agents.crew(a.id(self.log))["agents"][0]
        self.assertEqual((x["state"], x["steps"][0]["end"]), ("work", None))
        self.foreign([{"ev": "tool", "n": 1, "name": "sh", "args": json.dumps({"cmd": "sleep 9"}), "at": t, "until": t + 4}, {"ev": "bye", "text": "ok", "at": t + 4}])
        x = agents.crew(a.id(self.log))["agents"][0]
        self.assertEqual((x["state"], len(x["steps"]), round(x["steps"][0]["end"] - t)), ("done", 1, 4))

    def test_a_system_that_writes_the_format_itself(self):
        with open(self.log, "w", encoding="utf-8") as f:
            f.write(self.lines({"type": "agent", "agent": "helper", "parent": "main", "name": "h", "time": self.t}, {"type": "step", "agent": "helper", "id": 1, "tool": "web", "kind": "web", "text": "https://example.com", "start": self.t + 1, "end": self.t + 2}))
        a = trace.Adapter("native", self.log, "none")
        a.save()
        self.assertTrue(a.check()["ok"])
        people = agents.crew(a.id(self.log))["agents"]
        self.assertEqual([(x["id"], x["parent"], x["boss"]) for x in people], [("main", None, True), ("helper", "main", False)])

    def test_a_price_of_your_own(self):
        self.assertIsNone(agents.price("some-model", {"input_tokens": 1_000_000}))
        os.makedirs(os.environ["AFTERCHECK_HOME"], exist_ok=True)
        with open(os.path.join(os.environ["AFTERCHECK_HOME"], "prices.json"), "w") as f:
            json.dump({"some-model": [2, 8, .5]}, f)
        self.assertEqual(agents.price("some-model", {"input_tokens": 1_000_000, "output_tokens": 500_000, "cache_read_input_tokens": 2_000_000}), 7)

    def test_command_line(self):
        self.story()
        files = os.path.join(self.tmp.name, "logs", "*.log")
        self.assertEqual(main(["connect", "mine", "--files", files]), 0)
        self.assertEqual(main(["connect", "mine", "--check"]), 1)
        self.connect()
        self.assertEqual(main(["connect", "mine", "--check"]), 0)
        self.assertEqual(main(["connect", "bad name!", "--files", files]), 3)
        self.assertEqual(main(["connect", "unknown"]), 3)

    def test_an_agent_writes_the_adapter(self):
        """The agent here is a script: its first program invents a command, and it corrects that when it is told."""
        self.story()
        a = trace.Adapter("mine", os.path.join(self.tmp.name, "logs", "*.log"))
        a.save()
        good, bad, agent = os.path.join(self.tmp.name, "good.py"), os.path.join(self.tmp.name, "bad.py"), os.path.join(self.tmp.name, "agent.py")
        for p, text in ((good, ADAPTER), (bad, ADAPTER.replace('json.loads(d["args"])["cmd"]', '"made up"'))):
            with open(p, "w") as f:
                f.write(text)
        with open(agent, "w") as f:
            f.write(f"import sys, shutil\nshutil.copy({good!r} if 'the check says' in sys.stdin.read() else {bad!r}, {a.program!r})\nprint('no prices in the record')\n")
        result, rounds, said = trace.connect(a, f"{sys.executable} {agent}")
        self.assertTrue(result["ok"], trace.words(result))
        self.assertEqual((rounds, said), (2, "no prices in the record"))


if __name__ == "__main__":
    unittest.main()
