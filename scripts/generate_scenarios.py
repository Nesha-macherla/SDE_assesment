"""Encodes the five departure schedules from the spec into scenario JSON files.

Run from the repo root:  python scripts/generate_scenarios.py
The committed scenarios/*.json are the output of this script; it exists so the
encoding of the human-readable tables is auditable, not magic.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "scenarios"
OUT.mkdir(exist_ok=True)

BASE_WORLD = {
    "speed_kmph": 60,
    "route": {
        "nodes": ["Bengaluru", "A", "B", "C", "D", "Kochi"],
        "segments_km": [100, 120, 100, 120, 100],
    },
    "stations": {
        "A": {"chargers": 1},
        "B": {"chargers": 1},
        "C": {"chargers": 1},
        "D": {"chargers": 1},
    },
    "battery": {"range_km": 240, "charge_minutes": 25, "charge_to": "full"},
}

BK = "Bengaluru->Kochi"
KB = "Kochi->Bengaluru"


def hhmm(base_min, offset):
    m = base_min + offset
    return f"{m // 60:02d}:{m % 60:02d}"


def bus(idx, prefix, operator, direction, dep):
    return {"id": f"bus-{prefix}-{idx:02d}", "operator": operator,
            "direction": direction, "departure": dep}


def even(prefix, direction, ops, start=19 * 60, step=15, n=10):
    return [bus(i + 1, prefix, ops[i % len(ops)], direction, hhmm(start, i * step))
            for i in range(n)]


BK_OPS = ["kpn", "freshbus", "flixbus"]
KB_OPS = ["freshbus", "flixbus", "kpn"]


def write(name, fname, description, buses, weights=None):
    doc = {
        "name": name,
        "description": description,
        "world": BASE_WORLD,
        "weights": weights or {"individual": 1.0, "operator": 1.0, "overall": 1.0},
        "buses": buses,
    }
    (OUT / fname).write_text(json.dumps(doc, indent=2))
    print("wrote", fname, f"({len(buses)} buses)")


# --- Scenario 1: even 15-min spacing ------------------------------------- #
write("Scenario 1 — Even spacing", "scenario_1.json",
      "Buses depart every 15 minutes in each direction starting 19:00. Baseline case.",
      even("BK", BK, BK_OPS) + even("KB", KB, KB_OPS))


# --- Scenario 2: bunched start (8 min for first 7, then 15 min) ----------- #
def bunched(prefix, direction, ops):
    times = [0, 8, 16, 24, 32, 40, 48, 63, 78, 93]  # minutes after 19:00
    return [bus(i + 1, prefix, ops[i % 3], direction, hhmm(19 * 60, t))
            for i, t in enumerate(times)]


write("Scenario 2 — Bunched start", "scenario_2.json",
      "Tight 8-min cluster over the first ~50 minutes, then spacing out. Heavy early contention.",
      bunched("BK", BK, BK_OPS) + bunched("KB", KB, KB_OPS))


# --- Scenario 3: asymmetric load ----------------------------------------- #
kb3 = [
    bus(1, "KB", "freshbus", KB, "19:00"),
    bus(2, "KB", "flixbus", KB, "19:35"),
    bus(3, "KB", "kpn", KB, "20:10"),
    bus(4, "KB", "freshbus", KB, "20:45"),
]
write("Scenario 3 — Asymmetric load", "scenario_3.json",
      "10 buses Bengaluru->Kochi (15-min), only 4 Kochi->Bengaluru. Uneven traffic across directions.",
      even("BK", BK, BK_OPS) + kb3)


# --- Scenario 4: operator-heavy (KPN dominates BK), operator weight = 2 --- #
bk4_ops = ["kpn"] * 8 + ["freshbus", "flixbus"]
bk4 = [bus(i + 1, "BK", bk4_ops[i], BK, hhmm(19 * 60, i * 15)) for i in range(10)]
kb4 = even("KB", KB, KB_OPS)
write("Scenario 4 — Operator-heavy", "scenario_4.json",
      "KPN owns 8 of 10 Bengaluru->Kochi buses. Tuning the operator weight up vs down should "
      "visibly change the schedule.",
      bk4 + kb4,
      weights={"individual": 1.0, "operator": 2.0, "overall": 1.0})


# --- Scenario 5: worst-case convergence (all 20 within 72 min, 8-min) ----- #
write("Scenario 5 — Worst case convergence", "scenario_5.json",
      "All 20 buses dispatched within a 72-minute window (every 8 min) from both ends. "
      "They collide at the inner stations. Maximum contention.",
      even("BK", BK, BK_OPS, step=8) + even("KB", KB, KB_OPS, step=8))

print("done")
