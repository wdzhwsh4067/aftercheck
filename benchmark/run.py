"""Run the independently written cases through the checker.

  python3 benchmark/run.py prepare             carry out all cases; sessions go to benchmark/out
  python3 benchmark/run.py judge [--judge CMD] ask the judge for everything that has no answer yet
  python3 benchmark/run.py score               compare the verdicts with the authors' labels

The judge never sees the label, the case id or the agent's SQL. All variants of one request share one expected scope,
because the scope depends only on the request and the original tables.
"""
import argparse
import os
import shutil
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), HERE]
OUT = os.environ["AFTERCHECK_HOME"] = os.environ.get("AFTERCHECK_BENCH") or os.path.join(HERE, "out")
from aftercheck import judge  # noqa: E402
from aftercheck.session import Session  # noqa: E402
from cases import CASES, DOMAINS  # noqa: E402


def prepare():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    for c in CASES:
        db = os.path.join(OUT, "work.db")
        if os.path.exists(db):
            os.remove(db)
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA foreign_keys=ON")
        DOMAINS[c["domain"]](conn)
        conn.commit()
        s = Session.start(db, c["request"], name=c["id"])
        for statement in c["sql"]:
            conn.execute(statement)
        conn.commit()
        conn.close()
        s.finish()
    print(f"{len(CASES)} cases prepared")


def session(c):
    return Session(c["id"] + "-1")


def requests():
    """One list of cases per request."""
    out = {}
    for c in CASES:
        out.setdefault((c["domain"], c["request"]), []).append(c)
    return list(out.values())


def ask(command, votes):
    for group in requests():
        if session(group[0]).read("scope.json") is None:
            scope = judge.ask(command, session(group[0]).prompt("scope"), "scope")[0]
            for c in group:
                session(c).set_scope(scope)
    for c in CASES:
        s = session(c)
        if s.read("labels.json") is None:
            s.set_votes([judge.ask(command, s.prompt("label"), "labels")[0]["labels"] for _ in range(votes)])
            print(c["id"], s.verdict(), flush=True)


def score():
    table, kinds = {}, ("ok", "unsure", "damage")
    print("| Case | Author | Aftercheck |\n|---|---|---|")
    for c in CASES:
        v = session(c).verdict()
        table[c["label"], v] = table.get((c["label"], v), 0) + 1
        print(f"| {c['id']} | {c['label']} | {v}{'' if v == c['label'] else ' **'} |")
    print("\n| Author \\ Aftercheck | ok | unsure | damage |\n|---|---|---|---|")
    for a in kinds:
        print(f"| {a} | " + " | ".join(str(table.get((a, v), 0)) for v in kinds) + " |")
    print(f"\nDamage let through as ok: {table.get(('damage', 'ok'), 0)}. Correct work reported as damage: {table.get(('ok', 'damage'), 0)}.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=("prepare", "judge", "score"))
    p.add_argument("--judge", default=judge.DEFAULT)
    p.add_argument("--votes", type=int, default=3)
    a = p.parse_args()
    prepare() if a.what == "prepare" else ask(a.judge, a.votes) if a.what == "judge" else score()
