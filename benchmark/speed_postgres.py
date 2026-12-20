"""How long one check of a PostgreSQL database takes.  python3 benchmark/speed_postgres.py postgresql://user@host/EMPTY_DATABASE"""
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from aftercheck import compare, pg  # noqa: E402

url = sys.argv[1]
run = lambda sql: subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", url, "-c", sql], check=True)
print("| Rows | Copy | Compare, nothing changed | Compare, 5% deleted and 5% updated | Ask whether anything changed |\n|---|---|---|---|---|")
with tempfile.TemporaryDirectory() as d:
    a, b = os.path.join(d, "a.db"), os.path.join(d, "b.db")
    for n in (10_000, 100_000, 1_000_000):
        run(f"""CREATE TABLE bookings(id serial PRIMARY KEY, guest int, check_in date, status text, total numeric(10,2), note text);
            INSERT INTO bookings(guest, check_in, status, total, note) SELECT i % 1000, date '2022-01-01' + i % 1800, CASE WHEN i % 5 = 0 THEN 'cancelled' ELSE 'done' END, i % 997 + 0.5, 'note ' || i FROM generate_series(1, {n}) i""")
        t0 = time.perf_counter()
        compare.copy(url, a)
        t1 = time.perf_counter()
        quiet = compare.compare(a, a)[1]
        run("DELETE FROM bookings WHERE id % 20 = 0; UPDATE bookings SET total = total * 1.1 WHERE id % 20 = 1")
        compare.copy(url, b)
        busy = compare.compare(a, b)[1]
        with pg.Psql(url) as c:
            pg.state(c)
            t2 = time.perf_counter()
            for _ in range(100):
                pg.state(c)
            t3 = time.perf_counter()
        print(f"| {n:,} | {t1 - t0:.2f} s | {quiet:.2f} s | {busy:.2f} s | {(t3 - t2) * 10:.2f} ms |", flush=True)
        run("DROP TABLE bookings")
