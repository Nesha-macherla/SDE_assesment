# Architecture

## 1. The approach: a priority-dispatch discrete-event simulation over a pluggable rule engine

The scheduler models the literal real-world decision: *a charger just became
free — of the buses waiting for it, who goes next?* Buses move along the route
generating **arrival events** at the stations on their plan; each charge
generates a **free event** when it ends. Events are processed in time order. The
moment a charger is free with buses waiting, a **weighted priority policy**
picks the winner. **Hard rules** can veto a plan or an individual assignment.

```
        choose plan (which stations)          decide order (who first)
Bus ──► planner(bus, world, rules) ──► plan ──► engine event loop ──► timeline
              ▲   (injected: central                 │  ▲
              │    or balanced)                       │  │
        hard rules: plan_ok            hard rules: assignment_ok
                                       soft rules: weighted urgency  ← weights (data)
```

Both the planner *and* the soft-rule policy are injected into the engine
(`Scheduler(planner=..., soft_rules=...)`), so the two flexible decisions —
which stations, and who goes first — are each swappable without touching the
event loop.

### Why this is the right fit

* **Adding a rule is genuinely small.** A hard rule is a yes/no predicate; a soft
  rule is one `urgency()` method. The engine iterates over registry lists and
  never names a concrete rule, so new rules slot in without touching it. (Proven
  in `scripts/selftest.py`, which adds a priority rule at runtime.)
* **Weights are one obvious value in the data.** The dispatch score is
  `Σ weight[rule.weight_key] · rule.urgency(...)`. Reweighting or adding a weight
  dimension is a data edit, never a code edit.
* **It scales gracefully.** Complexity is `O(E log E)` in the number of charge
  events. More buses, stations, operators, or routes are more events — no
  structural change. 20 buses solve instantly; tens of thousands still would.
* **It's explainable and defensible.** Every bus's timeline is traceable to a
  sequence of "charger freed → this bus had the highest score" decisions. There
  is no opaque step to hand-wave in the interview, and "different weights →
  different schedules" is directly inspectable in the per-station view.
* **It's deterministic.** Same data + weights ⇒ same schedule (ties broken by
  arrival time then bus id), so results are reproducible and reviewable.

### Alternatives considered (and why not — for now)

* **MILP / CP-SAT (e.g. OR-Tools).** Genuinely optimal and "add a constraint"
  is clean. But: weights must be scaled to integers; the output is a solver
  artifact that's harder to explain bus-by-bus; and live-extending a constraint
  model under interview pressure is riskier. Optimality wasn't asked for —
  "sensible, defensible" was. **The dispatch core is a strategy boundary**: if
  optimality ever matters, swap the engine's decision step for a solver while
  keeping the same data model and rule registries.
* **Pure greedy / FIFO.** Simple, and competitive on raw wait time — but it
  offers no place to express the operator-fairness or makespan objectives, let
  alone tune them, so it fails the tunability requirement outright. It ships as
  a baseline (`fifo_soft_rules()`) precisely so this trade-off is measurable;
  see §3a.

The chosen design sits exactly where the spec puts the emphasis: explainable,
tunable, and cheap to extend.

---

## 2. Data-structure design

**Principle: the *world* is data, not code.** Direction is a traversal of the
route, not a two-case enum. Operators are free strings. Station capacity is a
number. Battery physics are fields. This is what makes the change list in §3
mostly "data only".

A scenario file is the data structure (`scenarios/scenario_1.json`):

```json
{
  "name": "Scenario 1 — Even spacing",
  "description": "...",
  "world": {
    "speed_kmph": 60,
    "route": { "nodes": ["Bengaluru","A","B","C","D","Kochi"],
               "segments_km": [100,120,100,120,100] },
    "stations": { "A": {"chargers": 1}, "B": {"chargers": 1},
                  "C": {"chargers": 1}, "D": {"chargers": 1} },
    "battery": { "range_km": 240, "charge_minutes": 25, "charge_to": "full" }
  },
  "weights": { "individual": 1.0, "operator": 1.0, "overall": 1.0 },
  "buses": [
    { "id": "bus-BK-01", "operator": "kpn",
      "direction": "Bengaluru->Kochi", "departure": "19:00" }
  ]
}
```

Design choices and the reasoning:

| Field | Shape | Why this shape |
|---|---|---|
| `route.nodes` + `segments_km` | parallel lists | Inserting a station or changing a distance is a list edit; cumulative distances are derived, never stored. |
| `stations` | `{id: {chargers: n}}` | Capacity is per-station data. A nested object (not a bare int) leaves room for `chargers` to become a list of typed chargers later without reshaping the file. |
| `direction` | `"Origin->Destination"` | Generalises to any endpoints and any number of routes; the engine computes distance-from-origin from the route, so reverse travel is free, not special-cased. |
| `operator` | free string | New operator = new string. No enum, no migration. |
| `battery` | object on `world` | Range/charge are world physics today; a bus may override `range_km` per-bus tomorrow (field already exists, defaults to world). |
| `weights` | named map | Soft rules read by key with a 1.0 default, so adding a weight dimension never breaks old files. |
| bus `priority`, `extra` | optional | Unknown fields are preserved in `extra` by the loader, so the data can grow ahead of the code. |

