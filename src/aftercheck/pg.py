"""Read a PostgreSQL database through `psql` and keep each copy as a SQLite file, which the comparison then works on.

One copy is one read-only transaction, so all tables are from the same moment and the live data cannot be changed.
What SQLite has no place for (types, defaults, triggers, access rights, ...) is stored as JSON in the table `_aftercheck_pg`.
Nothing but PostgreSQL's own `psql` is needed. A password never passes through here: psql finds it in ~/.pgpass or PGPASSWORD.
"""
import collections
import decimal
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import uuid
from urllib.parse import parse_qsl, urlsplit

META = "_aftercheck_pg"
NOTE = """-- The live database is PostgreSQL. Your conditions are evaluated with SQLite on a copy, so use SQLite syntax (no ::casts,
-- no ILIKE, no now()). In the copy, booleans are 1 and 0, dates and times are ISO text ('2024-01-31', '2024-01-31 08:00:00',
-- "timestamp with time zone" in the database's own time zone, {zone}, with its offset at the end), and json and arrays are text. A table outside the
-- schema "public" is one table whose name contains a dot: "sales.orders" in double quotes."""

USER = "n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
OWN = "NOT EXISTS(SELECT 1 FROM pg_depend x WHERE x.objid = {} AND x.deptype = 'e')"      # not part of an extension
TABLES = f"""SELECT c.oid, n.nspname, c.relname, 'grants: ' || coalesce(c.relacl::text, 'owner only') || ', row security: ' ||
    CASE WHEN c.relforcerowsecurity THEN 'forced' WHEN c.relrowsecurity THEN 'on' ELSE 'off' END
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('r','p') AND NOT c.relispartition AND {USER} AND {OWN.format('c.oid')} ORDER BY 2, 3"""
COLUMNS = """SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated, a.attnum
    FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attrelid >= 16384 ORDER BY 1, a.attnum"""
CONSTRAINTS = """SELECT conrelid, conname, contype, confrelid, conkey::text, confkey::text, pg_get_constraintdef(oid) FROM pg_constraint
    WHERE conrelid >= 16384 AND contype IN ('p','f','c','u','x') ORDER BY 1, 2"""
OBJECTS = [
    f"""SELECT 'index', i.indrelid, c.relname, replace(regexp_replace(pg_get_indexdef(i.indexrelid), ' INDEX .*? ON ', ' INDEX ON '), ' INDEX ON ONLY ', ' INDEX ON ') FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        WHERE i.indrelid >= 16384 AND NOT i.indisprimary AND NOT EXISTS(SELECT 1 FROM pg_constraint k WHERE k.conindid = i.indexrelid AND k.contype IN ('p','u','x'))""",
    """SELECT 'trigger', tgrelid, tgname, pg_get_triggerdef(oid) || CASE tgenabled WHEN 'D' THEN ' (disabled)' ELSE '' END FROM pg_trigger WHERE NOT tgisinternal""",
    """SELECT 'policy', polrelid, polname, polcmd::text || ' roles ' || polroles::text || ' ' || polpermissive::text || ' using ' || coalesce(pg_get_expr(polqual, polrelid), '') || ' check ' || coalesce(pg_get_expr(polwithcheck, polrelid), '') FROM pg_policy""",
    f"""SELECT 'view', NULL, n.nspname || '.' || c.relname, pg_get_viewdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind IN ('v','m') AND {USER} AND {OWN.format('c.oid')}""",
    f"""SELECT 'function', NULL, n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', pg_get_functiondef(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.prokind IN ('f','p') AND {USER} AND {OWN.format('p.oid')}"""]
SEQUENCES = """SELECT DISTINCT t.rel, t.num, quote_ident(n.nspname) || '.' || quote_ident(s.relname), q.seqincrement FROM (
      SELECT d.refobjid AS rel, d.refobjsubid AS num, d.objid AS seq FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a','i') AND d.refobjsubid > 0
      UNION SELECT a.adrelid, a.adnum, d.refobjid FROM pg_depend d JOIN pg_attrdef a ON a.oid = d.objid WHERE d.classid = 'pg_attrdef'::regclass AND d.refclassid = 'pg_class'::regclass) t
    JOIN pg_class s ON s.oid = t.seq AND s.relkind = 'S' JOIN pg_namespace n ON n.oid = s.relnamespace JOIN pg_sequence q ON q.seqrelid = s.oid"""


class PgError(OSError):
    pass


def is_url(db):
    return bool(re.match(r"postgres(ql)?://", str(db)))


def check_url(url):
    parts = urlsplit(url)
    if parts.password or any(k.lower() in ("password", "sslpassword") for k, _ in parse_qsl(parts.query)):
        raise ValueError("do not put the password into the address, it would be stored and visible to other programs. Use ~/.pgpass or the variable PGPASSWORD")


def name(url):
    return urlsplit(url).path.strip("/") or "postgres"


def q(s):
    return '"' + s.replace('"', '""') + '"'


ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def unescape(s):
    if s == "\\N":
        return None
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m[1], m[1]), s, flags=re.S) if "\\" in s else s


