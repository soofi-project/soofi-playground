#!/usr/bin/env python3
"""Seed a synthetic spare-parts catalog for the procurement agent.

One plant (the same three lines and machine ids as machine-data-agent), a
parts master, stock per storage location, supplier offers and compatible
substitutes. "Today" is fixed at Monday 2026-11-02, and every offer's
earliest delivery date is precomputed from its lead time in working days
(Mon-Fri, no public holidays in the period), so the model never has to do
calendar arithmetic.

Thirteen parts are planted — the ones data/requests.jsonl asks for, each set
up so that exactly one answer is right (see the README). Around them, a
filler catalog drawn from a fixed seed gives search_parts something to
search through. Every run writes the byte-identical file; the requests'
gold answers are computed from it by solve() in run.py, not stored.

Usage:
  python3 usecases/parts-procurement-agent/seed_data.py [path]
  default path: files/usecases/parts-procurement-agent/catalog.json (gitignored)
"""

import datetime
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

DEFAULT_PATH = os.path.join(llm.out_dir("parts-procurement-agent"), "catalog.json")
TODAY = datetime.date(2026, 11, 2)  # a Monday

LOCATIONS = {
    "ZL": "Zentrallager",
    "HL-L1": "Handlager Pressenlinie",
    "HL-L2": "Handlager Spritzguss",
    "HL-L3": "Handlager Montage",
}

SUPPLIERS = {
    "S-HYD": "Hydraulik Kraus GmbH",
    "S-IND": "Industriebedarf Nord KG",
    "S-EXP": "ExpressTeile24 GmbH",
    "S-ELK": "Elektro Becker GmbH",
    "S-OEM": "Spritzguss OEM Service AG",
    "S-PNE": "Pneumatik Schuster OHG",
}