**Output** is just as deliberate: `BusResult` carries the chosen `plan`, a list
of `ChargeRecord`s (`arrival`, `wait`, `charge_start/end`, `depart` per stop),
final `arrival_min`, `total_wait_min`, and `total_trip_min` — everything the
per-bus timetable and per-station views need, with no recomputation in the UI.

---

## 3. Anticipated changes — handled without code changes

This is the design's core claim: *if something reasonable about this world
changes tomorrow, the chance the engine code breaks is near zero.* Each row
below was designed for up front.

| # | Change someone might ask for | How it's absorbed | Code change? |
|---|---|---|---|
| 1 | Double the chargers at a station | `stations.B.chargers = 2` | **None** (data) |
| 2 | Add a 5th station / remove one | add node + segment + station entry | **None** (data) |
| 3 | Change a segment distance | edit `segments_km`; planner re-derives feasible plans | **None** (data) |
| 4 | Different battery range | `battery.range_km`; or per-bus `range_km` override | **None** (data) |
| 5 | Per-bus range (e.g. older buses) | bus `range_km` field already exists | **None** (data) |
| 6 | New operator (4th, 5th…) | operator string in the bus rows | **None** (data) |
| 7 | More buses / larger fleet | add bus rows; engine is `O(E log E)` | **None** (data) |
| 8 | Different/extra weights | `weights` map; rules read by key, default 1.0 | **None** (data) |
| 9 | Priority buses | bus `priority` field + a `PriorityBusRule` soft rule | new rule class |
| 10 | Time-of-day electricity cost | a soft rule reading a price table keyed by `now_min` | new rule class |
| 11 | Station maintenance / downtime | `StationDowntimeRule.assignment_ok` (ships as example) | new rule class |
| 12 | Driver shift windows / bus deadlines | a hard rule on `assignment_ok`/`plan_ok` | new rule class |
| 13 | Cap how long any operator can hog a charger | already expressible via the operator soft rule; or a hard rule | data / new rule |
| 14 | Multiple routes sharing stations | stations are keyed globally; scenario lists routes, buses reference a route id; the shared resource key is the station id | small loader/route extension, **engine untouched** |
| 15 | Fast vs slow chargers at one station | `chargers` becomes a list of typed chargers with rates; charge time becomes `charge_time(charger, from, to)` | localized to engine's charge step, **rules/data model intact** |
| 16 | Partial charging (not always to full) | charge model is a single function point; today it returns the fixed 25 min | localized function swap |
| 17 | Variable speed / per-segment traffic | `speed_kmph` on world today; per-segment travel time is the natural extension | data / small `travel_minutes` change |
| 18 | A different fairness/objective entirely | reorder or replace soft rules in the registry | new rule class |
| 19 | Need globally optimal schedules | swap the engine's decision step for a CP/MILP solver behind the same interface | engine strategy swap, **data/rules intact** |
| 20 | Change *how stations are chosen* (concentrate vs spread load) | the planner is a callable injected via `Scheduler(planner=...)`; two strategies ship (`central_planner`, `BalancedPlanner`) | swap one argument, **engine untouched** |
| 21 | Sanity-check the policy against a naive baseline | a `FifoRule` ships; run `Scheduler(soft_rules=fifo_soft_rules())` to compare | swap one argument |
| 22 | A bus whose range covers the whole trip (no charge needed) | planner returns an empty plan; engine finishes the bus directly | **None** (handled) |
| 23 | Infeasible input (range smaller than the longest gap) | planner raises a clear `ValueError` naming the bus and the gap | **None** (clear error) |
| 24 | A station configured with zero chargers | engine detects stranded buses and raises a clear `ValueError` | **None** (clear error) |

Rows 1–8 are pure data. Rows 9–13, 18 are "write one small class". Rows
14–17, 19 touch one localized seam, never a rewrite. Rows 20–21 are a one-
argument swap at the call site (the planner and the dispatch policy are both
injected dependencies, not hard-wired). Rows 22–24 are robustness the engine
handles or reports cleanly rather than crashing.

### Mapping to the three requirements you said you care about most

