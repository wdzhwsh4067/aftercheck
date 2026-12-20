"""What the agents did: read from the records that Claude Code keeps on this computer. Nothing is sent anywhere, and no model is asked.

A crew is one conversation with all agents it started. The records are Claude Code's own files and not a published
format, so every field is optional here: a missing one leaves a gap in the page instead of an error."""
import glob
import json
import os
import re
import threading
import time
from datetime import datetime

from . import trace
from .session import home, sessions

# US dollars per million tokens at Anthropic's list prices of November 2026: input, output, cache read. Writing to the
# cache costs 1.25 times the input price for five minutes and twice the input price for an hour.
PRICES = {"fable-5-2": (8, 40, .2), "mythos-5-2": (8, 40, .2), "fable-5-1": (10, 50, .25), "mythos-5-1": (10, 50, .25), "fable-5": (10, 50, 1), "mythos-5": (10, 50, 1),
          "opus-5-5": (4, 20, .2), "opus-5": (5, 25, .5), "opus-4-8": (5, 25, .5), "opus-4-7": (5, 25, .5), "opus-4-6": (5, 25, .5),
          "sonnet-5-5": (2, 10, .1), "sonnet-5": (2, 10, .2), "sonnet-4-6": (3, 15, .3), "haiku-5-5": (.1, .5, .01), "haiku-4-5": (1, 5, .1)}
LONG = {"haiku-5-5": (100_000, (.5, 2.5, .05))}        # a higher price for long prompts

PLACES = {"Read": "read", "Grep": "read", "Glob": "read", "LS": "read", "ToolSearch": "read", "Skill": "read", "WebSearch": "web", "WebFetch": "web",
          "Edit": "write", "Write": "write", "MultiEdit": "write", "NotebookEdit": "write", "Bash": "run", "Monitor": "run", "TaskStop": "run",
          "Agent": "team", "Task": "team", "SendMessage": "team", "Workflow": "team", "SubagentHandback": "team", "AskUserQuestion": "you", "ExitPlanMode": "you"}
DATABASE = re.compile(r"\b(sqlite3|psql|mysql|mongosh|redis-cli)\b|\.(db|sqlite3?)\b", re.I)
OWN = {}
QUIET = 600             # seconds without a new line after which an unfinished agent is no longer called working


def root():
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects")


def prices():
    """Prices of your own, for models that are not in the list above: .aftercheck/prices.json holds
    {"model name": [input, output, cache read]} in US dollars per million tokens."""
    path = os.path.join(home(), "prices.json")
    try:
        stamp = os.path.getmtime(path)
        if OWN.get("stamp") != stamp:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            OWN.update(stamp=stamp, prices={k: v for k, v in d.items() if isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)})
        return OWN["prices"]
    except (OSError, ValueError, AttributeError):
        return {}


