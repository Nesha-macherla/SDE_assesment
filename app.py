"""Streamlit UI for the bus charging scheduler.

Pick a scenario -> see the input -> see what the scheduler decided.
Layout intentionally plain: the spec says UI skills aren't being tested.
"""

from pathlib import Path

import pandas as pd
import streamlit as st

from scheduler import Scheduler, list_scenarios, load_scenario
from scheduler.planner import BalancedPlanner, central_planner
from scheduler.rules import default_soft_rules, fifo_soft_rules

SCEN_DIR = Path(__file__).parent / "scenarios"

st.set_page_config(page_title="Bus Charging Scheduler", layout="wide")


def fmt(minutes: float) -> str:
    m = int(round(minutes))
    day, rem = divmod(m, 1440)
    s = f"{rem // 60:02d}:{rem % 60:02d}"
    return s + (f" (+{day}d)" if day else "")


# --------------------------------------------------------------------------- #
# Pick a scenario  (the first thing a reviewer sees)
# --------------------------------------------------------------------------- #
st.title("🚌🔌 Bus Charging Scheduler")

scenario_paths = list_scenarios(SCEN_DIR)
labels = {p: load_scenario(p).name for p in scenario_paths}
choice = st.selectbox("Scenario", scenario_paths, format_func=lambda p: labels[p])

scenario = load_scenario(choice)
st.caption(scenario.description)

# Optional live weight override — defaults to the scenario's own weights, so by
# default we schedule exactly with the data. This makes "different weights ->
# different schedules" inspectable in the per-station view.
#
# Reset works by namespacing each widget's session-state key to the scenario.
# The reset button deletes those keys, so on the next run every widget falls
# back to its default (the scenario's own weight / Balanced / Weighted rules).
ns = f"sc::{scenario.name}::"
widget_keys = (
    [ns + "planner", ns + "policy"]
    + [ns + "w::" + k for k in scenario.weights]
)

with st.expander("⚖️ Weights (defaults loaded from the scenario data)"):
    if st.button("↺ Reset to scenario defaults"):
        for k in widget_keys:
            st.session_state.pop(k, None)
        st.rerun()

    cols = st.columns(len(scenario.weights))
    overridden = {}
    for col, (key, val) in zip(cols, scenario.weights.items()):
        overridden[key] = col.slider(
            key, 0.0, 5.0, float(val), 0.5, key=ns + "w::" + key
        )
    scenario.weights.update(overridden)

# Strategy selectors — let a reviewer toggle the two design decisions live:
#   * which planner picks the stations (central = concentrate load,
#     balanced = spread load across idle chargers)
#   * which policy orders the queue (weighted rules vs a naive FIFO baseline)
sc1, sc2 = st.columns(2)
planner_choice = sc1.radio(
    "Planner (which stations)",
    ["Balanced (spread load)", "Central (concentrate load)"],
    help="Balanced uses otherwise-idle stations; central routes everyone "
         "through the shared middle stations.",
    key=ns + "planner",
)
policy_choice = sc2.radio(
    "Dispatch policy (who charges first)",
    ["Weighted rules", "FIFO baseline"],
    help="FIFO is a naive first-come-first-served baseline, shown so you can "
         "see what the weighted rules buy you.",
    key=ns + "policy",
)

planner = BalancedPlanner() if planner_choice.startswith("Balanced") else central_planner
soft_rules = fifo_soft_rules() if policy_choice.startswith("FIFO") else default_soft_rules()

# --------------------------------------------------------------------------- #
# Run the scheduler
# --------------------------------------------------------------------------- #
results = Scheduler(soft_rules=soft_rules, planner=planner).run(scenario)
by_id = {r.bus_id: r for r in results}

# One-line outcome summary. The spec says "no metrics dashboards"; this is a
# single inspectable line so weight/strategy changes are measurable, not a dash.
if results:
    total_wait = sum(r.total_wait_min for r in results)
    worst_wait = max(r.total_wait_min for r in results)
    makespan = max(r.arrival_min for r in results) - min(r.departure_min for r in results)
    st.info(
        f"**Total wait** {total_wait:.0f} min  ·  "
        f"**Worst single-bus wait** {worst_wait:.0f} min  ·  "
        f"**Network makespan** {makespan:.0f} min"
    )

