"""Scenario loading.

A scenario file is the data structure. This module is the only place that knows
the on-disk JSON shape, so the format can evolve here without rippling outward.
Unknown bus fields are preserved in `extra` rather than rejected, so adding a
field to the data never breaks the loader.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config
from .domain import Battery, Bus, Route, Scenario, Station, World


def _parse_hhmm(value) -> int:
    if isinstance(value, int):
        return value
    h, m = str(value).split(":")
    return int(h) * 60 + int(m)


def load_scenario(path: str | Path) -> Scenario:
    data = json.loads(Path(path).read_text())

    w = data["world"]
    route = Route(nodes=w["route"]["nodes"], segments_km=w["route"]["segments_km"])

    stations = {
        sid: Station(id=sid, chargers=int(spec.get("chargers", 1)))
        for sid, spec in w["stations"].items()
    }

    bat = w.get("battery", {})
    battery = Battery(
        range_km=float(bat.get("range_km", config.DEFAULT_RANGE_KM)),
        charge_minutes=float(bat.get("charge_minutes", config.DEFAULT_CHARGE_MINUTES)),
    )

    world = World(
        route=route,
        stations=stations,
        battery=battery,
        speed_kmph=float(w.get("speed_kmph", config.DEFAULT_SPEED_KMPH)),
    )

    weights = dict(config.DEFAULT_WEIGHTS)
    weights.update(data.get("weights", {}))

    known = {"id", "operator", "direction", "origin", "destination",
             "departure", "departure_min", "range_km", "priority"}
    buses = []
    for b in data["buses"]:
        if "direction" in b:                       # "Origin->Destination"
            origin, destination = [x.strip() for x in b["direction"].split("->")]
        else:
            origin, destination = b["origin"], b["destination"]
        dep = b["departure_min"] if "departure_min" in b else _parse_hhmm(b["departure"])
        buses.append(Bus(
            id=b["id"], operator=b["operator"],
            origin=origin, destination=destination, departure_min=dep,
            range_km=b.get("range_km"), priority=int(b.get("priority", 0)),
            extra={k: v for k, v in b.items() if k not in known},
        ))

    return Scenario(
        name=data.get("name", Path(path).stem),
        description=data.get("description", ""),
        world=world, weights=weights, buses=buses,
    )


def list_scenarios(folder: str | Path) -> list[Path]:
    return sorted(Path(folder).glob("*.json"))
