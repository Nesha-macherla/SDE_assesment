"""The scheduling engine.

Approach: a priority-dispatch discrete-event simulation.

Each bus generates "arrival" events as it reaches the stations on its plan.
Each charger generates a "free" event when a charge finishes. We process events
in time order. Whenever a charger is free and one or more buses are waiting, a
*weighted priority policy* (the soft-rule registry) decides which waiting bus is
served next. Hard rules can veto a plan or an individual assignment.

Why this approach (full rationale in ARCHITECTURE.md):
  * It mirrors the real decision — "a charger just freed, who's next?" — so the
    output is explainable bus-by-bus rather than emitted by an opaque solver.
  * Rules are pluggable objects; the loop never mentions a specific rule.
  * Weights are data the policy reads; reordering or reweighting needs no code.
  * It's deterministic and runs in ~O(events log events), so the world can grow.

It is a heuristic (greedy per-charger), not a global optimum — a deliberate
trade for transparency and live-extensibility. The dispatch core is itself a
swappable strategy if optimality ever matters.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass

from .domain import BusResult, ChargeRecord, Scenario, World
from .planner import central_planner
from .rules import (
    DispatchCandidate,
    HardRule,
    SoftRule,
    default_hard_rules,
    default_soft_rules,
)

# event kinds
_ARRIVE = 0
_FREE = 1


@dataclass
class _BusState:
    bus_id: str
    operator: str
    origin: str
    destination: str
    departure_min: int
    priority: int
    plan: list[str]
    plan_dists: list[float]   # distance-from-origin for each station in plan
    total_km: float
    idx: int = 0              # index of the next charge in `plan`
    accumulated_wait: float = 0.0
    arrival_min: float = 0.0  # arrival time at the currently pending station
    charges: list = None      # type: ignore

    def __post_init__(self):
        if self.charges is None:
            self.charges = []


class Scheduler:
    def __init__(
        self,
        hard_rules: list[HardRule] | None = None,
        soft_rules: list[SoftRule] | None = None,
        planner=None,
    ):
        self.hard_rules = hard_rules if hard_rules is not None else default_hard_rules()
        self.soft_rules = soft_rules if soft_rules is not None else default_soft_rules()
        # A planner is any callable: plan(bus, world, hard_rules) -> [station_id].
        # Defaults to the central strategy so existing behaviour is unchanged.
        self.planner = planner if planner is not None else central_planner

    # ---- soft-rule context exposed to rules ------------------------------- #
    class _Ctx:
        def __init__(self, speed_kmph, charge_minutes, op_total_wait, op_count):
            self.speed_kmph = speed_kmph
            self.charge_minutes = charge_minutes
            self._op_total_wait = op_total_wait
            self._op_count = op_count
            self._max_charges = max(op_count.values(), default=0)

        def operator_avg_wait_min(self, operator: str) -> float:
            n = self._op_count.get(operator, 0)
            return self._op_total_wait.get(operator, 0.0) / n if n else 0.0

        def operator_charges_done(self, operator: str) -> int:
            return self._op_count.get(operator, 0)

        def operator_service_deficit_min(self, operator: str) -> float:
            done = self._op_count.get(operator, 0)
            return (self._max_charges - done) * self.charge_minutes

    # ---- main entry ------------------------------------------------------- #
    def run(self, scenario: Scenario) -> list[BusResult]:
        world = scenario.world
        weights = scenario.weights

        # 1) choose each bus's charging plan
        states: dict[str, _BusState] = {}
        for bus in scenario.buses:
            plan = self.planner(bus, world, self.hard_rules)
            dists = [world.route.distance_from_origin(s, bus.origin) for s in plan]
            states[bus.id] = _BusState(
                bus_id=bus.id, operator=bus.operator, origin=bus.origin,
                destination=bus.destination, departure_min=bus.departure_min,
                priority=bus.priority, plan=plan, plan_dists=dists,
                total_km=world.route.total_km,
            )

        # 2) simulation state
        free_chargers = {sid: st.chargers for sid, st in world.stations.items()}
        waiting: dict[str, list[str]] = defaultdict(list)  # station -> [bus_id]
        op_total_wait: dict[str, float] = defaultdict(float)
        op_count: dict[str, int] = defaultdict(int)

        heap: list[tuple[float, int, int, str, str]] = []
        seq = 0

        def push(time, kind, bus_id, station):
            nonlocal seq
            heapq.heappush(heap, (time, kind, seq, bus_id, station))
            seq += 1

        results: dict[str, BusResult] = {}

        # seed: every bus's arrival at its first charging station.
        # A bus whose range covers the whole trip gets an empty plan — it never
        # charges, so we finish it straight away rather than indexing plan[0].
        for s in states.values():
            if not s.plan:
                arrival = s.departure_min + world.travel_minutes(s.total_km)
                results[s.bus_id] = BusResult(
                    bus_id=s.bus_id, operator=s.operator, origin=s.origin,
                    destination=s.destination, departure_min=s.departure_min,
                    plan=[], charges=[], arrival_min=arrival,
                    total_wait_min=0.0, total_trip_min=arrival - s.departure_min,
                )
                continue
            first = s.plan[0]
            arr = s.departure_min + world.travel_minutes(s.plan_dists[0])
            s.arrival_min = arr
            push(arr, _ARRIVE, s.bus_id, first)

        def finish(s: _BusState, depart_min: float):
            remaining = s.total_km - s.plan_dists[-1]
            arrival = depart_min + world.travel_minutes(remaining)
            results[s.bus_id] = BusResult(
                bus_id=s.bus_id, operator=s.operator, origin=s.origin,
                destination=s.destination, departure_min=s.departure_min,
                plan=list(s.plan), charges=list(s.charges), arrival_min=arrival,
                total_wait_min=s.accumulated_wait,
                total_trip_min=arrival - s.departure_min,
            )

        def try_assign(station: str, now: float):
            while free_chargers[station] > 0 and waiting[station]:
                ctx = self._Ctx(world.speed_kmph, world.battery.charge_minutes,
                                op_total_wait, op_count)
                # build candidates that pass all per-assignment hard rules
                candidates = []
                for bus_id in waiting[station]:
                    s = states[bus_id]
                    cand = DispatchCandidate(
                        bus_id=bus_id, operator=s.operator, station=station,
                        now_min=now, arrival_min=s.arrival_min,
                        accumulated_wait_before_min=s.accumulated_wait,
                        remaining_km=s.total_km - s.plan_dists[s.idx],
                        priority=s.priority,
                    )
                    if all(r.assignment_ok(cand, world) for r in self.hard_rules):
                        candidates.append(cand)
                if not candidates:
                    break  # all currently-waiting buses are blocked by a hard rule

                def score(c: DispatchCandidate) -> float:
                    return sum(
                        weights.get(r.weight_key, 1.0) * r.urgency(c, ctx)
                        for r in self.soft_rules
                    )

                # highest score wins; deterministic tie-break by arrival then id
                chosen = max(candidates, key=lambda c: (score(c), -c.arrival_min, _neg_id(c.bus_id)))
                s = states[chosen.bus_id]

                start = now
                wait = start - s.arrival_min
                end = start + world.battery.charge_minutes
                s.charges.append(ChargeRecord(
                    station=station, arrival_min=s.arrival_min,
                    charge_start_min=start, charge_end_min=end,
                    wait_min=wait, depart_min=end,
                ))
                s.accumulated_wait += wait
                op_total_wait[s.operator] += wait
                op_count[s.operator] += 1

                waiting[station].remove(chosen.bus_id)
                free_chargers[station] -= 1
                push(end, _FREE, chosen.bus_id, station)

                # schedule the bus's next step
                s.idx += 1
                if s.idx < len(s.plan):
                    leg = s.plan_dists[s.idx] - s.plan_dists[s.idx - 1]
                    nxt_arr = end + world.travel_minutes(leg)
                    s.arrival_min = nxt_arr
                    push(nxt_arr, _ARRIVE, s.bus_id, s.plan[s.idx])
                else:
                    finish(s, end)

        # 3) event loop — process all events sharing a timestamp together so
        #    simultaneous arrivals compete by priority, not by insertion order.
        while heap:
            t = heap[0][0]
            touched: set[str] = set()
            while heap and heap[0][0] == t:
                _, kind, _, bus_id, station = heapq.heappop(heap)
                if kind == _ARRIVE:
                    states[bus_id].arrival_min = t
                    waiting[station].append(bus_id)
                else:  # _FREE
                    free_chargers[station] += 1
                touched.add(station)
            for station in touched:
                try_assign(station, t)

        # A bus can only be missing from results if it was routed through a
        # station that never frees a charger (e.g. chargers: 0). Surface that as
        # a clear error rather than a bare KeyError on the line below.
        stranded = [b.id for b in scenario.buses if b.id not in results]
        if stranded:
            raise ValueError(
                "These buses never finished — they are waiting at a station with "
                f"no available charger (check `chargers` > 0 on their route): {stranded}"
            )
        return [results[b.id] for b in scenario.buses]


def _neg_id(bus_id: str) -> tuple:
    """Make smaller ids 'win' ties deterministically under max()."""
    return tuple(-ord(ch) for ch in bus_id)
