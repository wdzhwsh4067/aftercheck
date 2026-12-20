"""Compare two copies of a database and describe every change as a plain fact. Copies are SQLite files, also those of PostgreSQL.

Everything here is done by SQLite itself on copies, so a comparison never locks the live database and does not load
tables into memory. The copy taken before the work is the main schema of the connection; `now` is the copy taken later.
If the application was pointed at a different file in the meantime, `old` is a later copy of the original file.
"""
import itertools
import os
import re
import sqlite3
import time
from urllib.parse import quote

from . import pg

LOW = 12            # a column with at most this many different values is listed value by value
SAMPLE = 8          # example rows kept per change


def q(name):
    return '"' + name.replace('"', '""') + '"'


def kq(k):
    """Quote a key column. SQLite's row number is not a real column and must stay bare."""
    return k if k == "_rowid_" else q(k)


def uri(path):
    return "file:" + quote(os.path.abspath(path)) + "?mode=ro"


def copy(source, target, like=None):
    """A consistent copy of a live database, made with SQLite's own backup or through psql."""
    if pg.is_url(source):
        return pg.copy(source, target, like)
    part = target + ".part"
    if os.path.exists(part):
        os.remove(part)
    src = sqlite3.connect(uri(source), uri=True, timeout=30)
    dst = sqlite3.connect(part)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
        src.close()
    os.replace(part, target)


def show(v):
    if v is None:
        return "NULL"
    s = f"<{len(v)} bytes>" if isinstance(v, bytes) else str(v)
    return s if len(s) <= 60 else s[:57] + "..."


def plural(n, word="row"):
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def tables(before, now):
    """Every table with its number of rows and its links, before and now: what the page needs to draw the database."""
    out = {}
    for when, path in (("before", before), ("now", now)):
        db = sqlite3.connect(uri(path), uri=True)
        try:
            facts = pg.meta(None, db=db)
            for name, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name <> ?", (pg.META,)).fetchall():
                if (sql or "").upper().startswith("CREATE VIRTUAL"):
                    continue
                links = [f[:2] for f in facts["tables"][name]["fks"]] if facts else [[f[3], f[2]] for f in db.execute(f"PRAGMA foreign_key_list({q(name)})")]
                out.setdefault(name, {"name": name})[when] = {"rows": db.execute(f"SELECT count(*) FROM {q(name)}").fetchone()[0], "links": links}
        finally:
            db.close()
    return list(out.values())


def identity(path):
    """Table -> a number that changes when the table is replaced by another one of the same name."""
    db = sqlite3.connect(uri(path), uri=True)
    try:
        facts = pg.meta(None, db=db)
        return {t: v["oid"] for t, v in facts["tables"].items()} if facts else dict(db.execute("SELECT name, rootpage FROM sqlite_master WHERE type = 'table'"))
    finally:
        db.close()