| Requirement | Where it's satisfied |
|---|---|
| **Changing a weight is one obvious value in one obvious place** | A weight appears exactly once in all scheduling logic: `engine.py`, `weights.get(rule.weight_key, 1.0) * rule.urgency(...)`. No weight is ever written as a literal in the engine. Live values live in the scenario JSON `weights` map; fallbacks live in `config.py`. |
| **Adding a rule must not require rewriting the engine** | `engine.py` names *no* concrete rule. It only iterates the base-class registries (`self.hard_rules`, `self.soft_rules`) and calls `plan_ok` / `assignment_ok` / `urgency` polymorphically. A new rule is one class + one append to a registry list. `scripts/selftest.py` adds a `PriorityBusRule` at runtime to prove it. |
| **Growing the world must not need a rewrite** | No station name, operator name, or fleet-size constant appears anywhere in `engine.py`, `planner.py`, or `rules.py`. Direction is `(origin, destination)`, not a two-case enum — distance is measured from the origin, so reverse travel is free. More buses/stations/operators are data rows; complexity is `O(E log E)` in charge events. |

---

## 3a. Comparing the policy against a naive baseline (honest result)

A `FifoRule` (first-come-first-served) ships so the weighted policy can be
checked against a naive baseline: `Scheduler(soft_rules=fifo_soft_rules())`.

**Honest finding:** on *raw wait time*, FIFO is competitive with — and on some
scenarios marginally better than — the weighted rules. That is expected and not
a defect: minimising individual wait is not what the weighted policy optimises
for. The weighted rules trade a little individual wait for **operator fairness**
and **makespan** control, which FIFO cannot express at all. The difference is
visible in Scenario 4: raising the `operator` weight breaks up the dominant
operator's block at the charger, something FIFO has no mechanism to do. The
baseline exists precisely so this trade-off is measurable rather than asserted.

---

## 4. How to change a weight

One value in the scenario file:

```json
"weights": { "individual": 1.0, "operator": 2.0, "overall": 1.0 }
```

At dispatch the engine computes, for each waiting bus:

```python
score = sum(weights.get(rule.weight_key, 1.0) * rule.urgency(candidate, ctx)
            for rule in self.soft_rules)
```

So a weight of `0.0` switches a concern off; `2.0` doubles its pull. No code
path references a weight by literal. Defaults (used only when data is silent)
sit in `scheduler/config.py`.

---

## 5. How to add a new rule

**Soft rule** (a weighted preference). One class, append to the registry:

```python
class PriorityBusRule(SoftRule):
    weight_key = "priority"            # reads weights["priority"], default 1.0
    def urgency(self, c, ctx):
        return c.priority * 1000.0     # flagged buses jump the queue

def default_soft_rules():
    return [IndividualWaitRule(), OperatorFairnessRule(),
            OverallMakespanRule(), PriorityBusRule()]
```

**Hard rule** (a constraint). Implement either hook:

```python
class StationDowntimeRule(HardRule):
    def __init__(self, windows): self.windows = windows
    def assignment_ok(self, candidate, world):
        return not any(s <= candidate.now_min < e
                       for s, e in self.windows.get(candidate.station, []))
```

The engine consults `default_hard_rules()` for plan feasibility and before every
charge start, and `default_soft_rules()` for ordering. It has no knowledge of
any specific rule — which is the whole point.

---

## 6. Assumptions

1. **Speed 60 km/h ⇒ 1 km = 1 min.** Times are minutes since midnight; post-
   midnight arrivals show `(+1d)`.
2. **Charging is always to full and exactly 25 minutes** (per spec). Modelled as
   a single function so partial/variable charging is a localized change.
3. **Two plan-selection strategies ship, both "fewest charges" first.** The
   *central* planner tie-breaks toward central stations, routing both directions
   through B and C — deliberately, because that is where the scenarios create
   contention, which makes the per-station ordering view meaningful and stress-
   tests the dispatcher. The *balanced* planner tie-breaks toward the least-
   loaded stations, spilling into the otherwise-idle A and D; on the worst-case
   Scenario 5 this cuts total wait ~4030 → ~360 min and worst single-bus wait
   278 → 52 min. The planner is an injected callable (`Scheduler(planner=...)`),
   so this is a one-argument swap, not an engine edit. The balanced planner is
   the operationally sensible default once throughput matters; central is kept
   because it is the honest way to *demonstrate* contention.
4. **Non-clairvoyant dispatch.** When a charger frees, the best-scoring bus
   *currently waiting* is served; a charger is not held idle for a better bus
   that hasn't arrived. A look-ahead variant is a clean extension at the same
   seam.
5. **One charger per station ⇒ unavoidable queues.** With 20 buses and 25-min
   charges, arrivals outpace a single charger during the rush, so waits are
   large by construction. This is a real property of an undersized station, not
   a scheduling error; raising `chargers` in the data removes it.
6. **Soft-rule urgencies are expressed in ~minutes** so the default weights of
   1.0 are genuinely comparable across the three concerns.
7. **Operator fairness = anti-hogging.** An operator's urgency is its service
   deficit vs the busiest operator, so raising the operator weight lets
   under-served fleets cut ahead. This is the interpretation that makes "fleet
   runs smoothly as a group" produce a visibly different, defensible schedule
   (Scenario 4). The opposite reading (protect whoever waited most) is a
   one-line change to the same rule.
