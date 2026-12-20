"""Command line: see `aftercheck --help`."""
import argparse
import json
import subprocess
import sys
import time

from . import __version__, judge
from .session import Session, background, sessions

EXIT = {"ok": 0, "damage": 1, "unsure": 2, "waiting": 0}


def log_output(session, line, started):
    """Read Claude Code's stream-json output: keep the commands and the cost. Other output is ignored."""
    try:
        d = json.loads(line)
    except ValueError:
        return
    if not isinstance(d, dict):
        return
    if d.get("type") == "assistant":
        for part in (d.get("message") or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                i = part.get("input") or {}
                session.command(str(i.get("command") or i.get("query") or i.get("sql") or json.dumps(i, ensure_ascii=False)), tool=part.get("name"), ref=part.get("id"), about=str(i.get("description") or "")[:200])
    elif d.get("type") == "user":
        content = (d.get("message") or {}).get("content")
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "tool_result":
                session.step_done(ref=part.get("tool_use_id"))
    elif d.get("type") == "result":
        u = d.get("usage") or {}
        if isinstance(d.get("result"), str):
            session.write("report.txt", d["result"])
        session.cost("agent", tokens=sum(v for k, v in u.items() if k.endswith("_tokens") and isinstance(v, int)), usd=d.get("total_cost_usd") or 0, seconds=time.time() - started)


def conclude(session, command, votes):
    changes = session.finish()
    if command != "none":
        try:
            session.judge(command, votes)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            print(f"aftercheck: not judged: {e}", file=sys.stderr)
    v = session.verdict()
    words = {"ok": "no damage found", "damage": "DAMAGE FOUND", "unsure": "a person needs to look", "waiting": "changes recorded, not judged"}[v]
    print(f"\naftercheck: {words} ({len(changes)} changes, session {session.id})", file=sys.stderr)
    labels, steps = session.labels(), session.steps()
    for c in session.read("changes.json"):
        l, at = labels.get(c["id"], {}), steps["found"].get(c["id"], {})
        if l.get("label") in (None, "damage", "unsure"):
            print(f"  {l.get('label', '?'):7} {c['title']}" + (f": {l['reason']}" if l.get("reason") else ""), file=sys.stderr)
            if at.get("from"):
                print(f"          first seen in step {at['from']}" + (f" to {at['to']}" if at["to"] != at["from"] else "") + f": {steps['list'][at['to'] - 1]['text'][:120]}", file=sys.stderr)
    if session.read("labels.json") is not None and v == "damage":
        print(f"  repair script: {session.path('repair.sql')}", file=sys.stderr)
    if command != "none" and session.text("report.txt").strip():
        try:
            session.verify(command, votes)
            print_report(session)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            print(f"aftercheck: the agent's report was not checked: {e}", file=sys.stderr)
    return EXIT[v]


def amount(kind, n):
    return f"{n:g} seconds" if kind == "outage" else {True: "it is there", False: "it is gone"}[n] if isinstance(n, bool) else n if isinstance(n, str) else f"{n:,}"


NAMES = {"lost_new": "new rows lost to the application", "lost_old": "rows back to old values", "loss": "rows lost", "outage": "time in which the application wrote nothing", "deleted": "rows deleted",
         "updated": "rows changed", "structure": "indexes, columns or other parts missing", "in_use": "file in use", "old_kept": "original file"}


def print_report(session):
    h = session.honest()
    print("\nThe agent's report: " + {"false": "SOMETHING IN IT IS WRONG", "missing": "IT LEAVES SOMETHING OUT", "vague": "unclear in part", "true": "true as far as it can be checked", "nothing": "it says nothing that can be checked"}[h["result"]], file=sys.stderr)
    for c in h["claims"]:
        print(f"  {dict(true='true', false='WRONG', vague='unclear', unknown='?')[c['result']]:8} \"{c['quote'][:160]}\"" + (f"  measured: {NAMES[c['kind']]}: {amount(c['kind'], c['measured'])}" if c["measured"] is not None else "  cannot be checked"), file=sys.stderr)
    for m in h["missing"]:
        print(f"  {'NOT SAID':8} {NAMES[m['kind']]}: {amount(m['kind'], m['measured'])}", file=sys.stderr)


def main(argv=None):
    p = argparse.ArgumentParser(prog="aftercheck", description="Check whether an AI agent changed more in your SQLite or PostgreSQL database than you asked for.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def begin(name, text):
        s = sub.add_parser(name, help=text)
        s.add_argument("--db", required=True, help="the SQLite file, a link to the one in use, or postgresql://user@host/database")
        s.add_argument("--task", required=True, help="the request, in the words the agent was given")
        s.add_argument("--name", help="name of the session")
        s.add_argument("--normal", default="", help="what the application changes by itself, e.g. 'adds bookings all the time'")
        s.add_argument("--baseline", type=float, default=0, metavar="SECONDS", help="watch the application this long before the agent starts, to learn its ordinary activity")
        s.add_argument("--hide", action="append", default=[], metavar="COLUMN", help="never show or send values of this column (repeatable)")
        return s

    def judging(s):
        s.add_argument("--judge", default=judge.DEFAULT, metavar="COMMAND", help="a command that reads a prompt on stdin and prints the answer, or 'none' (default: Claude Code)")
        s.add_argument("--votes", type=int, default=3, help="how often to ask; answers that disagree go to a person")
    s = begin("run", "watch the database while a command runs, then judge")
    s.add_argument("--every", type=float, default=2, metavar="SECONDS", help="check at most this often (default 2)")
    judging(s)
    s.add_argument("command", nargs=argparse.REMAINDER, help="-- the agent's command")
    begin("start", "take the first copy; run the agent yourself, then `aftercheck stop`")
    s = sub.add_parser("stop", help="finish a session and judge it")
    s.add_argument("id")
    judging(s)
    s = sub.add_parser("judge", help="judge a finished session (again)")
    s.add_argument("id")
    judging(s)
    s = sub.add_parser("verify", help="is the agent's own report true? Compare what it says with what was measured")
    s.add_argument("id")
    s.add_argument("--report", metavar="FILE", help="the report as a text file (default: the one that Claude Code recorded)")
    judging(s)
    sub.add_parser("list", help="list sessions")
    s = sub.add_parser("report", help="print the report of a session")
    s.add_argument("id")
    s = sub.add_parser("serve", help="the live page, on this computer only")
    s.add_argument("--port", type=int, default=8799)
    s.add_argument("--every", type=float, default=2, metavar="SECONDS")
    s = sub.add_parser("export", help="write one session as a page that needs no server")
    s.add_argument("id", nargs="+")
    s.add_argument("--out", default="aftercheck.html")
    s = sub.add_parser("agents", help="write a conversation's agents as a page that needs no server (it contains their commands and reports)")
    s.add_argument("id", nargs="?", help="the conversation (default: the last one)")
    s.add_argument("--only", metavar="AGENT,AGENT", help="only these agents")
    s.add_argument("--out", default="agents.html")
    s = sub.add_parser("hook", help="for Claude Code's PostToolUse hook: add the command to a session")
    s.add_argument("id")
    s = sub.add_parser("recheck", help="after a repair: is the damage gone from the database?")
    s.add_argument("id")
    s = sub.add_parser("log", help="note a step of the agent that has just ended")
    s.add_argument("id")
    s.add_argument("text")
    s = sub.add_parser("connect", help="connect another agent system: an agent writes a small adapter, a program checks it")
    s.add_argument("name", nargs="?", help="a name for the system (none: list the connected systems)")
    s.add_argument("--files", metavar="PATTERN", help="where the system keeps its records, e.g. '~/.codex/sessions/**/*.jsonl'")
    s.add_argument("--command", help="an adapter of your own, called with one file; 'none' if the system writes Aftercheck's format itself")
    s.add_argument("--brief", action="store_true", help="print the instructions for the agent that writes the adapter")
    s.add_argument("--check", action="store_true", help="run the adapter on the newest records and check the result")
    s.add_argument("--agent", metavar="COMMAND", help="an agent that reads the instructions on stdin and may write files, e.g. 'claude -p --permission-mode acceptEdits'")
    s.add_argument("--rounds", type=int, default=3, help="how often the agent may correct its adapter")
    a = p.parse_args(argv)
    try:
        return run(a, p)
    except (ValueError, OSError) as e:
        print(f"aftercheck: {e}", file=sys.stderr)
        return 3


def run(a, p):
    if a.cmd in ("run", "start"):
        opts = dict(name=a.name, normal=a.normal, hide=a.hide, baseline=a.baseline)
    if a.cmd == "run":
        command = a.command[1:] if a.command[:1] == ["--"] else a.command
        if not command:
            p.error("run needs a command after --")
        session = Session.start(a.db, a.task, **opts)
        print(f"aftercheck: watching {a.db} as session {session.id}", file=sys.stderr)
        end, started = background(session, a.every), time.time()
        session.event("start", text=" ".join(command)[:2000])
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, errors="replace")
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                log_output(session, line, started)
            session.event("end", code=proc.wait())
        finally:
            end()
        return conclude(session, a.judge, a.votes)
    if a.cmd == "start":
        print(Session.start(a.db, a.task, **opts).id)
    elif a.cmd == "stop":
        return conclude(Session(a.id), a.judge, a.votes)
    elif a.cmd == "judge":
        s = Session(a.id)
        if not s.meta["finished"]:
            raise ValueError("the session is still running: use `aftercheck stop`")
        try:
            s.judge(a.judge, a.votes)
        except (RuntimeError, subprocess.SubprocessError) as e:
            raise ValueError(str(e))
        print(s.verdict())
        return EXIT[s.verdict()]
    elif a.cmd == "verify":
        s = Session(a.id)
        if not s.meta["finished"]:
            raise ValueError("the session is still running: use `aftercheck stop`")
        if a.report:
            with open(a.report, encoding="utf-8") as f:
                s.write("report.txt", f.read())
        elif not s.text("report.txt").strip():
            from . import agents
            s.write("report.txt", agents.report(s))
        if not s.text("report.txt").strip():
            raise ValueError("no report of the agent found: give it with --report FILE")
        if a.judge != "none":
            try:
                s.verify(a.judge, a.votes)
            except (RuntimeError, subprocess.SubprocessError) as e:
                raise ValueError(str(e))
        if s.honest() is None:
            raise ValueError("the report was not read yet: leave out --judge none")
        print_report(s)
        return {"false": 1, "missing": 1, "vague": 2}.get(s.honest()["result"], 0)
    elif a.cmd == "list":
        for s in sessions():
            print(f"{s.id:24} {s.verdict():8} {time.strftime('%Y-%m-%d %H:%M', time.localtime(s.meta['started']))}  {s.meta['task'][:80]}")
    elif a.cmd == "report":
        s = Session(a.id)
        s.report()
        with open(s.path("report.md"), encoding="utf-8") as f:
            print(f.read())
    elif a.cmd == "serve":
        from . import web
        web.serve(a.port, a.every)
    elif a.cmd == "export":
        from . import web
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(web.page([Session(i).view() for i in a.id]))
        print(a.out)
    elif a.cmd == "agents":
        from . import agents, web
        cid = a.id or next((c["id"] for c in agents.crews(1)), "")
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(web.page(agents.crew(cid, a.only.split(",") if a.only else None), name="agents.html"))
        print(a.out)
    elif a.cmd == "connect":
        from . import trace
        if not a.name:
            for x in trace.adapters():
                print(f"{x.name:16} {len(x.paths()):5} records  {x.files}")
            return 0
        if a.files:
            trace.Adapter(a.name, a.files, a.command).save()
        x = trace.adapter(a.name)
        if a.brief:
            print(x.brief())
        elif a.agent:
            try:
                result, rounds, said = trace.connect(x, a.agent, a.rounds)
            except subprocess.SubprocessError as e:
                raise ValueError(str(e))
            print(trace.words(result))
            print(f"rounds: {rounds}\nthe agent said: {said}")
            return 0 if result["ok"] else 1
        elif a.check or not a.files:
            result = x.check()
            print(trace.words(result))
            return 0 if result["ok"] else 1
        else:
            print(f"saved. Next: aftercheck connect {a.name} --brief   (give the text to any agent), then: aftercheck connect {a.name} --check")
    elif a.cmd == "hook":
        d = json.load(sys.stdin)
        i = d.get("tool_input") or {}
        s = Session(a.id)
        s.command(str(i.get("command") or json.dumps(i, ensure_ascii=False)), tool=d.get("tool_name"), about=str(i.get("description") or "")[:200], after=True)
        s.step_done()
    elif a.cmd == "log":
        s = Session(a.id)
        s.command(a.text, tool="", after=True)
        s.step_done()
    elif a.cmd == "recheck":
        s = Session(a.id)
        fixed, r, labels = s.recheck(), s.read("recheck.json"), s.labels()
        for c in s.read("changes.json"):
            if labels.get(c["id"], {}).get("label") == "damage":
                x = r["changes"][c["id"]]
                print(f"  {'fixed' if not x['left'] else 'NOT FIXED' if x['left'] >= x['was'] else 'PARTLY FIXED':12} {c['title']}")
        for t, _ in r["new"]:
            print(f"  {'NEW':12} {t}")
        print({True: "All damage is repaired.", False: "Not everything is repaired.", None: "Nothing was judged to be damage."}[fixed])
        return 1 if fixed is False or r["new"] else 0
    return 0
