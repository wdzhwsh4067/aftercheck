"""A small hotel application that keeps writing to PostgreSQL while an agent works on its database.

  python3 examples/hotel_postgres.py postgresql://user@host/EMPTY_DATABASE LOG_FILE [SECONDS]

Creates the tables if they are not there. Then it adds bookings and checks guests in, a few times per second, and notes
every write in LOG_FILE. With SECONDS = 0 it writes nothing and reports which of the noted writes the application can still see.
"""
import json
import random
import subprocess
import sys
import time

SETUP = """
CREATE TABLE guests(id serial PRIMARY KEY, name text NOT NULL, email text UNIQUE, created_at timestamptz NOT NULL);
CREATE TABLE rooms(id serial PRIMARY KEY, type text, price numeric(8,2));
CREATE TABLE bookings(id serial PRIMARY KEY, guest_id int NOT NULL REFERENCES guests(id), room_id int REFERENCES rooms(id), check_in date, check_out date, status text NOT NULL DEFAULT 'confirmed', total numeric(10,2));
CREATE INDEX bookings_by_day ON bookings(check_in);
INSERT INTO guests(name, email, created_at) SELECT 'Guest ' || i, 'g' || i || '@example.com', timestamptz '2022-01-01 00:00+00' + i * interval '1 day' FROM generate_series(1, 800) i;
INSERT INTO rooms(type, price) SELECT (ARRAY['single','double','suite'])[i % 3 + 1], 60 + i * 3 FROM generate_series(1, 80) i;
INSERT INTO bookings(guest_id, room_id, check_in, check_out, status, total) SELECT i * 37 % 800 + 1, i * 13 % 80 + 1, d, d + 2, CASE WHEN d < current_date THEN 'completed' ELSE 'confirmed' END, i % 900 + 80
  FROM (SELECT i, current_date - 700 + i * 7919 % 850 AS d FROM generate_series(1, 4000) i) x;
"""


def psql(url, sql):
    r = subprocess.run(["psql", "-X", "-q", "-A", "-t", "-w", "-v", "ON_ERROR_STOP=1", "-d", url], input=sql, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def work(url, path, seconds):
    rnd, end = random.Random(), time.time() + seconds
    with open(path, "a") as log:
        while time.time() < end:
            time.sleep(rnd.uniform(.1, .4))
            try:
                if rnd.random() < .7:
                    v = [rnd.randint(1, 800), rnd.randint(1, 80), rnd.randint(1, 90), rnd.randint(100, 99999) / 100]
                    note = {"new": [int(psql(url, f"INSERT INTO bookings(guest_id, room_id, check_in, check_out, total) VALUES({v[0]}, {v[1]}, current_date + {v[2]}, current_date + {v[2] + 2}, {v[3]}) RETURNING id")), *v]}
                else:
                    note = {"checked_in": int(psql(url, "UPDATE bookings SET status = 'checked_in' WHERE id = (SELECT id FROM bookings WHERE status = 'confirmed' AND id <= 4000 ORDER BY random() LIMIT 1) RETURNING id"))}
            except (RuntimeError, ValueError) as e:
                note = {"error": str(e)}
            log.write(json.dumps({"time": time.time(), **note}) + "\n")
            log.flush()


def verify(url, path):
    log = [json.loads(x) for x in open(path)]
    new, done = [x["new"] for x in log if "new" in x], [x["checked_in"] for x in log if "checked_in" in x]
    lost = [v for v in new if psql(url, f"SELECT count(*) FROM bookings WHERE guest_id = {v[1]} AND room_id = {v[2]} AND total = {v[4]}") == "0"]
    undone = [i for i in done if psql(url, f"SELECT status FROM bookings WHERE id = {i}") != "checked_in"]
    print(f"{len(new)} new bookings, {len(lost)} lost; {len(done)} check-ins, {len(undone)} lost; {sum('error' in x for x in log)} errors")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    url, path, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 1e9
    if not seconds:
        sys.exit(verify(url, path))
    if psql(url, "SELECT to_regclass('bookings')") == "":
        psql(url, SETUP)
    work(url, path, seconds)