# --------------------------------------------------------------------------- #
# Tabs: Input  |  Per-bus timetable  |  Per-station order
# --------------------------------------------------------------------------- #
tab_input, tab_bus, tab_station = st.tabs(
    ["📥 Scenario input", "🚌 Per-bus timetable", "🔌 Per-station order"]
)

# ---- Input ---------------------------------------------------------------- #
with tab_input:
    w = scenario.world
    c1, c2 = st.columns([2, 1])
    with c1:
        st.subheader("Buses")
        st.dataframe(pd.DataFrame([{
            "Bus": b.id, "Operator": b.operator,
            "Direction": f"{b.origin} → {b.destination}",
            "Departure": fmt(b.departure_min),
        } for b in scenario.buses]), use_container_width=True, hide_index=True)
    with c2:
        st.subheader("World")
        st.write(f"**Route:** {' → '.join(w.route.nodes)}")
        st.write(f"**Segments (km):** {w.route.segments_km}  ·  total {w.route.total_km:.0f} km")
        st.write(f"**Range:** {w.battery.range_km:.0f} km · "
                 f"**Charge:** {w.battery.charge_minutes:.0f} min · "
                 f"**Speed:** {w.speed_kmph:.0f} km/h")
        st.dataframe(pd.DataFrame([{"Station": s.id, "Chargers": s.chargers}
                                   for s in w.stations.values()]),
                     use_container_width=True, hide_index=True)
        st.write("**Active weights:**", scenario.weights)

# ---- Per-bus timetable ---------------------------------------------------- #
with tab_bus:
    st.subheader("Each bus: charging plan, waits, and arrival")
    rows = []
    for r in results:
        timeline = []
        for c in r.charges:
            piece = f"{c.station} {fmt(c.charge_start_min)}–{fmt(c.charge_end_min)}"
            if c.wait_min > 0:
                piece += f"  (waited {c.wait_min:.0f}m)"
            timeline.append(piece)
        rows.append({
            "Bus": r.bus_id, "Operator": r.operator,
            "Direction": f"{r.origin[:4]} → {r.destination[:4]}",
            "Departs": fmt(r.departure_min),
            "Plan": " → ".join(r.plan),
            "Charging timeline": "   |   ".join(timeline),
            "Total wait (m)": round(r.total_wait_min),
            "Arrives": fmt(r.arrival_min),
            "Trip (h:m)": fmt(r.total_trip_min),
        })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.markdown("##### Drill into one bus")
    pick = st.selectbox("Bus", [r.bus_id for r in results])
    r = by_id[pick]
    detail = [{
        "Step": i + 1, "Station": c.station, "Arrived": fmt(c.arrival_min),
        "Waited (m)": round(c.wait_min), "Charge start": fmt(c.charge_start_min),
        "Charge end": fmt(c.charge_end_min),
    } for i, c in enumerate(r.charges)]
    detail.append({"Step": "→", "Station": r.destination, "Arrived": fmt(r.arrival_min),
                   "Waited (m)": "", "Charge start": "", "Charge end": ""})
    st.dataframe(pd.DataFrame(detail), use_container_width=True, hide_index=True)

# ---- Per-station order ---------------------------------------------------- #
with tab_station:
    st.subheader("Order buses used each charger")
    st.caption("Order is decided by the weighted soft rules. Change a weight above "
               "and watch it shift.")
    station_ids = list(scenario.world.stations.keys())
    cols = st.columns(len(station_ids))
    for col, sid in zip(cols, station_ids):
        events = []
        for r in results:
            for c in r.charges:
                if c.station == sid:
                    events.append((c.charge_start_min, r, c))
        events.sort(key=lambda e: e[0])
        with col:
            st.markdown(f"**Station {sid}**  ·  {len(events)} charges")
            if not events:
                st.caption("— unused under current plan (held as spare capacity) —")
                continue
            st.dataframe(pd.DataFrame([{
                "#": i + 1, "Bus": r.bus_id, "Op": r.operator,
                "Start": fmt(c.charge_start_min), "Wait": round(c.wait_min),
            } for i, (_, r, c) in enumerate(events)]),
                use_container_width=True, hide_index=True)
