#!/usr/bin/env python3
"""Seed a synthetic maintenance database for the fault-triage agent.

The same plant as machine-data-agent (three lines, eleven machines), but
the maintenance side of it: an alarm log, an error-code manual, hourly
sensor readings, a spare-parts store and a maintenance log, covering
2026-10-16 00:00 to 2026-10-23 10:00 ("now" for the agent). Everything is
drawn from a fixed seed, so every run writes the identical database.

Each case in data/cases.jsonl has its story planted on top of the noise:

  M-203  E-417 daily, hot-runner zone 3 average sinking   -> heater band
  M-201  E-417 since a heater swap, readings jumping       -> thermocouple
  M-102  E-221, hydraulic pressure sinking, oil cool       -> seal kit
  M-101  E-221, pressure low all week, oil hot             -> pump, NOT in stock
  M-104  E-330 repeatedly, motor current rising            -> deburring brush
  M-301  E-105 once in seven days                          -> no work order
  M-302  E-105 four times                                  -> clean the sensor
  M-303  E-999, a code the manual does not know            -> no work order

The manual entries spell out the decision rules, so every case has exactly
one correct outcome; the agent has to fetch the evidence to apply them.

Usage:
  python3 usecases/fault-triage-agent/seed_db.py [path]
  default path: files/usecases/fault-triage-agent/maintenance.sqlite (gitignored)
"""

import datetime
import os
import random
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

DEFAULT_DB = os.path.join(llm.out_dir("fault-triage-agent"), "maintenance.sqlite")

SCHEMA = """
CREATE TABLE machines (
  machine_id  TEXT PRIMARY KEY,
  line        TEXT NOT NULL,
  name        TEXT NOT NULL
);
CREATE TABLE error_codes (
  code        TEXT PRIMARY KEY,
  title       TEXT NOT NULL,
  manual      TEXT NOT NULL      -- the manual entry, returned verbatim
);
CREATE TABLE alarms (
  ts          TEXT NOT NULL,     -- 'YYYY-MM-DD HH:MM'
  machine_id  TEXT NOT NULL,
  code        TEXT NOT NULL,
  message     TEXT NOT NULL
);
CREATE TABLE signals (
  machine_id  TEXT NOT NULL,
  signal      TEXT NOT NULL,
  unit        TEXT NOT NULL,
  PRIMARY KEY (machine_id, signal)
);
CREATE TABLE readings (
  machine_id  TEXT NOT NULL,
  signal      TEXT NOT NULL,
  ts          TEXT NOT NULL,     -- hourly, 'YYYY-MM-DD HH:00'
  value       REAL NOT NULL
);
CREATE TABLE parts (
  part_no     TEXT PRIMARY KEY,
  description TEXT NOT NULL,
  qty         INTEGER NOT NULL,
  location    TEXT NOT NULL
);
CREATE TABLE maintenance_log (
  day         TEXT NOT NULL,     -- 'YYYY-MM-DD'
  machine_id  TEXT NOT NULL,
  work        TEXT NOT NULL,
  parts       TEXT NOT NULL      -- comma-separated part numbers, may be empty
);
"""

MACHINES = [
    ("M-101", "L1 Pressenlinie", "Hydraulische Presse HP-250"),
    ("M-102", "L1 Pressenlinie", "Hydraulische Presse HP-250"),
    ("M-103", "L1 Pressenlinie", "Exzenterpresse EP-80"),
    ("M-104", "L1 Pressenlinie", "Entgratstation"),
    ("M-201", "L2 Spritzguss", "Spritzgießmaschine 150 t"),
    ("M-202", "L2 Spritzguss", "Spritzgießmaschine 150 t"),
    ("M-203", "L2 Spritzguss", "Spritzgießmaschine 250 t"),
    ("M-204", "L2 Spritzguss", "Angussroboter"),
    ("M-301", "L3 Montage", "Montageautomat Rundtakt"),
    ("M-302", "L3 Montage", "Schraubstation"),
    ("M-303", "L3 Montage", "End-of-Line-Prüfstand"),
]