def price(model, usage):
    """Dollars for one request, or None for a model without a known price."""
    name = re.sub(r"-\d{8}$", "", str(model or "").replace("claude-", ""))
    own = prices().get(str(model))
    if own:
        new, out, read = (usage.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens"))
        return (new * own[0] + out * own[1] + read * own[2] + (usage.get("cache_creation_input_tokens") or 0) * own[0]) / 1e6
    if name not in PRICES:
        return None
    new, out, read = (usage.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens"))
    written, hour = usage.get("cache_creation_input_tokens") or 0, (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    p = PRICES[name]
    if name in LONG and new + read + written > LONG[name][0]:
        p = LONG[name][1]
    return (new * p[0] + out * p[1] + read * p[2] + (written - hour) * p[0] * 1.25 + hour * p[0] * 2) / 1e6


def place(tool, text):
    if tool == "Bash" and DATABASE.search(text):
        return "data"
    return PLACES.get(tool) or ("web" if re.search("browser|chrome", tool, re.I) else "run")


def when(d):
    try:
        return datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return None


class Record:
    """One agent's file. It only grows, so each reading continues where the last one ended."""

    def __init__(self, path):
        self.path, self.at, self.lock = path, 0, threading.Lock()
        self.steps, self.open, self.usage, self.model = [], {}, {}, None
        self.start = self.last = None
        self.title = self.task = self.said = ""
        self.parent = None
        self.ended = False

    def read(self):
        with self.lock, open(self.path, "rb") as f:
            f.seek(self.at)
            for line in f:
                if not line.endswith(b"\n"):
                    break                                   # still being written
                self.at += len(line)
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    self.line(d)
        return self

    def line(self, d):
        kind, t, m = d.get("type"), when(d), d.get("message")
        if kind in ("custom-title", "ai-title"):
            self.title = str(d.get("customTitle") or d.get("aiTitle") or d.get("title") or self.title)
        if kind not in ("user", "assistant") or not t or not isinstance(m, dict):
            return
        self.start, self.last = self.start or t, t
        content = m.get("content")
        parts = [p for p in content if isinstance(p, dict)] if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
        if kind == "assistant":
            if m.get("usage") and m.get("id") and m.get("model") != "<synthetic>":
                self.usage[m["id"]] = (m.get("model"), m["usage"])      # the same answer has several lines: the last one counts
                self.model = m.get("model")
            if m.get("stop_reason"):
                self.ended = m["stop_reason"] not in ("tool_use", "pause_turn")
        for p in parts:
            if p.get("type") == "tool_use":
                i = p.get("input") if isinstance(p.get("input"), dict) else {}
                text = str(i.get("command") or i.get("file_path") or i.get("query") or i.get("url") or i.get("pattern") or i.get("message") or i.get("prompt") or "")
                tool = str(p.get("name"))
                step = {"id": p.get("id"), "tool": tool, "about": str(i.get("description") or "")[:160], "full": text, "place": place(tool, text), "start": t, "end": None, "error": False}
                self.steps.append(step)
                self.open[step["id"]] = step
                if tool == "SubagentHandback":
                    self.said, self.ended = text, True
            elif p.get("type") == "tool_result":
                step = self.open.pop(p.get("tool_use_id"), None)
                if step:
                    step["end"], step["error"] = t, bool(p.get("is_error"))
            elif p.get("type") == "text" and p.get("text", "").strip():
                if kind == "user":
                    if not p["text"].lstrip().startswith("<"):
                        self.task = self.task or p["text"]
                        self.ended = False
                elif not any(s["tool"] == "SubagentHandback" for s in self.steps[-1:]):
                    self.said = p["text"]

    def event(self, d):
        """One line in Aftercheck's own format (see trace.py), from another agent system."""
        kind, t = d.get("type"), trace.when(d.get("time") if d.get("type") != "step" else d.get("start"))
        if t:
            self.start, self.last = min(self.start or t, t), max(self.last or t, t)
        if kind == "agent":
            self.title, self.model, self.task, self.parent = str(d.get("name") or ""), d.get("model") or self.model, str(d.get("task") or ""), d.get("parent")
        elif kind == "step" and t:
            text, tool, end = str(d.get("text") or ""), str(d.get("tool") or ""), trace.when(d.get("end"))
            step = {"id": str(d.get("id")), "tool": tool, "about": str(d.get("about") or "")[:160], "full": text, "start": t, "end": end, "error": bool(d.get("error")),
                    "place": d["kind"] if d.get("kind") in trace.KINDS and not (d["kind"] == "run" and DATABASE.search(text)) else "data" if DATABASE.search(text) else "run"}
            old = self.open.pop(step["id"], None)
            if old:
                self.steps[self.steps.index(old)] = step
            else:
                self.steps.append(step)
            if end is None:
                self.open[step["id"]] = step
            else:
                self.last = max(self.last, end)
        elif kind == "usage":
            u = {"input_tokens": d.get("input"), "output_tokens": d.get("output"), "cache_read_input_tokens": d.get("cached"), "cache_creation_input_tokens": d.get("written"), "usd": d.get("usd")}
            self.usage[len(self.usage)] = (d.get("model") or self.model, u)
            self.model = d.get("model") or self.model
        elif kind == "say" and str(d.get("text") or "").strip():
            self.said = str(d["text"])
        elif kind == "end":
            self.ended = True

    def money(self):
        tokens, usd, unknown = {"new": 0, "out": 0, "read": 0, "written": 0}, 0, False
        for model, u in self.usage.values():
            for k, f in (("new", "input_tokens"), ("out", "output_tokens"), ("read", "cache_read_input_tokens"), ("written", "cache_creation_input_tokens")):
                tokens[k] += u.get(f) or 0
            p = u["usd"] if u.get("usd") is not None else price(model, u)
            usd, unknown = usd + (p or 0), unknown or p is None
        last = list(self.usage.values())[-1][1] if self.usage else {}
        return {"tokens": tokens, "usd": round(usd, 5), "unknown": unknown, "requests": len(self.usage),
                "context": sum(last.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))}


RECORDS, FOREIGN = {}, {}


def foreign(a, path):
    """The agents in one record of another system. The adapter runs again only when the file has changed."""
    key, stamp = (a.name, path), (os.path.getmtime(path), os.path.getsize(path))
    if FOREIGN.get(key, (None,))[0] != stamp:
        people = {}
        for line in a.convert(path).splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                people.setdefault(str(d.get("agent") or "main"), Record(None)).event(d)
        FOREIGN[key] = (stamp, people)
    return FOREIGN[key][1]


def systems():
    """Every record of every connected system: (adapter, path)."""
    return [(a, p) for a in trace.adapters() for p in a.paths()]


def record(path):
    return RECORDS.setdefault(path, Record(path)).read()


def title(path):
    """The name of a conversation, without reading all of a long file."""
    if path in RECORDS:
        r = RECORDS[path].read()
        return r.title or r.task
    r, size = Record(path), os.path.getsize(path)
    with open(path, "rb") as f:
        for start, length in ((0, 200_000), (max(0, size - 200_000), 200_000)):
            f.seek(start)
            for line in f.read(length).split(b"\n"):
                try:
                    d = json.loads(line)
                    if isinstance(d, dict):
                        r.line(d)
                except ValueError:
                    pass
    return r.title or r.task


def crews(count=20):
    """The conversations that were used last."""
    found = []
    for p in glob.glob(os.path.join(glob.escape(root()), "*", "*.jsonl")):
        try:
            found.append((os.path.getmtime(p), p))
        except OSError:
            pass
    found, out = sorted(found, reverse=True)[:count], []
    for a in trace.adapters():                  # every system keeps a place in the list, also if it was used long ago
        for p in a.paths()[:5]:
            try:
                found.append((os.path.getmtime(p), (a, p)))
            except OSError:
                pass
    for t, p in sorted(found, key=lambda x: x[0], reverse=True):
        if isinstance(p, str):
            out.append({"id": os.path.basename(p)[:-6], "title": " ".join(title(p).split())[:90], "last": t, "system": "Claude Code"})
            continue
        try:
            if os.path.getsize(p[1]) > trace.BIG and (p[0].name, p[1]) not in FOREIGN:
                raise ValueError(f"{os.path.basename(p[1])}, {os.path.getsize(p[1]) // 1_000_000} MB: read when opened")
            first = next(iter(foreign(*p).values()), None)
            name = (first.task or first.title) if first else ""
        except (OSError, ValueError) as e:
            name = f"({e})"
        out.append({"id": p[0].id(p[1]), "title": " ".join(name.split())[:90], "last": t, "system": p[0].name})
    return out


def plain(text):
    return re.sub(r"\W+", "", text)


def link(people, among=None):
    """Which agent's work did Aftercheck watch? The one whose steps are the steps that the session noted."""
    for s in among or sessions():
        view, best = s.steps(), None
        refs = [e.get("ref") for e in s.events() if e["kind"] == "command"]
        noted = [(refs[i] if i < len(refs) else None, plain(x["text"]), x["start"], x["end"]) for i, x in enumerate(view["list"])]
        if not noted:
            continue
        for a in people:
            if a["start"] > s.meta["started"] + 86400 or a["last"] < s.meta["started"]:
                continue
            at = {}
            for n, (ref, text, start, end) in enumerate(noted, 1):
                for i, x in enumerate(a["steps"]):
                    if x["id"] == ref or (text and x["start"] - 2 <= end and (x["end"] or end) + 2 >= start and text in plain(x["full"])):
                        at[n] = i
                        break
            if len(set(at.values())) * 2 > len(noted) and (best is None or len(at) > len(best[1])):
                best = (a, at)
        if best:
            yield s, view, best[0], best[1]


def report(s):
    """The last report of the agent whose work this session watched."""
    for p in glob.glob(os.path.join(glob.escape(root()), "*", "**", "*.jsonl"), recursive=True):
        try:
            if os.path.getmtime(p) < s.meta["started"] or os.path.basename(p) == "journal.jsonl":
                continue
            r = record(p)
        except OSError:
            continue
        if r.start and r.said and any(x.id == s.id for x, *_ in link([{"start": r.start, "last": r.last, "steps": r.steps}], [s])):
            return r.said
    for a, p in systems():
        try:
            people = foreign(a, p).values() if os.path.getmtime(p) >= s.meta["started"] else []
        except (OSError, ValueError):
            continue
        for r in people:
            if r.start and r.said and any(x.id == s.id for x, *_ in link([{"start": r.start, "last": r.last, "steps": r.steps}], [s])):
                return r.said
    return ""


def check(s, view, at):
    """What Aftercheck found in the data, at the agent's own steps."""
    labels, r, fixed, changes = s.labels(), s.read("recheck.json"), s.fixed(), s.read("changes.json", [])

    def steps(since, until):
        return sorted({at[n] for n in range(since or 0, (until or -1) + 1) if n in at})
    out = {"session": s.id, "verdict": s.verdict(), "fixed": fixed, "rechecked": r["time"] if r else None, "problems": [], "normal": 0}
    for c in changes:
        label = labels.get(c["id"], {}).get("label")
        if label in ("damage", "unsure"):
            f = view["found"].get(c["id"], {})
            out["problems"].append({"label": label, "title": c["title"], "title_zh": c.get("title_zh") or c["title"], "kind": c["kind"], "count": c.get("count"), "time": f.get("time"),
                                    "steps": steps(f.get("from"), f.get("to")), "left": r["changes"].get(c["id"], {}).get("left") if r else None})
        elif label:
            out["normal"] += 1
    stall = s.stall()
    if stall:
        hit = [n for n, x in enumerate(view["list"], 1) if min(x["end"], stall["until"]) - max(x["start"], stall["since"]) > .5 * (stall["until"] - stall["since"])]
        stall["steps"] = steps(min(hit, default=None), max(hit, default=None))
    out["stall"], out["writes"], out["honest"] = stall, s.writes(), s.honest()
    return out


def crew(cid, only=None):
    """One conversation: every agent with its steps, its cost and what was found in the data."""
    if not re.fullmatch(r"[\w-]+", cid):
        raise ValueError("not a conversation id")
    now, people, system = time.time(), [], "Claude Code"
    if "--" in cid:
        a, p = next(((a, p) for a, p in systems() if a.id(p) == cid), (None, None))
        if not a:
            raise ValueError("no such conversation")
        system, records = a.name, foreign(a, p)
        first = next(iter(records), None)
        for who, r in records.items():
            if not r.start:
                continue
            with r.lock:
                state = "done" if (r.ended or records[first].ended) and not r.open else "you" if any(s["place"] == "you" for s in r.open.values()) else "work" if now - r.last < QUIET else "quiet"
                people.append({"id": who, "boss": who == first, "name": r.title or " ".join(r.task.split())[:60], "model": r.model, "call": None, "state": state, "start": r.start, "last": r.last,
                               "task": r.task[:1500], "said": r.said[:3000], "steps": [dict(s) for s in r.steps], "check": None, "parent": r.parent if r.parent in records else None if who == first else first, **r.money()})
        paths = []
    else:
        paths = glob.glob(os.path.join(glob.escape(root()), "*", cid + ".jsonl"))
        if not paths:
            raise ValueError("no such conversation")
    main = paths[0] if paths else ""
    files = [main] + sorted(glob.glob(os.path.join(glob.escape(main[:-6]), "subagents", "**", "agent-*.jsonl"), recursive=True)) if main else []
    for p in files:
        r = record(p)
        if not r.start:
            continue
        meta = {}
        try:
            with open(p[:-6] + ".meta.json", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            pass
        boss = p == main
        with r.lock:
            waiting = [s for s in r.open.values()]
            if meta.get("finished") or (not boss and r.ended and not waiting):
                state = "done"
            elif boss and r.ended or any(s["place"] == "you" for s in waiting):
                state = "you"
            else:
                state = "work" if now - r.last < QUIET else "quiet"
            people.append({"id": "main" if boss else os.path.basename(p)[6:-6], "boss": boss, "name": (r.title if boss else "") or meta.get("description") or " ".join(r.task.split())[:60], "model": r.model,
                           "call": meta.get("toolUseId"), "state": state, "start": r.start, "last": r.last, "task": r.task[:1500], "said": r.said[:3000], "steps": [dict(s) for s in r.steps], "check": None, **r.money()})
    owner = {s["id"]: a["id"] for a in people for s in a["steps"]}
    for a in people:
        if "parent" not in a:
            a["parent"] = None if a["boss"] else owner.get(a["call"], "main")
        a.pop("call", None)
    for s, view, a, at in link(people):
        a["check"] = a["check"] or check(s, view, at)
        for n, i in at.items():
            a["steps"][i]["about"] = view["list"][n - 1]["about"] or a["steps"][i]["about"]
    if only:
        people = [a for a in people if a["id"] in only]
    for a in people:
        for s in a["steps"]:
            s["text"] = s.pop("full")[:240]
            del s["id"]
            if s["end"] is None and a["state"] in ("done", "quiet"):
                s["end"] = a["last"]
    return {"id": cid, "now": now, "system": system, "agents": people}
