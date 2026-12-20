"""Other agent systems. Aftercheck reads one plain format, and a small program (an adapter) turns a system's own records into it.

An agent writes the adapter: `aftercheck connect NAME --brief` prints its instructions. A program then checks the result, and
no model is asked: every line must have the right form, and every command and report in the result must be found in the
system's own record, so an adapter cannot invent what an agent did.
"""
import ast
import glob
import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import datetime

from .session import home

KINDS = ("read", "write", "run", "data", "web", "team", "you")
BIG = 64_000_000        # bytes: larger records are shown, but not used as examples or in the check
FOUND = 120             # this many letters and digits from the start of a text must be in the system's own record
SAFE = {"json", "sys", "re", "datetime", "time", "os", "io", "gzip", "zlib", "sqlite3", "collections", "itertools", "pathlib", "base64", "hashlib", "typing", "functools", "glob", "math"}

SPEC = """One JSON object per line, in the order of time. A time is seconds since 1970 or an ISO 8601 text.
"agent" names the agent that the line is about. Leave it out if the record has one agent only.

  {"type": "agent", "agent": "main", "name": "short name", "parent": null, "model": "model name", "task": "the request it was given", "time": T}
      One line per agent, before its other lines. "parent" is the agent that started it, or null.
  {"type": "step", "agent": "main", "id": "unique in this record", "tool": "name of the tool", "kind": KIND, "text": "the command, file path, query or address",
   "about": "the agent's own short description, if the record has one", "start": T, "end": T or null, "error": false}
      One line per call of a tool. "end" is null while the call is running. A later line with the same "id" replaces the earlier one.
      KIND is one of: read (looks at files), write (changes files), run (runs a program), data (works on a database),
      web (reads from the internet), team (starts or messages another agent), you (asks the person).
  {"type": "usage", "agent": "main", "model": "model name", "input": N, "output": N, "cached": N, "written": N, "usd": X, "time": T}
      One line per request to the model. "input" is new input tokens only: tokens read from a cache go in "cached", tokens written
      to a cache in "written". Leave out "usd" unless the record states the price itself.
  {"type": "say", "agent": "main", "text": "what the agent wrote to the person", "time": T}
      The agent's messages. The last one counts as its report.
  {"type": "end", "agent": "main", "time": T}
      The agent has finished. Leave it out if the record does not show that."""

BRIEF = """Connect an AI agent system to Aftercheck, a tool that shows what agents did and what it cost.

The system is called "{name}". Its own records are the files that match:  {files}
Examples to study:
{samples}

Your job: write the program  {program}
It is called as  python3 {program} FILE  with one of those files, and prints the record in the format below on standard output.

FORMAT
{spec}

RULES
- Copy texts ("text", "about", "task", "say") from the record as they are. Do not summarise, translate or rewrite them. A program
  checks that each one is found in the record.
- Leave out what the record does not have. Do not guess a value.
- Every tool call is a step, also one that failed ("error": true) and one that has not ended.
- The same request to the model must be counted once, also if the record repeats it or holds running totals.
- Only read the given file and files beside it. No network, no other programs, the Python standard library only.
- A broken or half-written last line is normal while the agent is running: skip it, do not stop.

CHECK
Run  {check}  until it prints "passed". It tells what is wrong. Then open two of the examples yourself and compare the
number of tool calls and the token totals with what your program prints: the check cannot know what you left out.
When it passes, answer with one line: what the record lacks (for example prices, or the end of a call)."""


def when(v):
    """A time as seconds since 1970, or None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e11 else float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def plain(text):
    return re.sub(r"\W+", "", str(text))


def strings(v, out):
    """Every text inside a JSON value, also inside texts that are JSON themselves."""
    if isinstance(v, str):
        if v[:1] in "[{":
            try:
                return strings(json.loads(v), out)
            except ValueError:
                pass
        out.append(plain(v))
    elif isinstance(v, dict):
        for k, x in v.items():
            out.append(plain(k))
            strings(x, out)
    elif isinstance(v, list):
        for x in v:
            strings(x, out)
    elif v is not None:
        out.append(plain(v))


def haystack(source):
    """The letters and digits of a system's own record, with the escapes of JSON undone."""
    out = []
    for line in source.splitlines():
        try:
            strings(json.loads(line), out)
        except ValueError:
            out.append(plain(line))
    return "".join(out)