# part_no: (description, unit, machines)
# stock: [(location, on_hand, reserved)]
# offers: [(supplier, unit_price, moq, shipping, lead_time_working_days)]
# alternatives: [(part_no, "drop-in" | "conditional", note)]
PLANTED = {
    # r01: stock covers the need, across two locations
    "PS-M12-4": {
        "description": "Induktiver Näherungsschalter M12, 4 mm, PNP, 24 V DC",
        "unit": "Stück", "machines": ["M-301", "M-302"],
        "stock": [("ZL", 4, 0), ("HL-L3", 2, 0)],
        "offers": [("S-ELK", 38.50, 1, 6.90, 2), ("S-EXP", 44.00, 1, 0.0, 1)],
    },
    # r02: the cheapest supplier is too slow
    "DS-250": {
        "description": "Dichtungssatz Hydraulikzylinder HP-250",
        "unit": "Satz", "machines": ["M-101", "M-102"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-IND", 178.00, 1, 0.0, 8), ("S-HYD", 229.00, 1, 25.00, 2),
                   ("S-EXP", 262.00, 1, 0.0, 1)],
    },
    # r03: on hand would cover it, but most of it is reserved; MOQ trap
    "BRG-6205": {
        "description": "Rillenkugellager 6205-2RS, 25x52x15 mm",
        "unit": "Stück", "machines": ["M-104", "M-301", "M-302"],
        "stock": [("ZL", 8, 5)],
        "offers": [("S-IND", 7.90, 10, 6.90, 3), ("S-EXP", 14.50, 1, 9.90, 1)],
    },
    # r04: the original cannot arrive in time, only a drop-in substitute can;
    # a conditional substitute is in stock as a trap
    "TF-J300": {
        "description": "Thermofühler Heißkanal Typ J, 300 mm",
        "unit": "Stück", "machines": ["M-203"],
        "stock": [("ZL", 0, 0), ("HL-L2", 0, 0)],
        "offers": [("S-OEM", 148.00, 1, 0.0, 12)],
        "alternatives": [
            ("TF-J300B", "drop-in", "Nachbau, gleiche Bauform und Kennlinie Typ J"),
            ("TF-K300", "conditional", "Typ K: Regler am Heißkanalgerät muss umparametriert "
                                       "werden, Freigabe durch Instandhaltungsplanung nötig"),
        ],
    },
    "TF-J300B": {
        "description": "Thermofühler Heißkanal Typ J, 300 mm (Nachbau)",
        "unit": "Stück", "machines": ["M-203"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-ELK", 64.00, 1, 8.50, 2), ("S-EXP", 79.00, 1, 0.0, 1)],
    },
    "TF-K300": {
        "description": "Thermofühler Heißkanal Typ K, 300 mm",
        "unit": "Stück", "machines": ["M-201", "M-202"],
        "stock": [("HL-L2", 5, 0)],
        "offers": [("S-ELK", 58.00, 1, 8.50, 2)],
    },
    # r05: the lowest unit price comes with an MOQ that breaks the budget
    "SR-24-3": {
        "description": "Sicherheitsrelais 24 V DC, 3 Schließer, 1 Öffner",
        "unit": "Stück", "machines": ["M-301", "M-303"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-ELK", 92.00, 10, 0.0, 3), ("S-IND", 139.00, 1, 12.00, 4),
                   ("S-EXP", 151.00, 1, 0.0, 1)],
    },
    # r06: infeasible — fast is too expensive, affordable is too slow
    "SM-75": {
        "description": "Servomotor 7,5 kW Schwenkachse Angussroboter",
        "unit": "Stück", "machines": ["M-204"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-OEM", 2380.00, 1, 0.0, 1), ("S-IND", 1790.00, 1, 35.00, 6)],
        "alternatives": [
            ("SM-90", "conditional", "größere Baureihe, Flanschadapter und neue "
                                     "Antriebsparameter nötig, Freigabe durch Hersteller"),
        ],
    },
    "SM-90": {
        "description": "Servomotor 9 kW",
        "unit": "Stück", "machines": [],
        "stock": [("ZL", 1, 0)],
        "offers": [("S-OEM", 2650.00, 1, 0.0, 2)],
    },
    # r07: no part number given; a similar part for another machine is cheaper
    "WE-G12": {
        "description": "Druckluft-Wartungseinheit G1/2, Filterregler mit Öler",
        "unit": "Stück", "machines": ["M-302"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-PNE", 168.00, 1, 9.90, 4), ("S-EXP", 199.00, 1, 0.0, 1)],
    },
    "WE-G38": {
        "description": "Druckluft-Wartungseinheit G3/8, Filterregler mit Öler",
        "unit": "Stück", "machines": ["M-301", "M-303"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-PNE", 112.00, 1, 9.90, 4), ("S-EXP", 139.00, 1, 0.0, 1)],
    },
    # r08: two lines for the Friday maintenance; one is partly in stock
    "FP-40": {
        "description": "Filterpatrone Hydraulik-Rücklauffilter 10 µm",
        "unit": "Stück", "machines": ["M-101", "M-102", "M-203"],
        "stock": [("ZL", 3, 0), ("HL-L1", 1, 0)],
        "offers": [("S-HYD", 18.50, 12, 0.0, 2), ("S-IND", 24.90, 1, 6.90, 3)],
    },
    "KR-SPZ-1250": {
        "description": "Schmalkeilriemen SPZ 1250",
        "unit": "Stück", "machines": ["M-103"],
        "stock": [("ZL", 0, 0)],
        "offers": [("S-IND", 21.40, 1, 6.90, 3), ("S-EXP", 26.00, 1, 0.0, 1)],
    },
}

FILLER_KINDS = [
    ("NS", "Näherungsschalter M18, 8 mm, PNP", ["M-101", "M-102", "M-301"]),
    ("LS", "Lichtschranke Einweg, Reichweite 10 m", ["M-301", "M-303"]),
    ("MV", "Magnetventil 5/2-Wege, 24 V DC", ["M-201", "M-202", "M-302"]),
    ("ZY", "Pneumatikzylinder 32x100", ["M-204", "M-301"]),
    ("DR", "Drosselrückschlagventil G1/4", ["M-302"]),
    ("SL", "Hydraulikschlauch DN12, 1000 mm", ["M-101", "M-102", "M-203"]),
    ("HZ", "Heizband Plastifizierzylinder 450 W", ["M-201", "M-202", "M-203"]),
    ("SS", "Sicherung 10 A träge, 5x20", ["M-303"]),
    ("NT", "Netzteil 24 V DC, 10 A", ["M-301", "M-302", "M-303"]),
    ("GR", "Greiferbacken Satz Angussroboter", ["M-204"]),
    ("DS", "Dichtungssatz Pneumatikzylinder 32", ["M-204", "M-301"]),
    ("BRG", "Rillenkugellager 6204-2RS, 20x47x14 mm", ["M-104", "M-302"]),
    ("KR", "Schmalkeilriemen SPZ 1000", ["M-103"]),
    ("FP", "Filterpatrone Druckluft 5 µm", ["M-302", "M-303"]),
    ("TF", "Thermofühler Werkzeugtemperierung Pt100", ["M-201", "M-202"]),
]


def working_days_after(day, n):
    while n > 0:
        day += datetime.timedelta(1)
        if day.weekday() < 5:
            n -= 1
    return day


def _entry(part_no, spec):
    offers = []
    for sup, price, moq, ship, lead in spec["offers"]:
        delivery = working_days_after(TODAY, lead)
        offers.append({"supplier_id": sup, "supplier": SUPPLIERS[sup],
                       "unit_price_eur": round(price, 2), "moq": moq,
                       "shipping_eur": round(ship, 2), "lead_time_working_days": lead,
                       "earliest_delivery": delivery.isoformat(),
                       "earliest_delivery_weekday": delivery.strftime("%A")})
    return {"part_no": part_no, "description": spec["description"], "unit": spec["unit"],
            "machines": spec["machines"],
            "stock": [{"location": loc, "location_name": LOCATIONS[loc],
                       "on_hand": oh, "reserved": rs} for loc, oh, rs in spec["stock"]],
            "offers": offers,
            "alternatives": [{"part_no": p, "compatibility": c, "note": n}
                             for p, c, n in spec.get("alternatives", [])]}


def build():
    rnd = random.Random(1102)
    parts = {p: _entry(p, s) for p, s in PLANTED.items()}
    for prefix, desc, machines in FILLER_KINDS:
        for variant in range(rnd.randint(1, 3)):
            part_no = "%s-%03d" % (prefix, rnd.randint(100, 999))
            if part_no in parts:
                continue
            sups = rnd.sample(sorted(SUPPLIERS), rnd.randint(1, 3))
            base = rnd.choice([6, 12, 25, 48, 90, 160, 320])
            spec = {"description": desc + ("" if variant == 0 else " (Variante %d)" % (variant + 1)),
                    "unit": "Stück", "machines": rnd.sample(machines, rnd.randint(1, len(machines))),
                    "stock": [(rnd.choice(sorted(LOCATIONS)), rnd.randint(0, 12), 0)],
                    "offers": [(s, round(base * rnd.uniform(0.8, 1.4), 2), rnd.choice([1, 1, 1, 5, 10]),
                                rnd.choice([0.0, 6.90, 9.90]), rnd.randint(1, 10)) for s in sups]}
            parts[part_no] = _entry(part_no, spec)
    return {"today": TODAY.isoformat(), "today_weekday": TODAY.strftime("%A"),
            "locations": LOCATIONS, "suppliers": SUPPLIERS,
            "parts": dict(sorted(parts.items()))}


def write(path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(build(), f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PATH
    write(path)
    print("seeded " + path)