ERROR_CODES = [
    ("E-050", "Schutztür geöffnet", """E-050 Schutztür geöffnet (all machines)
Information only. The door was opened during operation; the machine stops safely.
No work order. Acknowledge on the HMI."""),
    ("E-105", "Lichtvorhang unterbrochen", """E-105 Lichtvorhang unterbrochen (assembly machines M-301, M-302)
Check: get_alarm_history for E-105 on the machine over the last 7 days.
Causes:
- INTRUSION: E-105 occurred at most twice in 7 days. Someone reached into the field. No work order; acknowledge and brief the shift.
- SENSOR_DIRTY: E-105 occurred 3 or more times in 7 days. Receiver or emitter lens dirty. Work order: clean and realign both lenses, no parts. Priority: low."""),
    ("E-221", "Hydraulikdruck zu niedrig", """E-221 Hydraulikdruck zu niedrig (hydraulic presses HP-250, M-101, M-102)
Check: signals hydraulic_pressure (nominal 200 bar) and oil_temp (normal below 55 °C), last 7 days, daily values.
Causes:
- SEAL_LEAK: daily average pressure falls day by day, oil_temp stays below 55 °C. Part: DS-HP250 (cylinder seal kit).
- PUMP_WORN: pressure below 185 bar on every day of the period AND oil_temp above 60 °C. Part: HP-PUMP-250 (hydraulic pump).
Priority: as the general rule (high if the machine is stopped, otherwise medium)."""),
    ("E-330", "Motorschutz ausgelöst", """E-330 Motorschutz ausgelöst (deburring station M-104)
Check: signals motor_current (nominal 8.0 A) and vibration (normal below 4.5 mm/s), last 7 days.
Causes:
- BRUSH_CLOGGED: motor_current rises over the period, vibration stays below 4.5 mm/s. Part: BR-ENT-200 (deburring brush).
- BEARING_DAMAGE: vibration above 4.5 mm/s on any day. Part: LG-6205 (spindle bearing).
Priority: as the general rule."""),
    ("E-417", "Heißkanal Temperaturabweichung", """E-417 Heißkanal Temperaturabweichung Zone 3 (injection moulding machines M-201..M-203)
Check: signal hot_runner_z3_temp (setpoint 240 °C), last 7 days, daily values; get_maintenance_log for the machine; and get_machine for its clamping force, which decides the heater band.
Causes:
- HEATER_DEFECT: daily average falls steadily and ends more than 10 K below setpoint; daily max-min spread stays below 60 K. Part: heater band, HB-150-Z3 for 150 t machines, HB-250-Z3 for 250 t machines.
- THERMOCOUPLE_DEFECT: daily average stays within 10 K of setpoint but the daily max-min spread exceeds 60 K, typically right after a heater band was replaced. Part: TC-J-06 (type J thermocouple).
Priority: as the general rule."""),
    ("E-612", "Schmierung Füllstand niedrig", """E-612 Schmierung Füllstand niedrig (presses)
Refill the central lubrication reservoir during the next set-up. No work order."""),
]

PARTS = [
    ("DS-HP250", "Dichtungssatz Zylinder HP-250", 3, "Lager A, Regal 4-2"),
    ("HP-PUMP-250", "Hydraulikpumpe HP-250", 0, "Lager A, Regal 7-1"),
    ("HB-150-Z3", "Heizband Heißkanal Zone 3, 150 t", 2, "Lager B, Regal 2-3"),
    ("HB-250-Z3", "Heizband Heißkanal Zone 3, 250 t", 1, "Lager B, Regal 2-4"),
    ("TC-J-06", "Thermoelement Typ J, 6 mm", 6, "Lager B, Regal 2-5"),
    ("BR-ENT-200", "Entgratbürste 200 mm", 4, "Lager A, Regal 3-1"),
    ("LG-6205", "Spindellager 6205-2RS", 5, "Lager A, Regal 3-2"),
    ("FL-HYD-10", "Rücklauffilter 10 µm", 8, "Lager A, Regal 4-1"),
]