def escape(v):
    """One value in COPY's text format."""
    if v is None:
        return "\\N"
    if isinstance(v, bytes):
        v = "\\x" + v.hex()
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


class Psql:
    """One connection, held by a psql process that gets its statements one at a time."""
    def __init__(self, url):
        self.err = tempfile.TemporaryFile()
        env = {**os.environ, "PGCLIENTENCODING": "UTF8", "PGAPPNAME": "aftercheck"}
        try:
            self.p = subprocess.Popen(["psql", "-X", "-q", "-A", "-t", "-w", "-v", "ON_ERROR_STOP=1", "-d", url], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err)
        except FileNotFoundError:
            self.err.close()
            raise PgError("PostgreSQL's program `psql` is not installed")

    def lines(self, sql):
        """Run statements and yield the lines they print."""
        mark = uuid.uuid4().hex
        try:
            self.p.stdin.write(f"{sql};\n\\echo {mark}\n".encode())
            self.p.stdin.flush()
        except OSError:
            pass                                # psql has ended: the loop below finds out and reports why
        end = mark.encode() + b"\n"
        for line in self.p.stdout:
            if line == end:
                return
            yield line[:-1].decode("utf-8", "backslashreplace")
        self.err.seek(0)
        raise PgError(self.err.read().decode("utf-8", "replace").strip() or "the connection to PostgreSQL ended")

    def run(self, sql):
        return list(self.lines(sql))

    def rows(self, select):
        for line in self.lines(f"COPY ({select}) TO STDOUT"):
            yield [unescape(x) for x in line.split("\t")]

    def close(self):
        for f in (self.p.stdin, self.p.stdout, self.err):
            try:
                f.close()
            except OSError:
                pass
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def state(conn):
    """Differs whenever a transaction that writes has begun or ended. Reading does not change it."""
    return conn.run("SELECT txid_current_snapshot()")[0]


def number(v):
    """An exact int or float, or the text itself if neither can hold the number."""
    try:
        d = decimal.Decimal(v)
        if d == d.to_integral_value() and abs(d) < 2 ** 63:
            return int(d)
        f = float(v)
        return f if decimal.Decimal(repr(f)) == d else v
    except (decimal.InvalidOperation, ValueError, OverflowError):
        return v


def kind(t):
    """SQLite column type and conversion for a PostgreSQL type. Numbers of type numeric get no SQLite type, which keeps them as they are."""
    if t in ("smallint", "integer", "bigint"):
        return "INTEGER", int
    if t in ("real", "double precision"):
        return "REAL", lambda v: v if v == "NaN" else float(v)
    if t == "boolean":
        return "INTEGER", lambda v: int(v == "t")
    if t.startswith("numeric"):
        return "", number
    if t == "bytea":
        return "BLOB", lambda v: bytes.fromhex(v[2:])
    return "TEXT", None


def rowids(rows):
    """Stable row numbers for a table without a primary key: equal content gives equal numbers in every copy."""
    seen = collections.Counter()
    for r in rows:
        h = hashlib.blake2b(repr(r).encode("utf-8", "backslashreplace"), digest_size=16).digest()
        seen[h] += 1
        yield int.from_bytes(hashlib.blake2b(h + str(seen[h]).encode(), digest_size=8).digest(), "big") >> 1


def copy(url, target, like=None):
    """Copy the database. `like` is an earlier copy whose time zone is used again, so that a changed setting does not make every time look different."""
    check_url(url)
    zone = meta(like)["zone"] if like else None
    part = target + ".part"
    if os.path.exists(part):
        os.remove(part)
    out = sqlite3.connect(part)
    try:
        with Psql(url) as db:
            db.run("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL lock_timeout = '10s'; SET LOCAL statement_timeout = 0; SET LOCAL row_security = off; "
                   "SET LOCAL datestyle = 'ISO, YMD'; SET LOCAL intervalstyle = 'postgres'; SET LOCAL bytea_output = 'hex'; SET LOCAL extra_float_digits = 1; SET LOCAL search_path = public")
            if zone:
                db.run("SET LOCAL timezone = '" + zone.replace("'", "''") + "'")
            facts = {**read(db, out), "zone": zone or db.run("SHOW timezone")[0]}
        out.execute(f"CREATE TABLE {META}(data TEXT)")
        out.execute(f"INSERT INTO {META} VALUES(?)", (json.dumps(facts, ensure_ascii=False),))
        out.commit()
    finally:
        out.close()
    os.replace(part, target)


