# Workflow step "plan" (script.run, PYTHON_3_13). Input: --t0 and --closed, the alert's open and close times in epoch ms,
# and --entity / --guid, the alerting entity, which fill __ENTITY_NAME__ and __ENTITY_GUID__ in the check queries.
# Output: the incident window and the same clock-time window a week earlier, in the configured time zone, and every
# check's NRQL for both windows (one source for the queries and the Diagnostics).
# script.run allows only json, datetime, dateutil, re, math and argparse: there is no zoneinfo, and strftime imports
# 'time', which is blocked. So build.py writes the zone's UTC offsets into CONFIG and dates are formatted by hand.
import argparse, json, datetime as dt

C = json.loads(__CONFIG__)
p = argparse.ArgumentParser()
p.add_argument("--t0", type=int, required=True)
p.add_argument("--closed", type=int, default=0)
p.add_argument("--entity", default="")
p.add_argument("--guid", default="")
a = p.parse_args()

def local(ms):
    s, off = ms // 1000, 0
    for at, o in C["offsets"]:   # [utc epoch s from which the offset applies, offset in s], ascending
        if s < at:
            break
        off = o
    return dt.datetime(1970, 1, 1) + dt.timedelta(seconds=s + off)

DAYS, MONTHS = "Mon Tue Wed Thu Fri Sat Sun".split(), "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
hm = lambda d: f"{d.hour:02d}:{d.minute:02d}"
day = lambda d: f"{DAYS[d.weekday()]} {d.day:02d} {MONTHS[d.month - 1]} {d.year}"
clause = lambda s, e: f"SINCE '{s.isoformat(' ')}' UNTIL '{e.isoformat(' ')}' WITH TIMEZONE '{C['timezone']}'"

t0 = local(a.t0).replace(second=0, microsecond=0)
W = C["window"]
# same wall-clock window 7 days earlier, so a clock change in between doesn't shift the baseline
wins = [(t0 - dt.timedelta(days=k, minutes=W["before_min"]), t0 - dt.timedelta(days=k) + dt.timedelta(minutes=W["after_min"])) for k in (0, 7)]
lit = lambda s: s.replace("\\", "\\\\").replace("'", "\\'")   # NRQL string literal content
base = {c["key"]: c["nrql"].replace("__ENTITY_NAME__", lit(a.entity)).replace("__ENTITY_GUID__", lit(a.guid)) for c in C["checks"]}
q = {f"{k}_{i}": f"{v} {clause(s, e)}" for k, v in base.items() for i, (s, e) in enumerate(wins)}
print(json.dumps({"t0_local": f"{day(t0)} {hm(t0)}", "window": f"{hm(wins[0][0])}-{hm(wins[0][1])}",
                  "labels": [f"{day(s)} {hm(s)}-{hm(e)}" for s, e in wins], "clauses": [clause(s, e) for s, e in wins],
                  "opened": hm(t0), "closed": hm(local(a.closed)) if a.closed else "still open", "entity": a.entity, "base": base, "q": q}))
