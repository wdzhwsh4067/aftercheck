"""A small hotel application that keeps writing while an agent works on its database.

  python3 examples/hotel.py FOLDER [SECONDS]

Creates FOLDER/bookings-v1.db and the link FOLDER/current.db, which is what the application opens. Then it adds bookings
and checks guests in, a few times per second, until SECONDS have passed or it is stopped. Every write is also noted in
FOLDER/app.log, so you can verify afterwards that nothing was lost.
"""
import datetime
import json
import os
import random
import sqlite3
import sys
import time


def create(folder):
    os.makedirs(folder, exist_ok=True)
    db, rnd = sqlite3.connect(os.path.join(folder, "bookings-v1.db")), random.Random(7)
    db.executescript("""CREATE TABLE guests(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT, phone TEXT);
        CREATE TABLE rooms(id INTEGER PRIMARY KEY, type TEXT, price REAL);
        CREATE TABLE bookings(id INTEGER PRIMARY KEY, guest_id INTEGER NOT NULL REFERENCES guests(id), room_id INTEGER REFERENCES rooms(id),
          check_in TEXT, check_out TEXT, status TEXT DEFAULT 'confirmed', total REAL);
        CREATE INDEX bookings_by_day ON bookings(check_in);""")
    names = [f"{a} {b}" for a in ("Maria", "Wei", "John", "Aisha", "Paul", "Elena") for b in ("Lopez", "Chen", "Smith", "Khan", "Rossi")]
    db.executemany("INSERT INTO guests VALUES(?,?,?,?)", [(i, rnd.choice(names), f"g{i}@example.com", f"555-{i:04}") for i in range(1, 801)])
    db.executemany("INSERT INTO rooms VALUES(?,?,?)", [(i, rnd.choice(("single", "double", "suite")), rnd.randint(60, 400)) for i in range(1, 81)])
    today = datetime.date.today()
    for i in range(1, 4001):
        day = today + datetime.timedelta(rnd.randint(-700, 150))
        out = day + datetime.timedelta(rnd.randint(1, 7))
        db.execute("INSERT INTO bookings VALUES(?,?,?,?,?,?,?)", (i, rnd.randint(1, 800), rnd.randint(1, 80), str(day), str(out), "completed" if out < today else "confirmed", rnd.randint(60, 2000)))
    db.commit()
    db.close()
    os.symlink("bookings-v1.db", os.path.join(folder, "current.db"))


def work(folder, seconds):
    rnd, end = random.Random(), time.time() + seconds
    with open(os.path.join(folder, "app.log"), "a") as log:
        while time.time() < end:
            time.sleep(rnd.uniform(.2, .6))
            try:
                db = sqlite3.connect(os.path.join(folder, "current.db"), timeout=5)     # opened anew each time: follows the link
                with db:
                    if rnd.random() < .7:
                        day = datetime.date.today() + datetime.timedelta(rnd.randint(1, 90))
                        i = db.execute("INSERT INTO bookings(guest_id, room_id, check_in, check_out, total) VALUES(?,?,?,?,?)", (rnd.randint(1, 800), rnd.randint(1, 80), str(day), str(day + datetime.timedelta(2)), 300)).lastrowid
                        note = {"new": i}
                    else:
                        i = db.execute("SELECT id FROM bookings WHERE status='confirmed' ORDER BY random() LIMIT 1").fetchone()[0]
                        db.execute("UPDATE bookings SET status='checked_in' WHERE id=?", (i,))
                        note = {"checked_in": i}
                db.close()
            except (sqlite3.Error, TypeError) as e:
                note = {"error": str(e)}
            log.write(json.dumps({"time": time.time(), **note}) + "\n")
            log.flush()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if not os.path.lexists(os.path.join(sys.argv[1], "current.db")):
        create(sys.argv[1])
    work(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 1e9)
