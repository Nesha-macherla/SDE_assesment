"""The rule system — this is the heart of the "add a rule without rewriting"
requirement.

There are two kinds of rule, and the engine knows nothing about any specific
one. It just iterates over two registries:

* HardRule  -> a constraint that MUST hold. The engine asks each hard rule
               two yes/no questions:
                 - plan_ok():       may this bus use this sequence of stations?
                 - assignment_ok(): may this bus start charging here, now?
               If any hard rule says no, the action is forbidden.

* SoftRule  -> a weighted preference used to decide *who charges first* when
               several buses contend for one charger. Each soft rule returns an
               "urgency" (higher = more deserving to go now) and declares which
               weight key it reads. The dispatch score is
                   sum( weight[rule.weight_key] * rule.urgency(...) )
               and the highest-scoring waiting bus is served next.

Adding a rule = writing one small class and appending it to a registry list.
The engine does not change. Weights live in the scenario data, not here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


# --------------------------------------------------------------------------- #
# Context objects passed to rules
# --------------------------------------------------------------------------- #

@dataclass
class DispatchCandidate:
    """A snapshot of one waiting bus at the instant a charger frees up."""
    bus_id: str
    operator: str
    station: str
    now_min: float
    arrival_min: float                  # when this bus reached the station
    accumulated_wait_before_min: float  # wait built up at earlier stations
    remaining_km: float                 # distance still to travel to destination
    priority: int

    @property
    def wait_so_far_min(self) -> float:
        return self.now_min - self.arrival_min

    @property
    def total_wait_if_served_now_min(self) -> float:
        return self.accumulated_wait_before_min + self.wait_so_far_min


class DispatchContext(Protocol):
    """Read-only view of aggregate state the engine exposes to soft rules."""
    speed_kmph: float
    charge_minutes: float
    def operator_avg_wait_min(self, operator: str) -> float: ...
    def operator_charges_done(self, operator: str) -> int: ...
    def operator_service_deficit_min(self, operator: str) -> float:
        """How far behind the busiest operator this one is, in charger-minutes."""
        ...


# --------------------------------------------------------------------------- #
# Hard rules
# --------------------------------------------------------------------------- #

class HardRule:
    name = "hard-rule"

    def plan_ok(self, bus, station_distances: list[float], world) -> bool:
        """station_distances: [0, d1, d2, ..., total] for the proposed plan."""
        return True

    def assignment_ok(self, candidate: DispatchCandidate, world) -> bool:
        return True


class RangeRule(HardRule):
    """A bus may never travel more than its range between two consecutive
    charges (origin->first and last->destination included)."""
    name = "range"

    def plan_ok(self, bus, station_distances, world) -> bool:
        rng = bus.range_km if bus.range_km is not None else world.battery.range_km
        return all(
            station_distances[i + 1] - station_distances[i] <= rng + 1e-9
            for i in range(len(station_distances) - 1)
        )


# Example of how a *time-based* hard rule would slot in with zero engine
# changes. Not active by default; shown to make the extension point concrete.
class StationDowntimeRule(HardRule):
    """Forbid starting a charge while a station is closed for maintenance."""
    name = "station-downtime"

    def __init__(self, windows: dict[str, list[tuple[float, float]]]):
        # {station_id: [(start_min, end_min), ...]}
        self.windows = windows

    def assignment_ok(self, candidate, world) -> bool:
        for start, end in self.windows.get(candidate.station, []):
            if start <= candidate.now_min < end:
                return False
        return True


# --------------------------------------------------------------------------- #
# Soft rules (weighted objectives)
# --------------------------------------------------------------------------- #

class SoftRule:
    weight_key = "unnamed"

    def urgency(self, c: DispatchCandidate, ctx: DispatchContext) -> float:
        """Higher means 'serve this bus sooner'. Returned in ~minutes so the
        three default weights of 1.0 are genuinely comparable."""
        raise NotImplementedError


class IndividualWaitRule(SoftRule):
    """Soft rule #1 — no single bus should wait too long.

    Urgency grows with how long this bus has already waited (across all
    stations). Equivalent to longest-wait-first, which bounds worst-case
    individual delay.
    """
    weight_key = "individual"

    def urgency(self, c, ctx) -> float:
        return c.total_wait_if_served_now_min


class OperatorFairnessRule(SoftRule):
    """Soft rule #2 — each operator's fleet should run smoothly as a group.

    Urgency is the operator's *service deficit*: how far behind the busiest
    operator it is (in charger-minutes). When one operator dominates a queue,
    raising this weight lets the under-served operators cut ahead, so no single
    fleet monopolises a charger. Turning the weight up (Scenario 4) breaks up
    the dominant operator's block — a visible, defensible change.
    """
    weight_key = "operator"

    def urgency(self, c, ctx) -> float:
        return ctx.operator_service_deficit_min(c.operator)


class OverallMakespanRule(SoftRule):
    """Soft rule #3 — keep total network time low.

    Prioritise buses with the most travel still ahead of them so they don't
    become the stragglers that stretch the overall finish time.
    """
    weight_key = "overall"

    def urgency(self, c, ctx) -> float:
        return c.remaining_km / ctx.speed_kmph * 60.0


# --------------------------------------------------------------------------- #
# Registries — the engine consumes exactly these lists.
# To add a rule: implement it above and append it here. Nothing else changes.
# --------------------------------------------------------------------------- #

def default_hard_rules() -> list[HardRule]:
    return [RangeRule()]


def default_soft_rules() -> list[SoftRule]:
    return [IndividualWaitRule(), OperatorFairnessRule(), OverallMakespanRule()]


# --------------------------------------------------------------------------- #
# A naive baseline policy — for comparison, to show the weighted rules earn
# their keep. FIFO = serve whoever has waited longest, ignoring operator and
# network concerns. Swap it in with Scheduler(soft_rules=fifo_soft_rules()).
# --------------------------------------------------------------------------- #

class FifoRule(SoftRule):
    """First-come-first-served: the only thing that matters is who arrived
    earliest. Equivalent to a plain queue with no fairness or makespan tuning.
    """
    weight_key = "fifo"

    def urgency(self, c, ctx) -> float:
        # earlier arrival => higher urgency. Negate arrival time so the
        # earliest-arriving bus scores highest.
        return -c.arrival_min


def fifo_soft_rules() -> list[SoftRule]:
    return [FifoRule()]
