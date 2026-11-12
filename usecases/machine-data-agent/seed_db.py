#!/usr/bin/env python3
"""Seed a synthetic production database for the machine-data agent.

One plant, three lines, eleven machines, one production week
(2026-10-19 .. 2026-10-23, Mon-Fri, two shifts = 960 planned minutes per
machine and day). Downtime events, good and scrap parts are drawn from a
fixed seed, so every run of this script writes the identical database —
the question set's gold answers are computed from it by SQL, not stored.

Two things are planted on top of the noise so the questions have a story:
M-203 (injection moulding) loses long stretches to tool problems every day,
and M-102 has a bad scrap day on 2026-10-21.

Usage:
  python3 usecases/machine-data-agent/seed_db.py [path]
  default path: files/usecases/machine-data-agent/plant.sqlite (gitignored)

The column comments inside the CREATE statements are kept by SQLite in
sqlite_master, which is where the agent's get_schema tool reads them from —
they are the agent's data dictionary.
"""

import datetime
import os
import random
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

DEFAULT_DB = os.path.join(llm.out_dir("machine-data-agent"), "plant.sqlite")

SCHEMA = """
CREATE TABLE lines (
  line_id   TEXT PRIMARY KEY,   -- e.g. 'L1'
  name      TEXT NOT NULL       -- human-readable name, German
);
CREATE TABLE machines (
  machine_id    TEXT PRIMARY KEY,                   -- e.g. 'M-101'
  line_id       TEXT NOT NULL REFERENCES lines,
  name          TEXT NOT NULL,                      -- German description
  ideal_cycle_s REAL NOT NULL                       -- ideal cycle time per part, seconds
);
CREATE TABLE reason_codes (
  code        TEXT PRIMARY KEY,  -- e.g. 'TOOL'
  description TEXT NOT NULL,     -- German
  planned     INTEGER NOT NULL   -- 1 = planned stop (maintenance, set-up), 0 = unplanned
);
CREATE TABLE downtime_events (
  event_id    INTEGER PRIMARY KEY,
  machine_id  TEXT NOT NULL REFERENCES machines,
  start_ts    TEXT NOT NULL,     -- ISO 8601 local time, 'YYYY-MM-DD HH:MM'
  minutes     INTEGER NOT NULL,  -- duration of the stop
  reason_code TEXT NOT NULL REFERENCES reason_codes,
  note        TEXT               -- free text from the operator, German
);
CREATE TABLE production (
  machine_id   TEXT NOT NULL REFERENCES machines,
  day          TEXT NOT NULL,    -- 'YYYY-MM-DD'
  planned_min  INTEGER NOT NULL, -- planned production time that day, minutes
  good_parts   INTEGER NOT NULL,
  scrap_parts  INTEGER NOT NULL,
  PRIMARY KEY (machine_id, day)
);
"""

LINES = [("L1", "Pressenlinie"), ("L2", "Spritzguss"), ("L3", "Montage")]
MACHINES = [
    ("M-101", "L1", "Hydraulische Presse HP-250", 12.0),
    ("M-102", "L1", "Hydraulische Presse HP-250", 12.0),
    ("M-103", "L1", "Exzenterpresse EP-80", 4.0),
    ("M-104", "L1", "Entgratstation", 8.0),
    ("M-201", "L2", "Spritzgießmaschine 150 t", 30.0),
    ("M-202", "L2", "Spritzgießmaschine 150 t", 30.0),
    ("M-203", "L2", "Spritzgießmaschine 250 t", 42.0),
    ("M-204", "L2", "Angussroboter", 30.0),
    ("M-301", "L3", "Montageautomat Rundtakt", 6.0),
    ("M-302", "L3", "Schraubstation", 9.0),
    ("M-303", "L3", "End-of-Line-Prüfstand", 15.0),
]
REASONS = [
    ("MECH", "Mechanischer Defekt", 0),
    ("ELEC", "Elektrische Störung", 0),
    ("HYD", "Hydraulikstörung", 0),
    ("TOOL", "Werkzeugproblem", 0),
    ("MAT", "Materialmangel", 0),
    ("QUAL", "Qualitätsproblem / Nacharbeit", 0),
    ("PLAN", "Geplante Wartung", 1),
    ("SETUP", "Rüsten / Produktwechsel", 1),
]
NOTES = {
    "MECH": ["Lager laufen rau", "Kette gelängt", "Greifer verbogen"],
    "ELEC": ["Sicherung ausgelöst", "Sensor Kabelbruch", "FU Fehler"],
    "HYD": ["Druckabfall", "Leckage an Verschraubung", "Öltemperatur hoch"],
    "TOOL": ["Auswerfer klemmt", "Werkzeug nachgearbeitet", "Heißkanal Zone 3 defekt"],
    "MAT": ["Granulat fehlt", "Coil leer, Nachschub verspätet", "Kleinteile fehlen"],
    "QUAL": ["Maßabweichung, Nachmessen", "Grat zu hoch", "Lunker"],
    "PLAN": ["Wochenwartung", "Filterwechsel"],
    "SETUP": ["Produktwechsel", "Werkzeugwechsel nach Plan"],
}
DAYS = [datetime.date(2026, 10, 19) + datetime.timedelta(d) for d in range(5)]
PLANNED_MIN = 960  # two shifts, 06:00-22:00


def build(path):
    if os.path.exists(path):
        os.remove(path)
    rnd = random.Random(43)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO lines VALUES (?,?)", LINES)
    db.executemany("INSERT INTO machines VALUES (?,?,?,?)", MACHINES)
    db.executemany("INSERT INTO reason_codes VALUES (?,?,?)", REASONS)
    unplanned = [r[0] for r in REASONS if not r[2]]

    for mid, line, _, cycle in MACHINES:
        for day in DAYS:
            events = []
            for _ in range(rnd.randint(0, 3)):
                code = rnd.choice(unplanned)
                events.append((code, rnd.randint(5, 45)))
            if rnd.random() < 0.3:
                events.append(("SETUP", rnd.randint(20, 60)))
            if day.weekday() == 4 and rnd.random() < 0.5:
                events.append(("PLAN", 60))
            if mid == "M-203":  # planted: chronic tool trouble
                events.append(("TOOL", rnd.randint(70, 130)))
            down = 0
            for code, minutes in events:
                start = datetime.datetime.combine(day, datetime.time(6)) + \
                    datetime.timedelta(minutes=rnd.randint(0, PLANNED_MIN - minutes))
                db.execute("INSERT INTO downtime_events (machine_id, start_ts, minutes,"
                           " reason_code, note) VALUES (?,?,?,?,?)",
                           (mid, start.strftime("%Y-%m-%d %H:%M"), minutes, code,
                            rnd.choice(NOTES[code])))
                down += minutes
            run_min = max(PLANNED_MIN - down, 0)
            total = int(run_min * 60 / cycle * rnd.uniform(0.82, 0.95))
            scrap_rate = rnd.uniform(0.005, 0.03)
            if mid == "M-102" and day == datetime.date(2026, 10, 21):
                scrap_rate = 0.112  # planted: bad scrap day
            scrap = int(round(total * scrap_rate))
            db.execute("INSERT INTO production VALUES (?,?,?,?,?)",
                       (mid, day.isoformat(), PLANNED_MIN, total - scrap, scrap))
    db.commit()
    db.close()


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB
    build(path)
    print("seeded " + path)
