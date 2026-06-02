"""Global fallback defaults.

These are ONLY used when a scenario file does not specify a value. Per-scenario
data always wins. Keeping them here means there is exactly one obvious place to
look for "what happens if the data is silent".
"""

DEFAULT_SPEED_KMPH = 60.0          # 60 km/h => a 100 km segment takes 100 minutes
DEFAULT_RANGE_KM = 240.0
DEFAULT_CHARGE_MINUTES = 25.0

# Soft-rule weights. Any soft rule looks up its own key here (default 1.0 if
# missing), so adding a new weighted objective never requires editing the engine.
DEFAULT_WEIGHTS = {
    "individual": 1.0,   # no single bus should wait too long
    "operator": 1.0,     # each operator's fleet should run smoothly as a group
    "overall": 1.0,      # total time across the network should be low
}