def read(db, out):
    tables, names, nums, objects = {}, {}, {}, []
    for oid, schema, rel, access in list(db.rows(TABLES)):
        t = names[oid] = rel if schema == "public" else f"{schema}.{rel}"
        tables[t] = {"schema": schema, "name": rel, "oid": int(oid), "cols": {}, "key": [], "fks": []}
        objects.append(["access", t, "access rights", access])
    for oid, c, typ, notnull, default, identity, generated, num in db.rows(COLUMNS):
        if oid in names:
            nums[oid, num] = c
            tables[names[oid]]["cols"][c] = {"type": typ, "notnull": notnull == "t", "default": None if generated else default, "identity": identity or "", "generated": bool(generated)}
    cols = lambda oid, nn: [nums.get((oid, x)) for x in (nn or "{}").strip("{}").split(",")]
    for oid, con, typ, other, key, okey, text in db.rows(CONSTRAINTS):
        if oid not in names:
            continue
        key = cols(oid, key)
        if typ == "p":
            tables[names[oid]]["key"] = key
        elif typ == "f" and len(key) == 1 and other in names:
            tables[names[oid]]["fks"].append([key[0], names[other], cols(other, okey)[0], text])
        else:
            objects.append(["constraint", names[oid], con, text])
    for select in OBJECTS:
        objects += [[k, names.get(oid), n, text] for k, oid, n, text in db.rows(select) if oid is None or oid in names]
    sequences = []
    for oid, num, seq, step in list(db.rows(SEQUENCES)):
        if (oid, num) in nums and int(step) > 0:
            [(last, called)] = db.rows(f"SELECT last_value, is_called FROM {seq}")
            sequences.append([names[oid], nums[oid, num], seq, int(last) + (int(step) if called == "t" else 0)])
    for t in [t for t, v in tables.items() if not v["cols"]]:
        del tables[t]
    for t, v in tables.items():
        kinds = [kind(c["type"]) for c in v["cols"].values()]
        decl = [f"{q(c)} {k[0]}" for c, k in zip(v["cols"], kinds)]
        if v["key"]:
            decl.append(f"PRIMARY KEY({', '.join(map(q, v['key']))})")
        try:
            out.execute(f"CREATE TABLE {q(t)}({', '.join(decl)})")
        except sqlite3.OperationalError as e:
            raise PgError(f"table {t} cannot be copied: {e}")
        conv = [k[1] for k in kinds]
        rows = ([x if x is None or f is None else f(x) for x, f in zip(r, conv)]
                for r in db.rows(f"SELECT {', '.join(map(q, v['cols']))} FROM {q(v['schema'])}.{q(v['name'])}"))
        fill(out, t, list(v["cols"]), rows, not v["key"])
    return {"tables": tables, "objects": objects, "sequences": sequences}


def fill(out, t, cols, rows, numbered):
    if numbered:
        rows = list(rows)
        rows = ([i] + list(r) for i, r in zip(rowids(rows), rows))
    names = (["_rowid_"] if numbered else []) + [q(c) for c in cols]
    out.executemany(f"INSERT INTO {q(t)}({', '.join(names)}) VALUES({', '.join('?' * len(names))})", rows)


def meta(path, schema="main", db=None):
    """The stored PostgreSQL facts of a copy, or None for a copy of a SQLite database."""
    own = db or sqlite3.connect(path)
    try:
        if not own.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE name = '{META}'").fetchone():
            return None
        return json.loads(own.execute(f"SELECT data FROM {schema}.{META}").fetchone()[0])
    finally:
        if not db:
            own.close()


def align(before, now):
    """Number the rows of tables without a primary key by the columns both copies have, so that a new or dropped column
    does not make every row look different."""
    b, a = meta(before), meta(now)
    for t, v in b["tables"].items():
        w = a["tables"].get(t)
        if not w or (v["key"] and w["key"]):
            continue
        shared = [c for c in v["cols"] if c in w["cols"]]
        for path, m, other in ((before, b, w), (now, a, v)):
            mine = m["tables"][t]
            if shared and not mine["key"] and mine.get("numbered", list(mine["cols"])) != shared:
                db = sqlite3.connect(path)
                try:
                    sel = ", ".join(map(q, mine["cols"]))
                    rows = db.execute(f"SELECT {sel} FROM {q(t)}").fetchall()
                    at = [list(mine["cols"]).index(c) for c in shared]
                    db.execute(f"DELETE FROM {q(t)}")
                    db.executemany(f"INSERT INTO {q(t)}(_rowid_, {sel}) VALUES({', '.join('?' * (len(mine['cols']) + 1))})",
                                   ([i] + list(r) for i, r in zip(rowids([[r[k] for k in at] for r in rows]), rows)))
                    mine["numbered"] = shared
                    db.execute(f"UPDATE {META} SET data = ?", (json.dumps(m, ensure_ascii=False),))
                    db.commit()
                finally:
                    db.close()


def ddl(t, v):
    """CREATE TABLE in PostgreSQL's words, for the model that reads the structure."""
    lines = [f"  {q(c)} {d['type']}" + (" NOT NULL" if d["notnull"] else "") + (f" DEFAULT {d['default']}" if d["default"] else "") for c, d in v["cols"].items()]
    if v["key"]:
        lines.append(f"  PRIMARY KEY ({', '.join(map(q, v['key']))})")
    lines += [f"  {f[3]}" for f in v["fks"]]
    return f"CREATE TABLE {q(t)} (\n" + ",\n".join(lines) + "\n)" + ("" if v["key"] else "  -- no primary key: an updated row counts as deleted")
