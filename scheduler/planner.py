"""Charging-plan selection — deciding *which* stations a bus uses.

This is deliberately separated from the dispatch engine (which decides *order*)
so either can be swapped independently. A planner is just a callable:

    plan(bus, world, hard_rules) -> list[str]   # station ids in travel order

Two strategies ship here. The engine takes a planner as a constructor argument
(defaulting to `central_planner`), so switching strategies is a one-line change
at the call site — no engine edit. That mirrors how the rule registries are
injected, keeping every scheduling decision pluggable.

  * central_planner   — fewest charges, tie-broken toward the most CENTRAL
                        stations. Concentrates load on the shared middle
                        stations, which is where the scenarios are built to
                        create contention. Good for *exercising* the dispatcher;
                        bad for total wait when one charger per station.

  * balanced_planner  — fewest charges, tie-broken toward the LEAST-LOADED
                        stations so far. Spreads buses across all stations,
                        using otherwise-idle capacity (A and D) and collapsing
                        wait times. This is the operationally sensible default
                        once you care about throughput, not just demonstrating
                        contention.

Both share the same feasibility core, so a hard rule added in rules.py is
honoured by either planner with no change here.
"""

from __future__ import annotations

from collections import Counter
from itertools import combinations

from .domain import Bus, World
from .rules import HardRule


def _feasible_min_charge_plans(
    bus: Bus, world: World, hard_rules: list[HardRule]
) -> tuple[list[tuple[str, ...]], dict[str, float]]:
    """Shared core: every station subset that satisfies all plan-level hard
    rules, filtered down to those with the *fewest* charges.

    Returns (candidate_plans, dist_of) where candidate_plans are tuples of
    station ids and dist_of maps station id -> distance-from-origin.
    """
    route = world.route
    stations = route.stations_in_travel_order(bus.origin)  # [(id, dist), ...]
    total = route.total_km
    dist_of = {sid: d for sid, d in stations}

    feasible: list[tuple[str, ...]] = []
    for r in range(0, len(stations) + 1):
        for subset in combinations(stations, r):
            dists = [0.0] + [d for _, d in subset] + [total]
            if all(rule.plan_ok(bus, dists, world) for rule in hard_rules):
                feasible.append(tuple(sid for sid, _ in subset))

    if not feasible:
        raise ValueError(
            f"No range-feasible charging plan exists for {bus.id}: the longest "
            f"gap between stations exceeds the bus range "
            f"({bus.range_km if bus.range_km is not None else world.battery.range_km:.0f} km)."
        )

    fewest = min(len(p) for p in feasible)
    min_charge = [p for p in feasible if len(p) == fewest]
    return min_charge, dist_of


def central_planner(bus: Bus, world: World, hard_rules: list[HardRule]) -> list[str]:
    """Fewest charges; tie-break toward the most central stations.

    Centrality is the total distance of the chosen stations from the route
    midpoint — derived from geometry, never hard-coded to specific station
    names, so it keeps working if distances change or stations are added.
    """
    plans, dist_of = _feasible_min_charge_plans(bus, world, hard_rules)
    midpoint = world.route.total_km / 2.0

    def centrality(plan: tuple[str, ...]) -> float:
        return sum(abs(dist_of[s] - midpoint) for s in plan)

    plans.sort(key=lambda p: (centrality(p), tuple(dist_of[s] for s in p)))
    best = plans[0]
    return sorted(best, key=lambda s: dist_of[s])  # travel order


class BalancedPlanner:
    """Fewest charges; tie-break toward the LEAST-loaded stations so far.

    Stateful by design: it remembers how many buses it has already routed
    through each station, and prefers plans that lean on under-used stations.
    This spreads load across all chargers instead of piling everyone onto the
    central two. One instance should serve one scheduling run.

    Implemented as a class (not a bare function) precisely because it needs that
    per-run memory; the engine treats it as the same `plan(bus, world, rules)`
    callable as central_planner, so nothing else changes.
    """

    def __init__(self) -> None:
        self._load: Counter[str] = Counter()

    def __call__(
        self, bus: Bus, world: World, hard_rules: list[HardRule]
    ) -> list[str]:
        plans, dist_of = _feasible_min_charge_plans(bus, world, hard_rules)

        def load_of(plan: tuple[str, ...]) -> int:
            return sum(self._load[s] for s in plan)

        # least cumulative load first; deterministic tie-break by station ids
        plans.sort(key=lambda p: (load_of(p), p))
        best = plans[0]
        for s in best:
            self._load[s] += 1
        return sorted(best, key=lambda s: dist_of[s])  # travel order


# Backwards-compatible default name. Existing imports of `choose_plan` keep
# working; it is simply the central strategy.
choose_plan = central_planner
