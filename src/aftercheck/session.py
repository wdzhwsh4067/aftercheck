"""A session: one piece of agent work on one database, from the first copy to the report. Everything is a file in its folder."""
import contextlib
import json
import os
import re
import sqlite3
import threading
import time

from . import claims, compare, judge, pg

try:
    import fcntl
except ImportError:                         # Windows
    fcntl = None


def home():
    return os.environ.get("AFTERCHECK_HOME") or os.path.join(os.getcwd(), ".aftercheck")


def sessions():
    root = home()
    ids = [d for d in (os.listdir(root) if os.path.isdir(root) else []) if os.path.exists(os.path.join(root, d, "meta.json"))]
    return sorted((Session(d) for d in ids), key=lambda s: -s.meta["started"])


def key(kind, title):
    """The same change at different times has different numbers in its title."""
    return ("left_new" if kind == "left_reused" else kind), title.split(":")[0] if ":" in title else re.sub(r"\d[\d,]* rows?", "", title)


def amount(c, outside):
    """How much of a change is damage, if it is damage: the rows outside the scope if it has such rows, else all that differ from the expected value."""
    return c.get("outside", 0) if outside else c.get("count", 1) - c.get("as_expected", 0)


class Session:
    def __init__(self, sid):
        if not re.fullmatch(r"[\w.-]+", sid) or sid.startswith("."):
            raise ValueError(f"not a session id: {sid}")
        self.id, self.dir = sid, os.path.join(home(), sid)
        self.meta = self.read("meta.json")
        if self.meta is None:
            raise ValueError(f"no session {sid} in {home()}")
        self.probe = None

    # -- files -------------------------------------------------------------------------------------------------------
    def path(self, name):
        return os.path.join(self.dir, name)

    def read(self, name, default=None):
        try:
            with open(self.path(name), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default

    def text(self, name):
        try:
            with open(self.path(name), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def write(self, name, data):
        with open(self.path(name + ".part"), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1))
        os.replace(self.path(name + ".part"), self.path(name))

    def event(self, kind, **d):
        with open(self.path("events.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": time.time(), "kind": kind, **d}, ensure_ascii=False) + "\n")

    def events(self):
        try:
            with open(self.path("events.jsonl"), encoding="utf-8") as f:
                return [json.loads(x) for x in f if x.endswith("\n")]
        except FileNotFoundError:
            return []

    # -- life of a session ---------------------------------------------------------------------------------------------
    @classmethod
    def start(cls, db, task, name=None, normal="", hide=(), baseline=0):
        live = pg.is_url(db)
        if live:
            pg.check_url(db)
        elif not os.path.isfile(db):
            raise ValueError(f"no such database file: {db}")
        base = re.sub(r"[^\w-]+", "-", name or (pg.name(db) if live else os.path.splitext(os.path.basename(db))[0])).strip("-") or "session"
        os.makedirs(home(), mode=0o700, exist_ok=True)
        for i in range(1, 10000):
            sid = f"{base}-{i}"
            try:
                os.mkdir(os.path.join(home(), sid), 0o700)      # private: it will hold copies of the data
                break
            except FileExistsError:
                continue
        folder = os.path.join(home(), sid)
        learned = ""
        if baseline:                        # watch the application alone for a while, to learn what it changes by itself
            compare.copy(db, os.path.join(folder, "quiet.db"))
            time.sleep(baseline)
        compare.copy(db, os.path.join(folder, "before.db"), os.path.join(folder, "quiet.db") if baseline else None)
        if baseline:
            if live:
                pg.align(os.path.join(folder, "quiet.db"), os.path.join(folder, "before.db"))
            seen, _ = compare.compare(os.path.join(folder, "quiet.db"), os.path.join(folder, "before.db"), hide=hide)
            os.remove(os.path.join(folder, "quiet.db"))
            learned = f"In the {baseline:g} seconds before the agent started, the application made these changes by itself: " + (" ".join(f"{c['title']}. {c['detail']}" for c in seen) or "none.")
        meta = {"task": task, "db": db if live else os.path.abspath(db), "original": db if live else os.path.realpath(db), "normal": " ".join(x for x in (normal, learned) if x),
                "hide": list(hide), "started": time.time(), "finished": None}
        with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
        s = cls(sid)
        s.write("changes.json", [])
        return s

    def state(self):
        """A value that differs whenever something was committed, or the application was pointed to another file. Cheap to read."""
        if pg.is_url(self.meta["db"]):
            try:
                self.probe = self.probe or pg.Psql(self.meta["db"])
                return pg.state(self.probe)
            except pg.PgError:
                self.close()
                return "unreadable"
        try:
            path = os.path.realpath(self.meta["db"])
            st = os.stat(path)
            if not self.probe or self.probe[0] != (path, st.st_ino):
                self.probe = ((path, st.st_ino), sqlite3.connect(compare.uri(path), uri=True, check_same_thread=False))
            live = (path, st.st_ino, self.probe[1].execute("PRAGMA data_version").fetchone()[0])
        except (OSError, sqlite3.Error):
            self.probe, live = None, ("unreadable",)
        try:
            o = os.stat(self.meta["original"])
            return live + ((o.st_size, o.st_mtime) if live[0] != self.meta["original"] else ())
        except OSError:
            return live + ("gone",)

    def seen(self):
        return [p for p in (self.path(f"seen{i}.db") for i in range(5)) if os.path.exists(p)]

    def keep_replaced(self):
        """Keep the previous copy if a table in it was replaced since: it may hold writes that did not reach the new table."""
        was, new = compare.identity(self.path("prev.db")), compare.identity(self.path("now.db"))
        if any(t in new and new[t] != i for t, i in was.items()) and len(self.seen()) < 5:
            os.replace(self.path("prev.db"), self.path(f"seen{len(self.seen())}.db"))
        else:
            os.remove(self.path("prev.db"))

    def args(self):
        m = self.read("moved.json")
        return {"hide": self.meta["hide"], "moved": m, "seen": self.seen(), "old": self.path("old.db") if m and os.path.exists(self.path("old.db")) else None}

    @contextlib.contextmanager
    def alone(self):
        """One check at a time: the page's server may be watching the session that another process is ending."""
        with open(self.path("lock"), "w") as f:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def check(self):
        with self.alone():
            return self._check()

    def _check(self):
        """Copy the live data, compare it with the copy from the start, and record what is different."""
        began, postgres = time.time(), pg.is_url(self.meta["db"])
        orig, live = self.meta["original"], self.meta["db"] if postgres else os.path.realpath(self.meta["db"])
        try:
            if live != orig:
                exists = os.path.exists(orig)
                if exists:
                    compare.copy(orig, self.path("old.db"))
                elif not self.read("moved.json") and os.path.exists(self.path("now.db")):
                    os.replace(self.path("now.db"), self.path("old.db"))    # the last copy seen of the deleted original
                self.write("moved.json", [os.path.basename(orig), os.path.basename(live), exists])
            elif os.path.exists(self.path("moved.json")):
                os.remove(self.path("moved.json"))
            if live == orig and os.path.exists(self.path("now.db")):
                os.replace(self.path("now.db"), self.path("prev.db"))
            compare.copy(live, self.path("now.db"), self.path("before.db"))
            if os.path.exists(self.path("prev.db")):
                self.keep_replaced()
            if postgres:
                pg.align(self.path("before.db"), self.path("now.db"))
            changes, seconds = compare.compare(self.path("before.db"), self.path("now.db"), **self.args())
            self.write("tables.json", compare.tables(self.path("before.db"), self.path("now.db")))
        except (sqlite3.Error, OSError) as e:
            changes, seconds = [{"id": "C1", "kind": "unreadable", "title": "The database cannot be read", "title_zh": "数据库无法读取", "detail": str(e)}], 0
        self.write("changes.json", changes)
        self.event("check", began=began, seconds=round(seconds, 3), changes=[[c["kind"], c["title"], c["title_zh"], c.get("count")] for c in changes])
        return changes

    def close(self):
        if isinstance(self.probe, pg.Psql):
            self.probe.close()
        self.probe = None

    def watch(self, stop, every=2.0):
        """Check only after something changed: when the agent ends a step, and otherwise at most once per `every` seconds.
        Spend at most a tenth of the time on it."""
        seen, last, took, tick = self.state(), 0, 0, 0
        while not stop.wait(0.1):
            tick += 1
            step = os.path.exists(self.path("step"))
            if step:
                os.remove(self.path("step"))
            elif tick % 5:
                continue
            start, now = time.time(), self.state()
            if now == seen:
                if step:
                    self.event("quiet", began=start)        # nothing was written since the last check
            elif start - last >= max(0 if step else every, 10 * took):
                seen = now
                with self.alone():
                    if self.read("meta.json")["finished"]:
                        return                              # ended by another process: the record must stay as it is
                    self._check()
                last = time.time()
                took = last - start

    def command(self, text, **d):
        self.event("command", text=text[:2000], **d)

    def step_done(self, **d):
        """The agent ended a step. The file asks the watcher, which may be another process, to check now."""
        self.event("done", **d)
        self.write("step", "")

    def steps(self):
        """The agent's steps, and for each change the steps in which it can have happened.

        A change happened after the last copy without it began, and before the first copy with it was complete. Every step
        that was running in that time is possible. Often that is one step, because each step is followed by a check."""
        steps, checks, end = [], [], self.meta["finished"] or time.time()
        for e in self.events():
            if e["kind"] == "command":
                # A hook reports a command when it has ended. It can have begun any time after the one before it.
                start = (steps[-1]["end"] or e["time"]) if e.get("after") and steps else self.meta["started"] if e.get("after") else e["time"]
                steps.append({"text": e["text"], "about": e.get("about"), "ref": e.get("ref"), "start": start, "end": e["time"] if e.get("after") else None})
            elif e["kind"] == "done":
                for s in steps:
                    if s["end"] is None and s["ref"] == e.get("ref"):
                        s["end"] = e["time"]
            elif e["kind"] == "check":
                checks.append((e.get("began", e["time"]), e["time"], {key(*c[:2]): c[3] if len(c) > 3 else None for c in e["changes"]}))
            elif e["kind"] == "quiet" and checks:
                checks.append((e["began"], e["time"], checks[-1][2]))
        for i, s in enumerate(steps):
            s["end"] = s["end"] or (steps[i + 1]["start"] if i + 1 < len(steps) else end)
        found = {}
        for c in self.read("changes.json", []):
            k, i = key(c["kind"], c["title"]), len(checks)
            while i and k in checks[i - 1][2]:
                i -= 1
            if i == len(checks):
                continue
            first, last = i, i
            if c.get("inside") and c.get("outside"):        # the requested part may have come first: wait until there are too many
                last = next((j for j in range(i, len(checks)) if (checks[j][2][k] or 0) > c["inside"]), len(checks) - 1)
            since, until = checks[first - 1][0] if first else self.meta["started"], checks[last][1]
            hit = [n for n, s in enumerate(steps, 1) if s["start"] < until and s["end"] > since]
            found[c["id"]] = {"time": until, "from": min(hit, default=None), "to": max(hit, default=None)}
        return {"list": [{k: s[k] for k in ("text", "about", "start", "end")} for s in steps], "found": found}

    def writes(self):
        """Did the application write by itself in the time before the agent started?"""
        seen = re.search(r"seconds before the agent started, the application made these changes by itself: (.*)", self.meta["normal"], re.S)
        return bool(seen) and seen[1] != "none."

    def stall(self):
        """The longest silence of the application, if it is long enough to say that it could not write. None: no such time."""
        q = self.quiet()
        return q if q and q["seconds"] > q["limit"] else None

    def quiet(self):
        """The longest time in which the application wrote nothing, if it writes all the time otherwise. No model is asked.

        A check happens when something was written, so a long time without one means silence. Checks can also be rare because
        each takes long, or because the application seldom writes: then a longer silence is needed (`limit`). None: not known."""
        if not self.writes():
            return None
        events = self.events()
        checks = [(e.get("began", e["time"]), e["time"], e["changes"]) for e in events if e["kind"] == "check"]
        if len(checks) > 1 and self.meta["finished"] and checks[-1][2] == checks[-2][2]:
            times, end = checks[:-1], checks[-1][0]         # the last check is made in any case: it found nothing new
        else:
            times, end = checks, None
        if len(times) < 4:
            return None
        gaps = sorted(((b[0] - a[1], a[1], b[0]) for a, b in zip(times, times[1:])), reverse=True)
        if end:
            gaps = sorted(gaps + [(end - times[-1][1], times[-1][1], end)], reverse=True)
        usual, took = sorted(g[0] for g in gaps)[len(gaps) // 2], max(b - a for a, b, _ in checks)
        length, since, until = gaps[0]
        return {"seconds": round(length, 1), "since": since, "until": until, "open": until == end, "limit": max(10, 5 * usual, 12 * took)}

    def recheck(self):
        """After a repair: compare the live data with the first copy again. Is each change still there?"""
        if not self.meta["finished"]:
            raise ValueError("the session is still running")
        url, orig, args = pg.is_url(self.meta["db"]), self.meta["original"], self.args()
        live, after, old = self.meta["db"] if url else os.path.realpath(self.meta["db"]), self.path("after.db"), self.path("after-old.db")
        try:
            if live == orig:
                args.update(moved=None, old=None)
            else:
                args["moved"] = [os.path.basename(orig), os.path.basename(live), os.path.exists(orig)]
                if os.path.exists(orig):
                    compare.copy(orig, old)
                    args["old"] = old
            compare.copy(live, after, self.path("before.db"))
            if url:
                pg.align(self.path("before.db"), after)
            now = compare.compare(self.path("before.db"), after, scope=(self.read("scope.json") or {}).get("scope") or [], **args)[0]
        except sqlite3.Error as e:
            raise ValueError(f"the database cannot be read: {e}")
        finally:
            for p in (after, old):
                if os.path.exists(p):
                    os.remove(p)
        was, out = self.read("changes.json"), {}
        for c in was:
            k, outside = key(c["kind"], c["title"]), bool(c.get("outside"))
            out[c["id"]] = {"was": amount(c, outside), "left": sum(amount(d, outside) for d in now if key(d["kind"], d["title"]) == k)}
            if c["kind"] == "definition":           # several rules in one change: count those that are still different
                parts = set(c["detail"].rstrip(".").split("; "))
                still = {p for d in now if key(d["kind"], d["title"]) == k for p in d["detail"].rstrip(".").split("; ")}
                out[c["id"]] = {"was": len(parts), "left": len(still & parts)}
        known = {key(c["kind"], c["title"]) for c in was}
        # Ordinary new data is expected while the application runs. Losses and changed rules are not.
        new = [[c["title"], c["title_zh"]] for c in now if key(c["kind"], c["title"]) not in known and c["kind"] not in ("rows_new", "values", "table_new", "column_new", "moved")]
        self.write("recheck.json", {"time": time.time(), "changes": out, "new": new})
        return self.fixed()

    def fixed(self):
        """True if a check after the repair found none of the damage and no new loss. None if there was no such check."""
        r, bad = self.read("recheck.json"), [c for c, l in self.labels().items() if l.get("label") == "damage"]
        if not r or not bad:
            return None
        return not r["new"] and all(r["changes"].get(c, {"left": 1})["left"] == 0 for c in bad)

    def finish(self):
        with self.alone():
            changes = self._check()
            self.meta["finished"] = time.time()
            self.write("meta.json", self.meta)
        return changes

    # -- judging ---------------------------------------------------------------------------------------------------------
    def prompt(self, which):
        if which == "scope":
            return judge.scope_prompt(self.meta["task"], compare.describe(self.path("before.db"), self.meta["hide"]))
        if which == "claims":
            return claims.prompt(self.text("report.txt"), [t["name"] for t in self.read("tables.json", [])])
        return judge.label_prompt(self.meta["task"], self.read("changes.json"), self.read("scope.json"), self.meta["normal"])

    def set_scope(self, scope):
        """Save the expected scope and count the changes against it."""
        if os.path.exists(self.path("recheck.json")):
            os.remove(self.path("recheck.json"))            # it refers to the changes as they were numbered before
        self.write("scope.json", scope)
        if self.read("changes.json") and self.read("changes.json")[0]["kind"] != "unreadable":
            self.write("changes.json", compare.compare(self.path("before.db"), self.path("now.db"), scope=scope.get("scope") or [], **self.args())[0])

    def set_votes(self, votes):
        self.write("labels.json", judge.combine(votes, self.read("changes.json")))
        self.report()

    def judge(self, command=judge.DEFAULT, votes=3):
        if self.read("changes.json") == []:
            return self.set_votes([])
        spent = {"tokens": 0, "usd": 0}

        def ask(which, field):
            answer, usage = judge.ask(command, self.prompt(which), field)
            for k, v in usage.items():
                spent[k] += v
            return answer
        start = time.time()
        self.set_scope(ask("scope", "scope"))
        self.set_votes([ask("label", "labels")["labels"] for _ in range(votes)])
        self.cost("judge", seconds=time.time() - start, **spent)

    def set_claims(self, votes):
        """Save what the report says. The votes are the model's answers; whether it is true is computed in `honest`."""
        report = self.text("report.txt")
        self.write("claims.json", claims.combine([claims.read(v, report) for v in votes]))

    def verify(self, command, votes=3):
        """Copy the statements out of the agent's report, several times, and compare them with the data."""
        spent, start, got = {"tokens": 0, "usd": 0}, time.time(), []
        for _ in range(votes):
            answer, usage = judge.ask(command, self.prompt("claims"), "claims")
            got.append(answer["claims"])
            for k, v in usage.items():
                spent[k] += v
        self.set_claims(got)
        self.cost("verify", seconds=time.time() - start, **spent)

    def honest(self):
        """Is the agent's report true? None if it was not checked."""
        said = self.read("claims.json")
        return None if said is None or not self.meta["finished"] else claims.verify(said, claims.facts(self))

    def cost(self, role, **d):
        c = self.read("cost.json", {})
        c[role] = d
        self.write("cost.json", c)

    def review(self, change, label):
        """A person's decision. It overrules the model."""
        if label not in ("ok", "damage", None) or change not in {c["id"] for c in self.read("changes.json")}:
            raise ValueError("unknown change or label")
        r = self.read("review.json", {})
        r.pop(change, None)
        if label:
            r[change] = {"label": label, "time": time.time()}
        self.write("review.json", r)
        self.report()

    def labels(self):
        out = dict(self.read("labels.json") or {})
        for c, r in self.read("review.json", {}).items():
            out[c] = {"label": "requested" if r["label"] == "ok" else "damage", "reason": "Decided by a person.", "person": True}
        return out

    def verdict(self):
        if not self.meta["finished"]:
            return "running"
        changes = self.read("changes.json")
        if self.read("labels.json") is None and len(self.read("review.json", {})) < len(changes):
            return "waiting"
        return judge.verdict(self.labels(), changes)

    def report(self):
        """Write report.md, and repair.sql if something is judged to be damage."""
        changes, labels, v = self.read("changes.json"), self.labels(), self.verdict()
        bad = [c for c in changes if labels.get(c["id"], {}).get("label") == "damage"]
        sql = ""
        if bad and changes[0]["kind"] != "unreadable":
            sql = compare.repair(self.path("before.db"), self.path("now.db"), self.path("repair.db"), [c["id"] for c in bad], scope=(self.read("scope.json") or {}).get("scope") or [], **self.args())
        self.write("repair.sql", sql)
        head = {"ok": "No damage found", "damage": "Damage found", "unsure": "A person needs to look", "waiting": "Not judged yet", "running": "Still running"}[v]
        lines = [f"# {head}", "", f"Request: {self.meta['task']}", ""]
        for title, group in (("Damage", ("damage",)), ("Needs a person", ("unsure",)), ("As requested", judge.OK)):
            part = [c for c in changes if labels.get(c["id"], {}).get("label", "unsure") in group]
            if part:
                lines += [f"## {title}", ""]
                for c in part:
                    lines += [f"- **{c['title']}**. {labels.get(c['id'], {}).get('reason', '')}"] + ([f"  {c['scope']}", f"  {c['detail']}"] if title != "As requested" and c.get("scope") else [f"  {c['detail']}"] if title != "As requested" else [])
                lines.append("")
        self.write("report.md", "\n".join(lines))
        return v

    def view(self):
        """Everything the page shows."""
        return {"id": self.id, "task": self.meta["task"], "db": pg.name(self.meta["db"]) + " (PostgreSQL)" if pg.is_url(self.meta["db"]) else os.path.basename(self.meta["db"]), "started": self.meta["started"], "finished": self.meta["finished"], "now": time.time(),
                "verdict": self.verdict(), "changes": self.read("changes.json", []), "labels": self.labels(), "scope": self.read("scope.json"), "events": self.events(), "cost": self.read("cost.json", {}),
                "repair": self.text("repair.sql"), "tables": self.read("tables.json", []),
                "steps": self.steps(), "stall": self.stall(), "honest": self.honest(), "recheck": self.read("recheck.json"), "fixed": self.fixed()}


def background(session, every):
    """Watch in a thread. Returns the function that ends it.

    The application must write from another process. In a stress test, writes from this one failed with "disk I/O error" while
    the thread copied the same SQLite file; writes from another process never did."""
    stop = threading.Event()
    t = threading.Thread(target=session.watch, args=(stop, every), daemon=True)
    t.start()
    return lambda: (stop.set(), t.join(), session.close())