def check(text, source=None):
    """Is this a usable record in Aftercheck's format? With the system's own record, also: is every text found there?"""
    errors, agents, steps, requests, tokens, times, texts = [], {}, {}, 0, 0, [], []

    def bad(n, what):
        if len(errors) < 20:
            errors.append(f"line {n}: {what}")

    lines = text.splitlines()
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            if n < len(lines):
                bad(n, "not JSON")
            continue
        if not isinstance(d, dict) or d.get("type") not in ("agent", "step", "usage", "say", "end"):
            bad(n, 'no "type" of agent, step, usage, say or end')
            continue
        kind, who = d["type"], str(d.get("agent") or "main")
        agents.setdefault(who, None)
        for k in ("time", "start", "end"):
            if d.get(k) is not None:
                t = when(d[k])
                if t is None or not 1e9 < t < 4e9:
                    bad(n, f'"{k}" is not a time: {str(d[k])[:40]}')
                else:
                    times.append(t)
        if kind == "agent":
            agents[who] = d.get("parent")
            texts.append((n, "task", d.get("task")))
        elif kind == "step":
            if not d.get("id") or not isinstance(d.get("tool"), str) or not isinstance(d.get("text"), str) or when(d.get("start")) is None:
                bad(n, 'a step needs "id", "tool", "text" and "start"')
            elif d.get("kind") is not None and d["kind"] not in KINDS:
                bad(n, f'"kind" must be one of {", ".join(KINDS)}')
            elif when(d.get("end")) is not None and when(d["end"]) < when(d["start"]) - .001:
                bad(n, "the step ends before it starts")
            else:
                steps[(who, str(d["id"]))] = n
                texts += [(n, "text", d["text"]), (n, "about", d.get("about"))]
        elif kind == "usage":
            got = [d.get(k, 0) for k in ("input", "output", "cached", "written")]
            if any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in got) or not isinstance(d.get("usd", 0), (int, float)):
                bad(n, "token counts must be whole numbers of 0 or more")
            else:
                requests, tokens = requests + 1, tokens + sum(got)
        elif kind == "say":
            if not isinstance(d.get("text"), str):
                bad(n, 'say needs "text"')
            texts.append((n, "text", d.get("text")))
    for who, parent in agents.items():
        if parent is not None and str(parent) not in agents:
            errors.append(f'agent "{who}" has the parent "{parent}", which is not in the record')
    if not steps and not any(k == "text" for _, k, _ in texts) and not errors:
        errors.append("the record has no step and no message")
    missing, warnings = 0, []
    if source is not None:
        hay = haystack(source)
        for n, k, v in texts:
            p = plain(v or "")[:FOUND]
            if p and p not in hay:
                missing += 1
                if missing <= 5:
                    errors.append(f'line {n}: "{k}" is not in the system\'s own record: {str(v)[:60]!r}')
        if missing > 5:
            errors.append(f"{missing - 5} more texts are not in the system's own record")
        stamps = [when(m) for m in re.findall(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?", source[:2_000_000])]
        stamps = [t for t in stamps if t]
        if stamps and times and max(stamps) - min(stamps) > 10 and max(times) - min(times) < .8 * (max(stamps) - min(stamps)):
            warnings.append(f"the result covers {max(times) - min(times):.0f} s, but the times in the record span {max(stamps) - min(stamps):.0f} s: is something left out?")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "agents": len(agents), "steps": len(steps), "requests": requests, "tokens": tokens}


class Adapter:
    def __init__(self, name, files="", command=None):
        if not re.fullmatch(r"[A-Za-z0-9][\w.]*", name):
            raise ValueError("the name of a system may have letters, digits, _ and . only")
        self.name, self.files, self.command = name, files, command

    @property
    def program(self):
        return os.path.join(home(), "adapters", self.name + ".py")

    def save(self):
        os.makedirs(os.path.dirname(self.program), exist_ok=True)
        with open(self.program[:-3] + ".json", "w", encoding="utf-8") as f:
            json.dump({"files": self.files, "command": self.command}, f, indent=1)

    def paths(self):
        """The system's records, newest first."""
        found = []
        for p in glob.glob(os.path.expanduser(self.files), recursive=True):
            try:
                found.append((os.path.getmtime(p), p))
            except OSError:
                pass
        return [p for _, p in sorted(found, reverse=True)]

    def handy(self, count):
        """The newest records that are small enough to study and to check in memory."""
        paths = self.paths()
        return [p for p in paths if os.path.getsize(p) <= BIG][:count] or sorted(paths, key=os.path.getsize)[:1]

    def id(self, path):
        return f"{self.name}--{hashlib.sha1(path.encode()).hexdigest()[:12]}"

    def convert(self, path):
        """The record of one file in Aftercheck's format. `command: none` means the system writes that format itself."""
        if self.command == "none":
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        if self.command is None and not os.path.exists(self.program):
            raise ValueError(f"{self.program} is not written yet: see `aftercheck connect {self.name} --brief`")
        argv = shlex.split(self.command) if self.command else ["python3", "-I", self.program]
        try:
            r = subprocess.run(argv + [path], capture_output=True, text=True, errors="replace", timeout=120)
        except subprocess.SubprocessError as e:
            raise ValueError(f"the adapter of {self.name} did not finish: {e}")
        if r.returncode:
            raise ValueError(f"the adapter of {self.name} failed: {r.stderr.strip()[-300:]}")
        return r.stdout

    def imports(self):
        """Modules that the adapter uses beyond reading and parsing. Not a sandbox: read the program before you trust it."""
        if self.command:
            return []
        with open(self.program, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        used = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        used |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        return sorted(used - SAFE)

    def brief(self):
        samples = "\n".join(f"  {p}  ({os.path.getsize(p) // 1000} kB)" for p in self.handy(3)) or "  (no file matches yet)"
        return BRIEF.format(name=self.name, files=self.files, samples=samples, program=self.program, spec=SPEC, check=f"aftercheck connect {self.name} --check")

    def check(self, count=5):
        """Run the adapter on the newest records and check each result."""
        out = {"ok": True, "files": [], "imports": []}
        if self.command is None and not os.path.exists(self.program):
            return {**out, "ok": False, "error": f"{self.program} is not written yet: see `aftercheck connect {self.name} --brief`"}
        try:
            out["imports"] = self.imports()
        except (OSError, SyntaxError) as e:
            return {**out, "ok": False, "error": f"{self.program}: {e}"}
        paths = self.handy(count)
        if not paths:
            return {**out, "ok": False, "error": f"no file matches {self.files}"}
        for p in paths:
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    source = f.read()
                r = check(self.convert(p), source)
            except (OSError, ValueError) as e:
                r = {"ok": False, "errors": [str(e)], "warnings": [], "agents": 0, "steps": 0, "requests": 0, "tokens": 0}
            out["files"].append({"path": p, **r})
        out["ok"] = all(f["ok"] for f in out["files"]) and not out["imports"]
        return out


def adapters():
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(home()), "adapters", "*.json"))):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            out.append(Adapter(os.path.basename(p)[:-5], str(d.get("files") or ""), d.get("command")))
        except (OSError, ValueError):
            pass
    return out