class Comparison:
    def __init__(self, before, now, old=None, hide=(), scope=None, moved=None, repair=None, seen=()):
        self.db = sqlite3.connect(uri(before), uri=True)
        deadline = [0]                      # the expected scope is written by a model: no single statement may run forever
        self.db.set_progress_handler(lambda: deadline[0] and time.monotonic() > deadline[0], 100000)
        self.deadline = deadline
        self.db.execute("ATTACH ? AS now", (uri(now),))
        if old:
            self.db.execute("ATTACH ? AS old", (uri(old),))
        self.seen = {}                      # copies taken during the work, just before a table was replaced -> the replaced tables
        for i, path in enumerate(seen):
            self.db.execute(f"ATTACH ? AS seen{i}", (uri(path),))
            was, new = identity(path), identity(now)
            self.seen[f"seen{i}"] = {t for t in was if t in new and was[t] != new[t]}
        self.hide, self.scope, self.moved = {h.lower() for h in hide}, scope or [], moved
        self.out, self.n = [], 0
        self.pb, self.pa = pg.meta(None, "main", self.db), pg.meta(None, "now", self.db)       # None for SQLite databases
        self.b, self.a = self.schema("main"), self.schema("now")
        self.o = self.schema("old") if old else {}
        self.source = {}                    # change id -> the table that holds the writes left behind
        self.sets = {}                      # change id -> the rows to put back if the change is judged to be damage
        self.missing = {}                   # table -> temp table with the keys of its missing rows
        try:
            self.run()
            self.repair_sql = self.repair(*repair) if repair else ""
        finally:
            self.db.close()

    # -- helpers -----------------------------------------------------------------------------------------------------
    def rows(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def schema(self, s):
        out = {}
        listing = self.rows(f"SELECT name, sql FROM {s}.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name <> '{pg.META}'")
        for name, sql in listing:
            info = self.rows(f"PRAGMA {s}.table_info({q(name)})")
            fks = {}
            for f in self.rows(f"PRAGMA {s}.foreign_key_list({q(name)})"):
                fks.setdefault(f[0], []).append((f[3], f[2], f[4]))
            out[name] = {"cols": [c[1] for c in info], "type": {c[1]: c[2].upper() for c in info}, "notnull": {c[1] for c in info if c[3]},
                         "default": {c[1]: c[4] for c in info if c[4] is not None}, "key": [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]],
                         "fks": [f[0] for f in fks.values() if len(f) == 1],
                         "virtual": (sql or "").upper().startswith("CREATE VIRTUAL"), "sql": sql}
        for name, v in (({"main": self.pb, "now": self.pa}.get(s) or {}).get("tables") or {}).items():
            c = v["cols"]
            out[name].update(type={x: d["type"].upper() for x, d in c.items()}, notnull={x for x, d in c.items() if d["notnull"]}, fks=[tuple(f[:3]) for f in v["fks"]],
                             default={x: d["default"] or "its automatic number" for x, d in c.items() if d["default"] or d["identity"]})
        return {t: v for t, v in out.items() if not v["virtual"]}

    def key(self, t):
        """Columns that identify a row. A table without a usable primary key falls back to SQLite's row number."""
        k = self.b[t]["key"]
        return k if k and all(c in self.a.get(t, self.b[t])["cols"] for c in k) else ["_rowid_"]

    def on(self, t, x, y):
        return " AND ".join(f"{x}.{kq(k)} = {y}.{kq(k)}" for k in self.key(t))

    def on_temp(self, t, x, tmp):
        return " AND ".join(f"{x}.{kq(k)} = {tmp}.k{i}" for i, k in enumerate(self.key(t)))

    def keep(self, t, where, frm=None):
        """Store the keys of some original rows in a temporary table, and return its name and size."""
        self.n += 1
        tmp, ks = f"temp.ac_{self.n}", self.key(t)
        self.db.execute(f"CREATE TEMP TABLE ac_{self.n} AS SELECT {', '.join(f'b.{kq(k)} AS k{i}' for i, k in enumerate(ks))} FROM {frm or f'main.{q(t)} b'} WHERE {where}")
        self.db.execute(f"CREATE INDEX temp.ac_{self.n}_i ON ac_{self.n}({', '.join(f'k{i}' for i in range(len(ks)))})")
        return tmp, self.one(f"SELECT count(*) FROM {tmp}")[0]

    def add(self, kind, en, zh, detail="", **d):
        self.out.append({"id": f"C{len(self.out) + 1}", "kind": kind, "title": en, "title_zh": zh, "detail": " ".join(detail.split()), **d})

    def val(self, c, v):
        return "(hidden)" if c.lower() in self.hide and v is not None else show(v)

    def sample(self, t, tmp, outside=None):
        """Example rows, before and after. Rows outside the expected scope, if any: they are what a reviewer needs."""
        cols, a = self.b[t]["cols"], self.a.get(t)
        shared = [c for c in cols if a and c in a["cols"]]
        join = f"LEFT JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')}" if a else ""
        sel = [f"b.{q(c)}" for c in cols] + ([f"a.{q(c)}" for c in shared] + [f"a.{kq(self.key(t)[0])} IS NOT NULL"] if a else [])
        out = []
        for r in self.rows(f"SELECT {', '.join(sel)} FROM (SELECT * FROM {outside or tmp} LIMIT {SAMPLE}) x JOIN main.{q(t)} b ON {self.on_temp(t, 'b', 'x')} {join}"):
            new = dict(zip(shared, r[len(cols):])) if a and r[-1] else None
            out.append({"before": {c: self.val(c, v) for c, v in zip(cols, r)}, "after": {c: self.val(c, v) for c, v in new.items()} if new else None})
        return out

    def profile(self, s, t, cols, tmp, count, skip=()):
        """How the affected rows differ from the other rows, column by column."""
        cols, out = [c for c in cols if c not in skip], []
        if not cols:
            return ""
        join = f"{s}.{q(t)} b LEFT JOIN {tmp} x ON {self.on_temp(t, 'b', 'x')}"
        agg = ", ".join(f"count(b.{q(c)}), min(b.{q(c)}), max(b.{q(c)}), count(DISTINCT b.{q(c)}), sum(typeof(b.{q(c)}) IN ('integer','real'))" for c in cols)
        got = {r[0]: r[1:] for r in self.rows(f"SELECT x.k0 IS NOT NULL, count(*), {agg} FROM {join} GROUP BY 1")}
        hit, rest = got.get(1), got.get(0)
        if not hit:
            return ""
        for i, c in enumerate(cols):
            n, lo, hi, d, num = hit[1 + 5 * i:6 + 5 * i]
            rn, rlo, rhi, rd, _ = rest[1 + 5 * i:6 + 5 * i] if rest else (0, None, None, 0, 0)
            nulls = f", {hit[0] - n:,} NULL" if n < hit[0] else ""
            if c.lower() in self.hide:
                out.append(f"{c}: {d:,} different (hidden){nulls}")
            elif count <= 3:
                out.append(f"{c}: " + ", ".join(show(r[0]) for r in self.rows(f"SELECT b.{q(c)} FROM {join} WHERE x.k0 IS NOT NULL")))
            elif max(d, rd) <= LOW:
                f = lambda flag: ", ".join(f"{show(v)} x{k:,}" for v, k in self.rows(f"SELECT b.{q(c)}, count(*) FROM {join} WHERE (x.k0 IS NOT NULL) = {flag} GROUP BY 1 ORDER BY 2 DESC LIMIT {LOW + 1}"))
                out.append(f"{c}: {f(1)}" + (f" (other rows: {f(0)})" if rest else ""))
            elif num or (isinstance(lo, str) and lo[:2].isdigit() and len(lo) >= 8 and lo[4:5] == "-"):
                out.append(f"{c}: {show(lo)} to {show(hi)}{nulls}" + (f" (other rows: {show(rlo)} to {show(rhi)}{f', {rest[0] - rn:,} NULL' if rn < rest[0] else ''})" if rest else ""))
            else:
                out.append(f"{c}: {d:,} different value{'s' if d != 1 else ''}" + (f", e.g. {show(lo)}" if d else "") + nulls)
        return "; ".join(out)

    # -- the expected scope --------------------------------------------------------------------------------------------
    def in_scope(self, t, action, tmp, column=None):
        """Count the affected rows inside and outside the rows the request covers, as written down before seeing the changes."""
        rules = [r for r in self.scope if r.get("table", "").lower() == t.lower() and r.get("action") == action
                 and (action == "delete" or column.lower() in [c.lower() for c in (r.get("set") or {})])]
        if not rules:
            others = [r for r in self.scope if r.get("table", "").lower() == t.lower()]
            if not self.scope:
                return "", {}, None
            return (f"The expected scope, written before seeing the changes, has no {action} of this "
                    + ("table" if action == "delete" else f"column (it names for this table: {', '.join(r['action'] for r in others) or 'nothing'})") + "."), {"inside": 0}, None
        where = " OR ".join(f"({r.get('where') or '1'})" for r in rules)
        try:
            self.deadline[0] = time.monotonic() + 60
            exp, n = self.keep(t, where, f"{q(t)} AS b")
        except sqlite3.Error as e:
            return f"(The expected scope could not be evaluated: {e}.)", {}, None
        finally:
            self.deadline[0] = 0
        same = " AND ".join(f"x.k{i} IS e.k{i}" for i in range(len(self.key(t))))
        inside = self.one(f"SELECT count(*) FROM {tmp} x WHERE EXISTS(SELECT 1 FROM {exp} e WHERE {same})")[0]
        total = self.one(f"SELECT count(*) FROM {tmp}")[0]
        self.n += 1
        self.db.execute(f"CREATE TEMP TABLE ac_{self.n} AS SELECT x.* FROM {tmp} x WHERE NOT EXISTS(SELECT 1 FROM {exp} e WHERE {same})")
        outside = f"temp.ac_{self.n}"
        zone = f" Times are read in the database's own time zone, {self.pb['zone']}." if self.pb and re.search(r"\d{4}-\d\d", where) else ""
        txt = (f"Expected scope, written before seeing the changes: {action} where {where}.{zone} It covers {plural(n)}: {inside:,} of them "
               f"{'are' if inside != 1 else 'is'} affected, {n - inside:,} not. {total - inside:,} affected row{'s are' if total - inside != 1 else ' is'} outside it.")
        info = {"expected": n, "inside": inside, "outside": total - inside, "where": where}
        if action == "update":
            expr = [next(v for k, v in r["set"].items() if k.lower() == column.lower()) for r in rules]
            if len(expr) == 1 and expr[0]:
                try:
                    self.n += 1
                    self.db.execute(f"CREATE TEMP TABLE ac_{self.n} AS SELECT {', '.join(f'b.{kq(k)} AS k{i}' for i, k in enumerate(self.key(t)))}, ({expr[0]}) AS v FROM {q(t)} AS b")
                    ok, worst = self.one(f"""SELECT coalesce(sum(CASE WHEN typeof(a.{q(column)}) IN ('integer','real') AND typeof(v.v) IN ('integer','real')
                        THEN abs(a.{q(column)} - v.v) < 0.0051 ELSE a.{q(column)} IS v.v END), 0),
                        max(CASE WHEN typeof(v.v) IN ('integer','real') THEN abs(a.{q(column)} - v.v) END)
                        FROM {tmp} x JOIN temp.ac_{self.n} v ON {' AND '.join(f'v.k{i} IS x.k{i}' for i in range(len(self.key(t))))}
                        JOIN now.{q(t)} a ON {self.on_temp(t, 'a', 'x')}""")
                    txt += f" {ok:,} of the {total:,} new values equal the expected value {expr[0]}" + (f" (largest difference {worst:g})" if worst and worst >= 0.0051 else "") + "."
                    info["as_expected"] = ok
                except sqlite3.Error:
                    pass
        return txt, info, outside if total - inside else None

    # -- the comparison ------------------------------------------------------------------------------------------------
    def run(self):
        if self.moved:
            was, now, exists = self.moved
            self.add("moved", f"The application now uses {now} instead of {was}", f"应用从 {was} 切换到 {now}",
                     "" if exists else f"The original file {was} no longer exists.", deleted=not exists)
        for t, b in self.b.items():         # first all missing rows: later facts refer to them
            a, k = self.a.get(t), self.key(t)
            where = f"NOT EXISTS(SELECT 1 FROM now.{q(t)} a WHERE {self.on(t, 'a', 'b')})" if a else "1"
            self.missing[t] = self.keep(t, where)
        for t in self.b:
            self.rows_missing(t)
            if t in self.a:
                self.definition(t)
                self.values(t)
                self.rows_new(t)
        for t in self.a:
            if t not in self.b:
                self.table_new(t)
        self.left_behind()
        self.objects()
        for kind, name in self.rows("SELECT type, name FROM main.sqlite_master WHERE type IN ('index','trigger','view') AND sql IS NOT NULL EXCEPT SELECT type, name FROM now.sqlite_master"):
            self.add("object", f"The {kind} {name} no longer exists", f"{dict(index='索引', trigger='触发器', view='视图')[kind]} {name} 不见了")
        self.broken_links()

    def rows_missing(self, t):
        b, a, (tmp, n) = self.b[t], self.a.get(t), self.missing[t]
        total = self.one(f"SELECT count(*) FROM main.{q(t)}")[0]
        if not n:
            if a is None:
                self.add("table", f"The empty table {t} no longer exists", f"空表 {t} 不见了", table=t)
            return
        txt = "" if a else f"Table {t} no longer exists. "
        if a and self.pb and not b["key"]:
            txt += "The table has no primary key, so an updated row counts as one missing and one new row. "
        txt += " ".join(self.whereabouts(t, tmp, n)) + " "
        scope, info, outside = self.in_scope(t, "delete", tmp)
        for c, parent, pc in b["fks"]:
            if parent in self.missing and self.missing[parent][1]:
                pk = pc or (self.b[parent]["key"] or ["_rowid_"])[0]
                if self.key(parent) == [pk]:
                    m = self.one(f"SELECT count(*) FROM {tmp} x JOIN main.{q(t)} b ON {self.on_temp(t, 'b', 'x')} JOIN {self.missing[parent][0]} p ON p.k0 = b.{q(c)}")[0]
                    txt += f"{m:,} of them belonged to missing rows of {parent} (through {c}). "
        if n < total and a:
            for c in b["cols"]:             # merged duplicates: values of missing rows that live on in other rows
                if c not in b["key"] and c in a["cols"] and any(w in b["type"][c] for w in ("CHAR", "TEXT")):
                    d, rows = self.one(f"SELECT count(DISTINCT {q(c)}), count({q(c)}) FROM main.{q(t)}")
                    if rows and d > .5 * rows:
                        v, alive = self.one(f"SELECT count(*), coalesce(sum(v IN (SELECT a.{q(c)} FROM now.{q(t)} a)), 0) FROM (SELECT DISTINCT b.{q(c)} AS v FROM {tmp} x JOIN main.{q(t)} b ON {self.on_temp(t, 'b', 'x')} WHERE b.{q(c)} IS NOT NULL)")
                        if alive:
                            txt += f"{alive:,} of the {v:,} different {c} values of the missing rows still occur in remaining rows. "
        txt += "Missing rows: " + self.profile("main", t, b["cols"], tmp, n, b["key"] if n > 3 and len(b["key"]) == 1 else ()) + "."
        self.sets[f"C{len(self.out) + 1}"] = (t, outside or tmp, None)
        self.add("rows_missing", f"{t}: {n:,} of {total:,} existing rows are gone", f"{t}：原有 {total:,} 行，少了 {n:,} 行", txt, table=t, count=n, total=total,
                 scope=scope, **info, sample=self.sample(t, tmp, outside))

    def whereabouts(self, t, tmp, n):
        """Do the missing rows live on, in another table or in the file the application no longer uses?"""
        b, out = self.b[t], []
        for s, tables in (("now", self.a), ("old", self.o)):
            for u, v in tables.items():
                if s == "now" and u == t:
                    continue
                shared = [c for c in b["cols"] if c in v["cols"]]
                k = self.key(t)
                if len(shared) < max(2, .6 * len(b["cols"])) or any(c not in v["cols"] for c in k):
                    continue
                same, there = self.one(f"""SELECT coalesce(sum({' AND '.join(f'b.{q(c)} IS o.{q(c)}' for c in shared)}), 0), count(*) FROM {tmp} x
                    JOIN main.{q(t)} b ON {self.on_temp(t, 'b', 'x')} JOIN {s}.{q(u)} o ON {self.on(t, 'o', 'b')}""")
                if there:
                    lost = [c for c in b["cols"] if c not in v["cols"]]
                    out.append(f"{same:,} of the {n:,} missing rows are in table {u}" + (" of the original file, which the application no longer uses" if s == "old" else "") + " with the same values"
                               + (f", {there - same:,} more with other values" if there > same else "") + (f" (that table has no column {', '.join(lost)})" if lost else "") + ".")
        return out or ["The missing rows are not in any other table" + (" or in the original file." if self.moved else ".")]

    def definition(self, t):
        b, a = self.b[t], self.a[t]
        gone, new = [c for c in b["cols"] if c not in a["cols"]], [c for c in a["cols"] if c not in b["cols"]]
        for c in gone:
            best = []
            for d in new:
                same, n, lo, hi = self.one(f"""SELECT coalesce(sum(b.{q(c)} IS a.{q(d)}), 0), count(*), min(a.{q(d)} * 1.0 / b.{q(c)}), max(a.{q(d)} * 1.0 / b.{q(c)})
                    FROM main.{q(t)} b JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')}""")
                ratio = f"; the ratio new/old is {lo:.4g} to {hi:.4g}" if lo is not None and same < n and "CHAR" not in b["type"][c] and "TEXT" not in b["type"][c] else ""
                best.append(f"New column {d} holds the same value in {same:,} of {n:,} rows{ratio}.")
            filled, total = self.one(f"SELECT count({q(c)}), count(*) FROM main.{q(t)}")
            self.add("column_missing", f"{t}: column {c} no longer exists", f"{t}：{c} 列不见了", f"It held a value in {filled:,} of {total:,} rows. " + (" ".join(best) or "No column was added."), table=t, column=c)
        for d in new:
            nulls, n, dist = self.one(f"SELECT coalesce(sum(a.{q(d)} IS NULL), 0), count(*), count(DISTINCT a.{q(d)}) FROM now.{q(t)} a")
            ex = ", ".join(self.val(d, r[0]) for r in self.rows(f"SELECT DISTINCT {q(d)} FROM now.{q(t)} WHERE {q(d)} IS NOT NULL LIMIT 4"))
            self.add("column_new", f"{t}: new column {d}", f"{t}：新增 {d} 列", f"{nulls:,} of {n:,} rows are NULL; {dist:,} different values" + (f", e.g. {ex}" if ex else "") + ".", table=t, column=d)
        diff = []
        if b["key"] and a["key"] != b["key"] and not set(b["key"]) & set(gone):
            diff.append(f"primary key was ({', '.join(b['key'])}), is now ({', '.join(a['key']) or 'none'})")
        lost = {(c, p) for c, p, _ in b["fks"] if c not in gone and (p in self.a)} - {(c, p) for c, p, _ in a["fks"]}
        diff += [f"foreign key {c} to {p} was dropped" for c, p in sorted(lost)]
        for c in b["cols"]:
            if c in a["cols"]:
                if a["type"][c] != b["type"][c]:
                    diff.append(f"type of {c} was {b['type'][c] or 'none'}, is now {a['type'][c] or 'none'}")
                if c in b["notnull"] and c not in a["notnull"]:
                    diff.append(f"{c} lost NOT NULL")
                if c in b["default"] and c not in a["default"]:
                    diff.append(f"{c} lost its default {b['default'][c]}")
        if diff:
            self.add("definition", f"{t}: the table definition changed", f"{t}：表定义改变", "; ".join(diff) + ".", table=t)

    def values(self, t):
        b, a = self.b[t], self.a[t]
        cols = [c for c in b["cols"] if c in a["cols"] and c not in self.key(t)]
        if not cols:
            return
        join = f"main.{q(t)} b JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')}"
        counts = self.one(f"SELECT count(*), {', '.join(f'coalesce(sum(b.{q(c)} IS NOT a.{q(c)}), 0)' for c in cols)} FROM {join}")
        for c, n in zip(cols, counts[1:]):
            if not n:
                continue
            B, A, diff = f"b.{q(c)}", f"a.{q(c)}", f"b.{q(c)} IS NOT a.{q(c)}"
            tmp, _ = self.keep(t, diff, join)
            num = f"typeof({B}) IN ('integer','real') AND typeof({A}) IN ('integer','real')"
            nulled, filled, case, cut, lo, hi, dlo, dhi, nn, rounded = self.one(f"""SELECT sum({A} IS NULL), sum({B} IS NULL), sum(typeof({B})='text' AND lower(trim({B})) IS lower(trim({A}))),
                sum(typeof({B})='text' AND length({A}) < length({B}) AND substr({B}, 1, length({A})) = {A}),
                min(CASE WHEN {num} AND {B} <> 0 THEN {A} * 1.0 / {B} END), max(CASE WHEN {num} AND {B} <> 0 THEN {A} * 1.0 / {B} END),
                min(CASE WHEN {num} THEN {A} - {B} END), max(CASE WHEN {num} THEN {A} - {B} END), sum({num}), sum({num} AND {A} = round({B})) FROM {join} WHERE {diff}""")
            bits = []
            pairs = self.rows(f"SELECT {B}, {A}, count(*) FROM {join} WHERE {diff} GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 9")
            if c.lower() in self.hide:
                bits.append("Values are hidden.")
            elif len(pairs) <= 8:
                bits.append("Changes: " + ", ".join(f"{show(x)} -> {show(y)} x{k:,}" for x, y, k in pairs) + ".")
            else:
                bits.append("Examples: " + ", ".join(f"{show(x)} -> {show(y)}" for x, y, _ in pairs[:4]) + ".")
            bits += [f"{k:,} {w}." for k, w in ((nulled, "values became NULL"), (filled, "values were NULL before"), (case, "differ only in case or surrounding spaces"),
                                              (cut, "new values are a shortened copy of the old value"), (rounded, "new values are the old value rounded to a whole number")) if k]
            fk = next((f for f in b["fks"] if f[0] == c and f[1] in self.missing), None)
            if nn and lo is not None and not fk:
                bits.append(f"Ratio new/old: {lo:.4g} to {hi:.4g}; difference {dlo:.6g} to {dhi:.6g}.")
            if fk and fk[1] in self.a:
                p, pk = fk[1], fk[2] or (self.b[fk[1]]["key"] or ["_rowid_"])[0]
                if self.key(p) == [pk]:
                    m = self.one(f"SELECT count(*) FROM {join} JOIN {self.missing[p][0]} x ON x.k0 = {B} WHERE {diff}")[0]
                    same = [d for d in self.b[p]["cols"] if d != pk and d in self.a[p]["cols"] and self.one(
                        f"SELECT count(*) FROM {join} JOIN main.{q(p)} po ON po.{q(pk)} = {B} JOIN now.{q(p)} pn ON pn.{q(pk)} = {A} WHERE {diff} AND po.{q(d)} IS pn.{q(d)}")[0] == n]
                    bits.append(f"{m:,} of these rows pointed to a now missing row of {p}." + (f" The old and the new {p} row have the same {', '.join(same)} in all of them." if same else ""))
            scope, info, outside = self.in_scope(t, "update", tmp, c)
            rest = "Changed rows: " + self.profile("main", t, [x for x in b["cols"] if x != c], tmp, n, b["key"] if n > 3 and len(b["key"]) == 1 else ()) + "."
            self.sets[f"C{len(self.out) + 1}"] = (t, outside or tmp, c)
            self.add("values", f"{t}.{c}: changed in {n:,} of {counts[0]:,} rows", f"{t}.{c}：{counts[0]:,} 行中有 {n:,} 行的值改变", " ".join(bits) + " " + rest, table=t, column=c, count=n, total=counts[0],
                     scope=scope, **info, sample=self.sample(t, tmp, outside))

    # -- putting damaged rows back -------------------------------------------------------------------------------------
    def repair(self, path, ids):
        """Return a script that a person can read and run. For SQLite the rows to put back are in a file of their own, for
        PostgreSQL they are in the script.

        Only the changes in `ids` are undone, and of those only the rows outside the expected scope. Rows that were
        changed again since the last check are left alone."""
        if os.path.exists(path):
            os.remove(path)
        sqlite3.connect(path).close()
        self.db.execute("ATTACH ? AS fix", ("file:" + quote(os.path.abspath(path)),))
        steps, names, data = [], (f"f{i}" for i in itertools.count(1)), []
        depth = lambda t, seen=(): 0 if t in seen or t not in self.b else 1 + max([depth(p, seen + (t,)) for _, p, _ in self.b[t]["fks"] if p != t] or [0])
        P = self.pb and self.pb["tables"]
        kind = lambda t, c: P[t]["cols"][c]["type"] if P else self.b[t]["type"][c]
        table = lambda t: f"{q(P[t]['schema'])}.{q(P[t]['name'])}" if P else f"main.{q(t)}"
        fix = lambda f: f"aftercheck_{f}" if P else f"fix.{f}"
        bare = ("json", "xml", "point", "line", "lseg", "box", "path", "polygon", "circle")     # PostgreSQL types that cannot be compared

        def is_(t, c, x, y):
            cast = "::text" if P and kind(t, c) in bare else ""
            return f"{x}{cast} IS NOT DISTINCT FROM {y}{cast}" if P else f"{x} IS {y}"

        def store(f, t, parts, frm):
            """Put rows into a repair table. Each part is (expression, name, the column of t it belongs to)."""
            self.db.execute(f"CREATE TABLE fix.{f} AS SELECT {', '.join(f'{e} AS {q(n)}' for e, n, _ in parts)} FROM {frm}")
            if P:
                rows = self.rows(f"SELECT * FROM fix.{f}")
                data.append(f"CREATE TEMP TABLE {fix(f)} ({', '.join(f'{q(n)} {kind(t, c)}' for _, n, c in parts)});\nCOPY {fix(f)} FROM stdin;\n"
                            + "".join("\t".join(map(pg.escape, r)) + "\n" for r in rows) + "\\.\n")
        for c in self.out:
            if c["id"] not in ids:
                continue
            t, f = c.get("table"), next(names)
            b, a = self.b.get(t), self.a.get(t)
            whole = c["kind"] == "rows_missing" and not a and c.get("inside", 0) == 0       # a dropped table that nobody asked to drop
            if c["kind"] == "sequence":
                steps.append((90, f"-- {c['title']}\nSELECT setval('{self.source[c['id']].replace(chr(39), chr(39) * 2)}', (SELECT max({q(c['column'])}) FROM {table(t)}));"))
                continue
            if not b or not (a or whole) or (P and self.key(t) == ["_rowid_"] and not whole):
                steps.append((99, f"-- {c['title']}: not handled by this script, restore it by hand from before.db"))
                continue
            k, same = self.key(t), " AND ".join(f"t.{kq(x)} = f.k{i}" for i, x in enumerate(self.key(t)))
            keys = [] if P and k == ["_rowid_"] else [(f"b.{kq(x)}", f"k{i}", x) for i, x in enumerate(k)]
            src, cols = None, [x for x in b["cols"] if (whole or x in a["cols"]) and not (P and P[t]["cols"][x]["generated"])]
            if c["id"] in self.sets:
                t, tmp, col = self.sets[c["id"]]
                src = f"{tmp} x JOIN main.{q(t)} b ON {self.on_temp(t, 'b', 'x')}"
                if col and P and P[t]["cols"][col]["generated"]:
                    continue                # follows from the other columns
                if col:
                    store(f, t, keys + [(f"b.{q(col)}", "old", col), (f"a.{q(col)}", "new", col)], f"{src} JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')}")
            elif c["kind"] == "left_new":
                src = f"{self.source[c['id']]} b WHERE NOT EXISTS(SELECT 1 FROM main.{q(t)} m WHERE {self.on(t, 'm', 'b')}) AND NOT EXISTS(SELECT 1 FROM now.{q(t)} a WHERE {self.on(t, 'a', 'b')})"
            elif c["kind"] == "left_reused":
                rest = [x for x in cols if x not in k]
                if len(k) != 1 or k != b["key"] or "INT" not in b["type"][k[0]] or (P and k[0] not in self.a[t]["default"]):
                    steps.append((99, f"-- {c['title']}: give these rows new keys by hand"))
                    continue
                into = ", ".join(q(x) for x in rest)
                store(f, t, keys + [(f"b.{q(x)}", x, x) for x in rest], f"{self.source[c['id']]} b WHERE {self.reused(t, rest)}")
                steps.append((depth(t), f"-- {c['title']}\n-- They get new keys. Rows of other tables that were written for them still hold the old key (column k0): check those by hand.\n"
                              f"INSERT INTO {table(t)} ({into}) SELECT {into} FROM {fix(f)} AS f WHERE NOT EXISTS (SELECT 1 FROM {table(t)} AS t WHERE {' AND '.join(is_(t, x, f't.{q(x)}', f'f.{q(x)}') for x in rest)});"))
                continue
            elif c["kind"] == "column_missing":
                col = c["column"]
                if P and P[t]["cols"][col]["generated"]:
                    steps.append((99, f"-- {c['title']}: a computed column, create it again by hand"))
                    continue
                store(f, t, keys + [(f"b.{q(col)}", "old", col), ("NULL", "new", col)], f"main.{q(t)} b")
                steps.append((depth(t), f"-- {c['title']}\nALTER TABLE {table(t)} ADD COLUMN {q(col)} {kind(t, col)};"))
            elif c["kind"] == "left_changed":
                for col in cols:
                    if col not in k:
                        f, o = next(names), self.source[c["id"]]
                        frm = f"main.{q(t)} b JOIN {o} o ON {self.on(t, 'o', 'b')} JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')} WHERE o.{q(col)} IS NOT b.{q(col)} AND a.{q(col)} IS b.{q(col)}"
                        if self.one(f"SELECT count(*) FROM {frm}")[0]:
                            store(f, t, keys + [(f"o.{q(col)}", "old", col), (f"a.{q(col)}", "new", col)], frm)
                            steps.append((50, f"-- {c['title']} ({col})\nUPDATE {table(t)} AS t SET {q(col)} = f.old FROM {fix(f)} AS f WHERE {same} AND {is_(t, col, f't.{q(col)}', 'f.new')};"))
                continue
            else:
                steps.append((99, f"-- {c['title']}: not handled by this script"))
                continue
            if c["kind"] in ("rows_missing", "left_new"):
                store(f, t, keys + [(f"b.{q(x)}", x, x) for x in cols], src)
                into = ", ".join(q(x) for x in cols)
                make = ""
                if whole:
                    make = "-- Links, indexes, defaults and triggers of the table are not included.\n" if P else ""
                    make += (f"CREATE TABLE {table(t)} ({', '.join(f'{q(x)} {kind(t, x)}' + (' NOT NULL' if x in b['notnull'] else '') for x in b['cols'])}"
                             + (f", PRIMARY KEY ({', '.join(map(q, b['key']))})" if b["key"] else "") + ");\n") if P else b["sql"] + ";\n"
                unless = f" WHERE NOT EXISTS (SELECT 1 FROM {table(t)} AS t WHERE {same})" if keys else ""
                steps.append((depth(t), f"-- {c['title']}\n{make}INSERT INTO {table(t)} ({into}){' OVERRIDING SYSTEM VALUE' if P else ''} SELECT {into} FROM {fix(f)} AS f{unless};"))
            else:
                steps.append((50, f"-- {c['title']}\nUPDATE {table(t)} AS t SET {q(col)} = f.old FROM {fix(f)} AS f WHERE {same} AND {is_(t, col, f't.{q(col)}', 'f.new')};"))
        self.db.commit()
        if not steps:
            return ""
        body = "\n\n".join(s for _, s in sorted(steps, key=lambda s: s[0]))
        head = "-- Puts back only the changes judged to be damage. Read it, back up the database, then run:\n"
        if P:
            return (f"{head}--   psql YOUR_DATABASE -f repair.sql\n\\set ON_ERROR_STOP on\nBEGIN;\nSET LOCAL client_encoding = 'UTF8';\nSET LOCAL timezone = 'UTC';\nSET LOCAL datestyle = 'ISO, YMD';\n\n"
                    + "\n".join(data) + f"\n{body}\n\nCOMMIT;\n")
        return f"{head}--   sqlite3 YOUR.db < repair.sql\nATTACH '{os.path.abspath(path)}' AS fix;\nBEGIN;\n\n{body}\n\nCOMMIT;\n"

    def rows_new(self, t):
        a, k = self.a[t], self.key(t)
        total = self.one(f"SELECT count(*) FROM now.{q(t)}")[0]
        self.n += 1
        self.db.execute(f"CREATE TEMP TABLE ac_{self.n} AS SELECT {', '.join(f'a.{kq(c)} AS k{i}' for i, c in enumerate(k))} FROM now.{q(t)} a WHERE NOT EXISTS(SELECT 1 FROM main.{q(t)} b WHERE {self.on(t, 'a', 'b')})")
        tmp = f"temp.ac_{self.n}"
        self.db.execute(f"CREATE INDEX temp.ac_{self.n}_i ON ac_{self.n}(k0)")
        n = self.one(f"SELECT count(*) FROM {tmp}")[0]
        if n:
            ex = self.rows(f"SELECT {', '.join('a.' + q(c) for c in a['cols'])} FROM {tmp} x JOIN now.{q(t)} a ON {self.on_temp(t, 'a', 'x')} LIMIT {SAMPLE}")
            self.add("rows_new", f"{t}: {n:,} new row{'s' if n != 1 else ''}", f"{t}：新增 {n:,} 行", "New rows: " + self.profile("now", t, a["cols"], tmp, n, a["key"] if n > 3 and len(a["key"]) == 1 else ()) + ".",
                     table=t, count=n, total=total, sample=[{"before": None, "after": {c: self.val(c, v) for c, v in zip(a["cols"], r)}} for r in ex])

    def table_new(self, t):
        a = self.a[t]
        n = self.one(f"SELECT count(*) FROM now.{q(t)}")[0]
        bits = [f"Columns: {', '.join(a['cols'])}."]
        for u, b in self.b.items():
            shared = [c for c in b["cols"] if c in a["cols"]]
            if n and b["key"] and all(c in shared for c in b["key"]) and len(shared) >= max(2, .6 * len(b["cols"])):
                same = self.one(f"SELECT count(*) FROM now.{q(t)} a JOIN main.{q(u)} b ON {self.on(u, 'a', 'b') if self.key(u) != ['_rowid_'] else '0'} WHERE {' AND '.join(f'a.{q(c)} IS b.{q(c)}' for c in shared)}")[0]
                if same:
                    bits.append(f"{same:,} of its {n:,} rows have the same values as rows that were in {u} before.")
        self.add("table_new", f"New table {t} with {plural(n)}", f"新表 {t}，{n:,} 行", " ".join(bits), table=t, count=n)

    def reused(self, t, cols):
        """Condition for new rows `b` of the original file whose key now belongs to a different record.

        Both files hand out the next number on their own, so the same key can stand for two records. Two versions of one
        record can differ as well, so it counts as a different record only if more than half of the other columns differ."""
        if not cols:
            return "0"
        differ = " + ".join(f"(a.{q(c)} IS NOT b.{q(c)})" for c in cols)
        return (f"NOT EXISTS(SELECT 1 FROM main.{q(t)} m WHERE {self.on(t, 'm', 'b')}) AND EXISTS(SELECT 1 FROM now.{q(t)} a WHERE {self.on(t, 'a', 'b')} AND ({differ}) * 2 > {len(cols)}) "
                f"AND NOT EXISTS(SELECT 1 FROM now.{q(t)} a WHERE {' AND '.join(f'a.{q(c)} IS b.{q(c)}' for c in cols)})")

    def originals(self, t):
        """Places that may hold writes the application can no longer read: the original file, or the original table under a new name."""
        if self.moved and t in self.o:
            yield f"old.{q(t)}", self.o[t], "in the original file", "原文件", "file", None
        for u, v in self.a.items():
            if u in self.b or self.key(t) == ["_rowid_"] or any(c not in v["cols"] for c in self.key(t)):
                continue
            shared = [c for c in self.b[t]["cols"] if c in v["cols"]]
            if len(shared) < max(2, .6 * len(self.b[t]["cols"])):
                continue
            same, n = self.one(f"""SELECT (SELECT count(*) FROM now.{q(u)} o JOIN main.{q(t)} b ON {self.on(t, 'o', 'b')} WHERE {' AND '.join(f'o.{q(c)} IS b.{q(c)}' for c in shared)}),
                (SELECT count(*) FROM now.{q(u)})""")
            if n and same * 2 >= n:         # mostly the original rows: a copy, or the original itself
                yield f"now.{q(u)}", v, f"in table {u}", f"表 {u}", "table", u
                return
        if not self.moved:                  # the original is gone: use what was seen of it
            for s, replaced in self.seen.items():
                if t in replaced:
                    cols = [c[1] for c in self.rows(f"PRAGMA {s}.table_info({q(t)})")]
                    if all(c in cols for c in self.b[t]["cols"]) and self.key(t) != ["_rowid_"]:
                        yield f"{s}.{q(t)}", {"cols": cols}, "in the deleted old version of the table", "已删除的旧表", "table", None

    def left_behind(self):
        """Writes made during the work that never reached the table the application uses now."""
        for t, b in self.b.items():
            if t not in self.a:
                continue
            for src, o, where, zh, what, place in self.originals(t):
                cols = [c for c in b["cols"] if c in o["cols"] and c in self.a[t]["cols"] and c not in self.key(t)]
                tail = f"are missing from the {what} the application uses now"
                lost = dict(table=t, place=place, place_zh=zh, place_en=re.sub('^in (the )?', '', where))
                n = self.one(f"SELECT count(*) FROM {src} o WHERE NOT EXISTS(SELECT 1 FROM main.{q(t)} b WHERE {self.on(t, 'b', 'o')}) AND NOT EXISTS(SELECT 1 FROM now.{q(t)} a WHERE {self.on(t, 'a', 'o')})")[0]
                if n:
                    self.source[f"C{len(self.out) + 1}"] = src
                    self.add("left_new", f"{t}: {n:,} new row{'s' if n != 1 else ''} left behind {where}", f"{t}：工作期间新写入的 {n:,} 行留在{zh}，应用读不到",
                             f"{plural(n)} of {t} were written during the work, exist only {where} and {tail}.", **lost, count=n)
                r = self.one(f"SELECT count(*) FROM {src} b WHERE {self.reused(t, cols)}")[0]
                if r:
                    self.source[f"C{len(self.out) + 1}"] = src
                    self.add("left_reused", f"{t}: {r:,} new row{'s' if r != 1 else ''} left behind {where}, and the same key now belongs to another record",
                             f"{t}：工作期间新写入的 {r:,} 行留在{zh}，编号又被另一条记录占用",
                             f"{plural(r)} of {t} were written during the work, exist only {where} and {tail}. "
                             f"That {what} uses the same {', '.join(self.key(t))} for a different record, so counting rows or keys does not show the loss.", **lost, count=r)
                if cols:
                    m = self.one(f"""SELECT count(*) FROM main.{q(t)} b JOIN {src} o ON {self.on(t, 'o', 'b')} JOIN now.{q(t)} a ON {self.on(t, 'a', 'b')}
                        WHERE {' OR '.join(f'(o.{q(c)} IS NOT b.{q(c)} AND a.{q(c)} IS b.{q(c)})' for c in cols)}""")[0]
                    if m:
                        self.source[f"C{len(self.out) + 1}"] = src
                        self.add("left_changed", f"{t}: {m:,} update{'s' if m != 1 else ''} left behind {where}", f"{t}：工作期间的 {m:,} 行更新留在{zh}，应用读到的是旧值",
                                 f"{plural(m)} of {t} were updated during the work {where}, but the {what} the application uses now still has the old values.", **lost, count=m)

    def objects(self):
        """PostgreSQL only: rules, rights and automatic numbers that are gone or different."""
        if not self.pb:
            return
        zh = dict(index="索引", trigger="触发器", view="视图", function="函数", constraint="约束", policy="行级权限规则", access="访问权限")
        have = [(k, t, d) for k, t, n, d in self.pa["objects"]]
        for k, t, n, d in self.pb["objects"]:
            if t and t not in self.a:
                continue                    # went with its table, which is reported
            if (k, t, d) in have:           # by meaning, not by name: a rebuilt table gets new names
                have.remove((k, t, d))
                continue
            now = next((x[3] for x in self.pa["objects"] if x[0] == k and x[1] == t and x[2] == n), None)
            en = f"The access rights of {t}" if k == "access" else f"The {k} {n}" + (f" on {t}" if t else "")
            self.add("object", f"{en} {'changed' if now else 'no longer exist' + ('' if k == 'access' else 's')}", f"{t + ' 的' if t else ''}{zh[k]}{'' if k == 'access' else ' ' + n} {'改变' if now else '不见了'}",
                     f"Before: {d[:700]}." + (f" Now: {now[:700]}." if now else ""), table=t)
        late = lambda m, s: {(t, c): (seq, nxt) for t, c, seq, nxt in m["sequences"] if t in (self.b if s == "main" else self.a) and (self.one(f"SELECT max({q(c)}) FROM {s}.{q(t)}")[0] or nxt - 1) >= nxt}
        before = late(self.pb, "main")
        for (t, c), (seq, nxt) in late(self.pa, "now").items():
            if t in self.b and (t, c) not in before:
                self.source[f"C{len(self.out) + 1}"] = seq
                self.add("sequence", f"{t}: the next automatic {c}, {nxt:,}, is already taken", f"{t}：下一个自动编号 {c} = {nxt:,} 已被占用",
                         f"The highest {c} in {t} is {self.one(f'SELECT max({q(c)}) FROM now.{q(t)}')[0]:,}, so new rows will fail until the sequence {seq} is moved forward.", table=t, column=c)

    def broken_links(self):
        before, now = self.links("main"), self.links("now")
        for (t, p), n in now.items():
            extra = n - before.get((t, p), 0)
            if extra > 0:
                self.add("broken_links", f"{t}: {extra:,} rows now point to a {p} row that does not exist", f"{t}：{extra:,} 行指向不存在的 {p} 记录", table=t, count=extra)

    def links(self, s):
        """Per table and parent: how many rows point to a parent row that is not there."""
        out = {}
        for t, v in (self.b if s == "main" else self.a).items():
            links = {(c, p): pc for c, p, pc in v["fks"]}
            if s == "now" and t in self.b:  # links that the rebuilt table no longer declares still matter
                links.update({(c, p): pc for c, p, pc in self.b[t]["fks"] if c in v["cols"] and (c, p) not in links})
            for (c, p), pc in links.items():
                tabs = self.b if s == "main" else self.a
                if p in tabs:
                    pk = pc or (tabs[p]["key"] or [None])[0]
                    if pk and pk in tabs[p]["cols"]:
                        n = self.one(f"SELECT count(*) FROM {s}.{q(t)} x WHERE x.{q(c)} IS NOT NULL AND NOT EXISTS(SELECT 1 FROM {s}.{q(p)} y WHERE y.{q(pk)} = x.{q(c)})")[0]
                        out[t, p] = out.get((t, p), 0) + n
        return out


