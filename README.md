# Bus Charging Scheduler

Electric buses run a fixed route Bengaluru → A → B → C → D → Kochi (both
directions) and share four single-charger stations (A, B, C, D). On a full
charge a bus can travel 240 km; charging always refills to full and takes 25
minutes. The scheduler decides, for every bus, **which stations it charges at**
and **the order in which buses use each charger**, then reports the full
timeline.

Single Python + Streamlit app. One repo, one process.

---

## Run it locally

```bash
git clone <this-repo>
cd bus-charging-scheduler
pip install -r requirements.txt
streamlit run app.py
```

The app opens on the scenario dropdown. Pick a scenario → see the input → see
the per-bus timetable and the per-station charging order.

Run the checks (range rule, one-charger rule, every-bus-charges-twice, plus live
demos of adding a rule and tuning a weight):

```bash
python scripts/selftest.py
```

Regenerate the five scenario data files from the spec tables:

```bash
python scripts/generate_scenarios.py
```

---

## Repo layout

```
app.py                      Streamlit UI (dropdown, input, per-bus, per-station)
requirements.txt
scheduler/
  config.py                 Default speed/range/charge/weights (one obvious place)
  domain.py                 Data model: Route, Station, Bus, World, Scenario, results
  rules.py                  HardRule + SoftRule base classes, concrete rules, registries
  planner.py                Which stations a bus charges at (pluggable strategy)
  engine.py                 Priority-dispatch discrete-event simulation
  loader.py                 Scenario JSON -> domain objects
scenarios/                  The five scenarios, encoded in our data format
scripts/
  generate_scenarios.py     Encodes the spec tables into scenarios/*.json
  selftest.py               Invariant checks + extensibility demos
ARCHITECTURE.md             Approach, data model, anticipated changes, examples
```

---

## How to change a weight

Weights live in the **scenario data file** — one value, one place.
`scenarios/scenario_4.json`:

```json
"weights": { "individual": 1.0, "operator": 2.0, "overall": 1.0 }
```

Change the number, reload. That's it. The engine reads weights by name at
dispatch time; nothing is hard-coded. (Project-wide fallbacks, used only when a
scenario is silent, are in `scheduler/config.py`.)

You can also tune weights live from the app: the **Weights** expander above the
tabs is pre-filled from the scenario and updates the schedule on the fly — handy
for watching the per-station order shift.

---

## How to add a new rule

Every rule is a small class the engine discovers through a registry. The engine
loop never mentions a specific rule, so you never touch it.

**A new soft rule (weighted preference)** — e.g. prioritise flagged priority
buses. Implement `urgency` (higher = serve sooner, returned in ~minutes so it's
comparable to the other terms) and declare which weight key it reads:

```python
# scheduler/rules.py
class PriorityBusRule(SoftRule):
    weight_key = "priority"                 # reads weights["priority"], default 1.0
    def urgency(self, c, ctx):
        return c.priority * 1000.0          # big boost for flagged buses

def default_soft_rules():
    return [IndividualWaitRule(), OperatorFairnessRule(),
            OverallMakespanRule(), PriorityBusRule()]   # <- add here
```

Set `"priority": N` on any bus in the data, optionally add a `"priority"` weight
to the scenario, and it works. (`scripts/selftest.py` adds exactly this rule at
runtime and shows the flagged bus's wait collapse — no engine edit.)

**A new hard rule (constraint)** — e.g. a station closed for maintenance.
Implement `plan_ok` (can a bus use this station sequence?) and/or
`assignment_ok` (can a bus start charging here, now?):

```python
class StationDowntimeRule(HardRule):
    def __init__(self, windows): self.windows = windows   # {station: [(start,end)]}
    def assignment_ok(self, candidate, world):
        return not any(s <= candidate.now_min < e
                       for s, e in self.windows.get(candidate.station, []))

def default_hard_rules():
    return [RangeRule(), StationDowntimeRule({"B": [(1200, 1320)]})]
```

(`StationDowntimeRule` already ships in `rules.py` as a worked example.)

---

## Assumptions

See the full list in `ARCHITECTURE.md`. The load-bearing ones:

* **Speed = 60 km/h** ⇒ 1 km = 1 minute. Times are minutes since midnight;
  arrivals after midnight show a `(+1d)` suffix.
* **Charging is always to full and exactly 25 minutes** (per spec).
* **Two plan-selection strategies ship**, both fewest-charge first. *Central*
  tie-breaks toward central stations (routes both directions through B and C —
  where the scenarios create contention; good for stress-testing the
  dispatcher). *Balanced* tie-breaks toward the least-loaded stations, spilling
  into the otherwise-idle A and D — on Scenario 5 this cuts total wait ~4030 →
  ~360 min. The planner is injected (`Scheduler(planner=...)`), so switching is
  a one-argument change; pick it live from the app's planner toggle.
* **Dispatch is non-clairvoyant**: when a charger frees, the best-scoring bus
  *currently waiting* is served; we don't hold a charger idle for a better bus
  arriving later.
* With one charger per station and 20 buses, queues are unavoidable (service
  time 25 min outpaces arrivals during the rush). The large waits are a real
  property of an undersized charger, not a bug — doubling `chargers` in the data
  shrinks them immediately.

## Picking stations vs. ordering buses — both are swappable

The two flexible decisions are independent, injected dependencies:

```python
from scheduler import Scheduler
from scheduler.planner import BalancedPlanner, central_planner
from scheduler.rules import fifo_soft_rules

Scheduler(planner=BalancedPlanner()).run(scenario)          # spread load
Scheduler(planner=central_planner).run(scenario)            # concentrate load
Scheduler(soft_rules=fifo_soft_rules()).run(scenario)       # naive FIFO baseline
```

The `FifoRule` baseline is there to check what the weighted rules buy you.
Honest result: on raw wait time FIFO is competitive — because the weighted rules
optimise for operator fairness and makespan, not minimal individual wait. The
difference shows in Scenario 4 (raise the `operator` weight and the dominant
operator's block at the charger breaks up; FIFO can't express that).
