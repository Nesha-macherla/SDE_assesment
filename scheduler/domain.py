"""Domain model.

Everything the scheduler reasons about is described here as plain data. The key
design decision: the *world* (route geometry, stations, battery physics) is
data, not code. Direction is just a traversal of the route, not an enum of two
hard-coded cases. Operators are free strings. This is what lets the world grow
(new stations, new operators, new routes, more chargers, different distances)
without touching the engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# --------------------------------------------------------------------------- #
# Static world description (comes straight from a scenario file)
# --------------------------------------------------------------------------- #

@dataclass
class Route:
    """An ordered chain of nodes connected by segments.

    `nodes[0]` and `nodes[-1]` are the endpoints (origins/destinations). The
    interior nodes are the charging stations. Adding a station or changing a
    distance is purely a matter of editing these two lists in the data file.
    """
    nodes: list[str]
    segments_km: list[float]

    def __post_init__(self) -> None:
        if len(self.segments_km) != len(self.nodes) - 1:
            raise ValueError("segments_km must have len(nodes) - 1 entries")
        # cumulative distance from nodes[0]
        self._cum: list[float] = [0.0]
        for s in self.segments_km:
            self._cum.append(self._cum[-1] + s)

    @property
    def total_km(self) -> float:
        return self._cum[-1]

    @property
    def endpoints(self) -> tuple[str, str]:
        return self.nodes[0], self.nodes[-1]

    @property
    def station_ids(self) -> list[str]:
        """Interior nodes are the schedulable charging stations."""
        return self.nodes[1:-1]

    def distance_from_origin(self, node: str, origin: str) -> float:
        """Distance of `node` measured from `origin` (either endpoint)."""
        i = self.nodes.index(node)
        if origin == self.nodes[0]:
            return self._cum[i]
        if origin == self.nodes[-1]:
            return self.total_km - self._cum[i]
        raise ValueError(f"{origin!r} is not an endpoint of the route")

    def stations_in_travel_order(self, origin: str) -> list[tuple[str, float]]:
        """(station_id, distance_from_origin) ordered the way a bus meets them."""
        out = [(s, self.distance_from_origin(s, origin)) for s in self.station_ids]
        out.sort(key=lambda t: t[1])
        return out


@dataclass
class Station:
    """A physical charging location.

    `chargers` is a scalar count today. Doubling capacity is a one-number data
    edit. (If chargers ever differ in speed, this becomes a list of charger
    objects — see ARCHITECTURE.md; nothing in the engine assumes the count is 1.)
    """
    id: str
    chargers: int = 1


@dataclass
class Battery:
    range_km: float
    charge_minutes: float


@dataclass
class World:
    route: Route
    stations: dict[str, Station]
    battery: Battery
    speed_kmph: float

    def travel_minutes(self, km: float) -> float:
        return km / self.speed_kmph * 60.0


# --------------------------------------------------------------------------- #
# The fleet
# --------------------------------------------------------------------------- #

@dataclass
class Bus:
    id: str
    operator: str
    origin: str          # endpoint the bus departs from
    destination: str     # endpoint the bus arrives at
    departure_min: int   # minutes since midnight
    # Optional per-bus overrides / future fields. They default to None and the
    # engine falls back to world-level values, so adding them needs no migration.
    range_km: Optional[float] = None
    priority: int = 0
    extra: dict = field(default_factory=dict)


@dataclass
class Scenario:
    name: str
    description: str
    world: World
    weights: dict[str, float]
    buses: list[Bus]


# --------------------------------------------------------------------------- #
# Scheduler output
# --------------------------------------------------------------------------- #

@dataclass
class ChargeRecord:
    station: str
    arrival_min: float       # when the bus reached the station
    charge_start_min: float  # when it actually got a charger
    charge_end_min: float    # start + charge time
    wait_min: float          # charge_start - arrival
    depart_min: float        # == charge_end


@dataclass
class BusResult:
    bus_id: str
    operator: str
    origin: str
    destination: str
    departure_min: int
    plan: list[str]                 # stations chosen, in travel order
    charges: list[ChargeRecord]
    arrival_min: float              # final arrival at destination
    total_wait_min: float
    total_trip_min: float
