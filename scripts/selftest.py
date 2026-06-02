"""Sanity tests + live demonstrations of the two extension points.

Run:  python scripts/selftest.py
No test framework needed; plain asserts so it runs anywhere.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scheduler import Scheduler, list_scenarios, load_scenario
from scheduler.rules import (
    SoftRule, default_hard_rules, default_soft_rules,
)


def check_range(scenario, results):
    route = scenario.world.route
    rng = scenario.world.battery.range_km
    for r in results:
        d = [0.0] + [route.distance_from_origin(s, r.origin) for s in r.plan] + [route.total_km]
        for i in range(len(d) - 1):
            assert d[i + 1] - d[i] <= rng + 1e-6, f"{r.bus_id} range violated"


def check_one_charger(scenario, results):
    # no two charges overlap on the same single charger
    for sid, st in scenario.world.stations.items():
        if st.chargers != 1:
            continue
        spans = []
        for r in results:
            for c in r.charges:
                if c.station == sid:
                    spans.append((c.charge_start_min, c.charge_end_min))
        spans.sort()
        for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
            assert s2 >= e1 - 1e-6, f"charger overlap at {sid}"


def main():
    scen_dir = Path(__file__).resolve().parent.parent / "scenarios"
    for path in list_scenarios(scen_dir):
        sc = load_scenario(path)
        res = Scheduler().run(sc)
        check_range(sc, res)
        check_one_charger(sc, res)
        assert len(res) == len(sc.buses)
        assert all(len(r.charges) >= 2 for r in res), "every bus must charge >= 2x"
        print(f"OK  {sc.name}")

    # ---- demo: adding a soft rule needs ONE class, no engine change -------- #
    class PriorityBusRule(SoftRule):
        weight_key = "priority"
        def urgency(self, c, ctx):
            return c.priority * 1000.0  # huge boost for flagged buses

    sc = load_scenario(scen_dir / "scenario_5.json")
    sc.buses[7].priority = 1            # flag one bus (data field already exists)
    sc.weights["priority"] = 1.0        # weight lives in data, default 1.0 if absent
    sched = Scheduler(soft_rules=default_soft_rules() + [PriorityBusRule()])
    res = sched.run(sc)
    flagged = next(r for r in res if r.bus_id == sc.buses[7].id)
    base = Scheduler().run(load_scenario(scen_dir / "scenario_5.json"))
    base_wait = next(r for r in base if r.bus_id == sc.buses[7].id).total_wait_min
    print(f"OK  added PriorityBusRule live: flagged bus wait "
          f"{base_wait:.0f}m -> {flagged.total_wait_min:.0f}m (no engine edit)")

    # ---- demo: weight tuning changes the schedule ------------------------- #
    sc = load_scenario(scen_dir / "scenario_4.json")
    def first_nonkpn_pos(weight):
        sc.weights["operator"] = weight
        r = Scheduler().run(sc)
        order = sorted(
            ((c.charge_start_min, b.operator)
             for b in r for c in b.charges if c.station == "B"))
        return next(i for i, (_, op) in enumerate(order) if op != "kpn")
    p0, p2 = first_nonkpn_pos(0.0), first_nonkpn_pos(2.0)
    assert p2 < p0, "operator weight should pull non-KPN buses earlier"
    print(f"OK  operator weight tunable: first non-KPN at B moves {p0} -> {p2}")

    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    main()