START = datetime.datetime(2026, 10, 16, 0, 0)
NOW = datetime.datetime(2026, 10, 23, 10, 0)
HOURS = int((NOW - START).total_seconds() // 3600)  # 178


def frac(t):
    """0.0 at START, 1.0 at NOW."""
    return (t - START).total_seconds() / (NOW - START).total_seconds()


def build(path):
    if os.path.exists(path):
        os.remove(path)
    rnd = random.Random(417)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO machines VALUES (?,?,?)", MACHINES)
    db.executemany("INSERT INTO error_codes VALUES (?,?,?)", ERROR_CODES)
    db.executemany("INSERT INTO parts VALUES (?,?,?,?)", PARTS)

    # --- signals: (machine, signal, unit, value(t, hour_index)) ----------
    heater_swap = datetime.datetime(2026, 10, 21, 13, 0)

    def hot_m203(t, _i):  # heater band failing: smooth decline 240 -> ~226
        return 240.0 - 14.0 * frac(t) ** 1.3 + rnd.gauss(0, 1.2)

    def hot_m201(t, i):  # thermocouple: fine until the swap, then jumps
        v = 240.0 + rnd.gauss(0, 1.0)
        if t >= heater_swap and i % 7 == 3:  # every 7 h, alternating up and down
            v += (1 if (i // 7) % 2 else -1) * rnd.uniform(45, 80)
        return v

    def hot_m202(t, _i):
        return 240.0 + rnd.gauss(0, 1.0)

    def p_m102(t, _i):  # seal leak: sinking pressure, oil fine
        return 199.0 - 26.0 * frac(t) + rnd.gauss(0, 1.5)

    def p_m101(t, _i):  # pump worn: low throughout
        return 178.0 - 3.0 * frac(t) + rnd.gauss(0, 1.5)

    def oil_m102(t, _i):
        return 46.0 + rnd.gauss(0, 1.5)

    def oil_m101(t, _i):
        return 63.0 + 4.0 * frac(t) + rnd.gauss(0, 1.0)

    def cur_m104(t, _i):  # brush clogging: current rising, vibration normal
        return 8.0 + 3.5 * frac(t) ** 1.5 + rnd.gauss(0, 0.2)

    def vib_m104(t, _i):
        return 2.1 + rnd.gauss(0, 0.25)

    def cycle(base):
        return lambda t, _i: base + rnd.gauss(0, base * 0.02)

    def leak_pressure(t, _i):
        return 6.0 + rnd.gauss(0, 0.05)

    SIGNALS = [
        ("M-101", "hydraulic_pressure", "bar", p_m101),
        ("M-101", "oil_temp", "°C", oil_m101),
        ("M-102", "hydraulic_pressure", "bar", p_m102),
        ("M-102", "oil_temp", "°C", oil_m102),
        ("M-104", "motor_current", "A", cur_m104),
        ("M-104", "vibration", "mm/s", vib_m104),
        ("M-201", "hot_runner_z3_temp", "°C", hot_m201),
        ("M-202", "hot_runner_z3_temp", "°C", hot_m202),
        ("M-203", "hot_runner_z3_temp", "°C", hot_m203),
        ("M-301", "cycle_time", "s", cycle(6.0)),
        ("M-302", "cycle_time", "s", cycle(9.0)),
        ("M-303", "test_pressure", "bar", leak_pressure),
    ]
    for mid, sig, unit, fn in SIGNALS:
        db.execute("INSERT INTO signals VALUES (?,?,?)", (mid, sig, unit))
        for i in range(HOURS):
            t = START + datetime.timedelta(hours=i)
            db.execute("INSERT INTO readings VALUES (?,?,?,?)",
                       (mid, sig, t.strftime("%Y-%m-%d %H:00"), round(fn(t, i), 1)))

    # --- alarms -----------------------------------------------------------
    alarms = []

    def at(day, hh, mm):
        return datetime.datetime(2026, 10, day, hh, mm).strftime("%Y-%m-%d %H:%M")

    for day in range(16, 24):  # M-203: E-417 every day, more often towards the end
        for _ in range(1 if day < 20 else 2):
            alarms.append((at(day, rnd.randint(6, 20) if day < 23 else rnd.randint(6, 9),
                              rnd.randint(0, 59)), "M-203", "E-417"))
    alarms.append((at(20, 16, 5), "M-201", "E-417"))  # the one that led to the swap
    for day, hh in [(22, 7), (22, 15), (23, 6), (23, 9)]:  # M-201: again after the swap
        alarms.append((at(day, hh, rnd.randint(0, 59)), "M-201", "E-417"))
    for day in [20, 21, 22, 23]:
        alarms.append((at(day, rnd.randint(6, 9), rnd.randint(0, 59)), "M-102", "E-221"))
    for day in range(16, 24):
        alarms.append((at(day, rnd.randint(6, 9), rnd.randint(0, 59)), "M-101", "E-221"))
    for day, hh in [(21, 11), (22, 8), (22, 17), (23, 6), (23, 8), (23, 9)]:
        alarms.append((at(day, hh, rnd.randint(0, 59)), "M-104", "E-330"))
    alarms.append((at(23, 8, 42), "M-301", "E-105"))
    for day, hh in [(17, 10), (19, 14), (21, 7), (23, 8)]:
        alarms.append((at(day, hh, rnd.randint(0, 59)), "M-302", "E-105"))
    alarms.append((at(23, 9, 12), "M-303", "E-999"))
    # noise: door openings and lubrication warnings, no story
    for _ in range(25):
        mid = rnd.choice(MACHINES)[0]
        alarms.append((at(rnd.randint(16, 22), rnd.randint(6, 21), rnd.randint(0, 59)),
                       mid, "E-050"))
    for mid in ["M-101", "M-102", "M-103"]:
        alarms.append((at(rnd.randint(16, 22), rnd.randint(6, 21), rnd.randint(0, 59)),
                       mid, "E-612"))
    titles = {c: t for c, t, _ in ERROR_CODES}
    db.executemany("INSERT INTO alarms VALUES (?,?,?,?)",
                   [(ts, mid, code, titles.get(code, "Unbekannte Störung, Code %s" % code))
                    for ts, mid, code in sorted(alarms)])

    # --- maintenance log ---------------------------------------------------
    db.executemany("INSERT INTO maintenance_log VALUES (?,?,?,?)", [
        ("2026-09-29", "M-203", "Wochenwartung, Heißkanal geprüft, i. O.", ""),
        ("2026-10-02", "M-101", "Rücklauffilter gewechselt", "FL-HYD-10"),
        ("2026-10-07", "M-102", "Wochenwartung", ""),
        ("2026-10-09", "M-104", "Bürste geprüft, Verschleiß 40 %", ""),
        ("2026-10-12", "M-201", "Wochenwartung", ""),
        ("2026-10-14", "M-302", "Schraubspindel getauscht", ""),
        ("2026-10-16", "M-101", "Ölstand geprüft, nachgefüllt 5 l", ""),
        ("2026-10-21", "M-201", "Heizband Zone 3 getauscht (E-417 am 20.10.)", "HB-150-Z3"),
    ])
    db.commit()
    db.close()


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DB
    build(path)
    print("seeded " + path)