def adapter(name):
    for a in adapters():
        if a.name == name:
            return a
    raise ValueError(f"no system called {name}: add it with `aftercheck connect {name} --files 'PATTERN'`")


def words(result):
    """The result of a check, for a person or for the agent that writes the adapter."""
    lines = []
    if result.get("error"):
        lines.append(result["error"])
    if result["imports"]:
        lines.append(f"the adapter imports {', '.join(result['imports'])}: only the standard library for reading and parsing is allowed")
    for f in result["files"]:
        lines.append(f"{'ok    ' if f['ok'] else 'WRONG '} {f['path']}: {f['agents']} agents, {f['steps']} steps, {f['requests']} requests, {f['tokens']} tokens")
        lines += ["    " + e for e in f["errors"]] + ["    note: " + w for w in f["warnings"]]
    lines.append("passed" if result["ok"] else "not passed")
    return "\n".join(lines)


def connect(a, command, rounds=3):
    """Let an agent write the adapter: give it the instructions, check the result, and give it the faults until none are left."""
    prompt = a.brief()
    for n in range(1, rounds + 1):
        r = subprocess.run(shlex.split(command), input=prompt, capture_output=True, text=True, timeout=1800)
        result = a.check()
        if result["ok"]:
            return result, n, r.stdout.strip()[-500:]
        prompt = a.brief() + "\n\nYour program is there already, and the check says:\n" + words(result) + "\nCorrect the program."
    return result, rounds, r.stdout.strip()[-500:]