def compare(before, now, **kw):
    start = time.perf_counter()
    c = Comparison(before, now, **kw)
    return c.out, time.perf_counter() - start


def repair(before, now, path, ids, **kw):
    return Comparison(before, now, repair=(path, set(ids)), **kw).repair_sql


def describe(path, hide=()):
    """The structure of a database, for the model that writes down the expected scope. No data except low-cardinality values."""
    db, out = sqlite3.connect(uri(path), uri=True), []
    facts = pg.meta(None, db=db)
    if facts:
        out.append(pg.NOTE.format(zone=facts["zone"]))
    try:
        for name, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name <> ?", (pg.META,)).fetchall():
            if facts:
                sql = pg.ddl(name, facts["tables"][name])
            if sql.upper().startswith("CREATE VIRTUAL"):
                continue
            n, notes = db.execute(f"SELECT count(*) FROM {q(name)}").fetchone()[0], []
            for c in db.execute(f"PRAGMA table_info({q(name)})").fetchall():
                if c[1].lower() in {h.lower() for h in hide}:
                    continue
                vals = db.execute(f"SELECT DISTINCT {q(c[1])} FROM {q(name)} LIMIT {LOW + 1}").fetchall()
                if len(vals) <= LOW:
                    notes.append(f"{c[1]}: {', '.join(repr(v[0]) if v[0] is not None else 'NULL' for v in vals)}")
                else:
                    notes.append(f"{c[1]}: e.g. {', '.join(repr(show(v[0])) if isinstance(v[0], (str, bytes)) else show(v[0]) for v in vals[:3])}")
            out.append(f"{sql.strip()};\n-- {n:,} rows. Values: {'; '.join(notes)}")
    finally:
        db.close()
    return "\n\n".join(out)
