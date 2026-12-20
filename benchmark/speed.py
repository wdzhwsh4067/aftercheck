"""How long one check takes as the database grows.  python3 benchmark/speed.py [FOLDER]"""
import os
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from aftercheck import compare  # noqa: E402


def build(path, n):
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE guests(id INTEGER PRIMARY KEY, name TEXT, email TEXT); CREATE TABLE bookings(id INTEGER PRIMARY KEY, guest INTEGER REFERENCES guests(id), check_in TEXT, status TEXT, total REAL, note TEXT)")
    db.execute("WITH RECURSIVE s(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM s WHERE i<?) INSERT INTO guests SELECT i, 'Guest '||i, 'g'||i||'@example.com' FROM s", (n // 10,))
    db.execute("WITH RECURSIVE s(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM s WHERE i<?) INSERT INTO bookings SELECT i, i%?+1, date('2022-01-01', (i*7919%1800)||' days'), CASE i%5 WHEN 0 THEN 'cancelled' ELSE 'done' END, i%997+0.5, 'note '||i FROM s", (n, n // 10))
    db.commit()
    db.close()


with tempfile.TemporaryDirectory(dir=sys.argv[1] if len(sys.argv) > 1 else None) as d:
    live, before, now = (os.path.join(d, x) for x in ("live.db", "before.db", "now.db"))
    print("| Rows | File | Copy | Compare, nothing changed | Compare, 5% deleted and 5% updated |\n|---|---|---|---|---|")
    for n in (10_000, 100_000, 1_000_000):
        for p in (live, before, now):
            if os.path.exists(p):
                os.remove(p)
        build(live, n)
        t = time.perf_counter()
        compare.copy(live, before)
        copied = time.perf_counter() - t
        quiet = compare.compare(before, live)[1]
        db = sqlite3.connect(live)
        db.execute("DELETE FROM bookings WHERE id % 20 = 0")
        db.execute("UPDATE bookings SET total = total * 1.1 WHERE id % 20 = 1")
        db.commit()
        db.close()
        compare.copy(live, now)
        busy = compare.compare(before, now, scope=[{"table": "bookings", "action": "delete", "where": "id % 40 = 0"}])[1]
        print(f"| {n:,} | {os.path.getsize(before) / 1e6:.0f} MB | {copied:.2f} s | {quiet:.2f} s | {busy:.2f} s |", flush=True)
