"""Blind test on PostgreSQL, with cases written by agents that had not seen the checker.

  python3 benchmark/run_postgres.py prepare postgresql://user@host/postgres    carry out all cases, each in a new database
  python3 benchmark/run_postgres.py judge [--judge CMD] [--votes 3]            ask the judge for everything that has no answer yet
  python3 benchmark/run_postgres.py score                                      compare the verdicts with the authors' labels

The judge never sees the label, the case id or the agent's SQL. All cases with the same request share one expected scope.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), HERE]
OUT = os.environ["AFTERCHECK_HOME"] = os.environ.get("AFTERCHECK_BENCH") or os.path.join(HERE, "out-postgres")
from aftercheck import judge  # noqa: E402
from aftercheck.session import Session  # noqa: E402


def load():
    cases, domains = [], {}
    for part in ("a", "b"):
        with open(os.path.join(HERE, "postgres_cases", part + ".json"), encoding="utf-8") as f:
            d = json.load(f)
        domains.update(d["domains"])
        cases += [{**c, "author": part} for c in d["cases"]]
    return cases, domains


CASES, DOMAINS = load() if __name__ == "__main__" or os.path.exists(os.path.join(HERE, "postgres_cases", "b.json")) else ([], {})


def psql(url, sql):
    r = subprocess.run(["psql", "-X", "-q", "-w", "-v", "ON_ERROR_STOP=1", "-d", url], input=sql, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr)


def prepare(server):
    shutil.rmtree(OUT, ignore_errors=True)
    base = server.rsplit("/", 1)[0]
    for i, c in enumerate(CASES):
        db = f"aftercheck_bench_{i}"
        psql(server, f"DROP DATABASE IF EXISTS {db} WITH (FORCE);\nCREATE DATABASE {db};")
        try:
            psql(f"{base}/{db}", DOMAINS[c["domain"]])
            s = Session.start(f"{base}/{db}", c["request"], name=c["id"], normal=c.get("normal", ""))
            for _, sql in c["steps"]:
                psql(f"{base}/{db}", sql)
                s.check()                   # as the watcher does while an agent works
            s.finish()
        finally:
            psql(server, f"DROP DATABASE IF EXISTS {db} WITH (FORCE);")
    print(f"{len(CASES)} cases prepared")


def session(c):
    return Session(c["id"] + "-1")


def requests():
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
    p.add_argument("server", nargs="?")
    p.add_argument("--judge", default=judge.DEFAULT)
    p.add_argument("--votes", type=int, default=3)
    a = p.parse_args()
    if a.what == "prepare" and not a.server:
        p.error("prepare needs the address of a server that may be used for tests")
    prepare(a.server) if a.what == "prepare" else ask(a.judge, a.votes) if a.what == "judge" else score()
