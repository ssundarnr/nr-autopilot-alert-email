"""Assess one alert before building a workflow for it: is the alert worth an Autopilot investigation, and is the
instrumentation behind it good enough? Reads only. Works for any entity type.
- Alert quality: worth it / pick another incident / tune the alert first / not worth it, from the condition's incidents in
  the last 30 days (or its age, if younger), its signal and whether the test entity has data a week before.
- Posture: five dimensions per entity (golden metrics, data inventory, relationships, change events, the alert's own
  signal), each good / sparse / missing, over the 24 h before the incident window (anchored on the alert, never on now).
Writes assessment.json (ratings, plus a proposed "posture" block and checks for workflow.json) and assessment.md (for
the user and the customer). Thresholds: DEFAULTS below, or --thresholds <file.json> to override some.
Usage: python3 -I assess.py --account <id> [--keychain <item>] [--tz <tz>] --condition-id <id> --issue <issueId>
                            [--entity <guid>] [--before-min 30] [--out <dir>]"""
import argparse, importlib.util, json, re, sys
from pathlib import Path

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("nr", Path(__file__).parent / "nr.py"); nr = importlib.util.module_from_spec(spec); spec.loader.exec_module(nr)

DEFAULTS = {"min_incidents": 3, "max_per_day": 10, "max_open_pct": 50, "min_median_windows": 2, "max_signal_loss_pct": 50,
            "good_minutes_pct": 90, "check_minutes_pct": 50, "linked_logs_pct": 10, "neighbours": 10, "other_entities": 2}
# event types that can carry an entity, by the attribute holding its GUID; "discovered" means: those with rows
EVENTS = {"entityGuid": ["Transaction", "TransactionError", "SystemSample", "ProcessSample", "NetworkSample", "StorageSample", "ContainerSample",
                         "K8sContainerSample", "K8sPodSample", "K8sNodeSample", "SyntheticCheck", "SyntheticRequest", "PageView", "PageAction",
                         "BrowserInteraction", "AjaxRequest", "JavaScriptError", "MobileSession", "MobileCrash", "MobileRequest", "AwsLambdaInvocation"],
          "entity.guid": ["Span", "Log"]}
INFRA = {"SystemSample", "ProcessSample", "NetworkSample", "StorageSample", "ContainerSample", "K8sContainerSample", "K8sPodSample", "K8sNodeSample"}
SERVICE_DOMAINS = {"APM", "EXT", "BROWSER", "MOBILE"}   # entities that serve requests: traces and logs in context apply
SKIP_TYPES = {"SERVICE_LEVEL", "WORKLOAD", "DASHBOARD", "ISSUE", "KEY_TRANSACTION"}
LOCAL_TAGS = ["k8s.namespaceName", "hostname", "host", "k8s.clusterName", "clusterName"]   # narrowest first
TEAM_TAGS = ["nr.team", "team", "Team", "owner"]
# logs often carry no entity GUID (Kubernetes and host log forwarders): attributes that can hold the entity's name instead
LOG_NAME_ATTRS = ["container_name", "k8s.container.name", "k8s.pod.name", "pod_name", "service.name", "appName", "hostname", "host.name", "entity.name"]

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--account", type=int, required=True); ap.add_argument("--keychain"); ap.add_argument("--tz", default="UTC")
ap.add_argument("--condition-id", required=True); ap.add_argument("--issue", required=True); ap.add_argument("--entity")
ap.add_argument("--before-min", type=int, default=30); ap.add_argument("--thresholds"); ap.add_argument("--out", default=".")
a = ap.parse_args()
TH = {**DEFAULTS, **(json.loads(Path(a.thresholds).read_text()) if a.thresholds else {})}
key, acc = nr.api_key(a.keychain), a.account
q = lambda s: nr.nrql(key, acc, s)
ng = lambda s, v=None: nr.data(nr.gql(key, s, v), "data", "actor")
lit = lambda s: str(s).replace("\\", "\\\\").replace("'", "\\'")
pct = lambda x, n: round(100 * x / n, 1) if n else 0.0

def first(r, k, default=None):
    v = (r[0] if r else {}).get(k, default)
    return next(iter(v.values()), default) if isinstance(v, dict) else v   # percentile() answers {"50": x}

# --- the alert, its condition and its entity ---
iss = q(f"SELECT latest(title) AS title, min(activateTime) AS opened, latest(entity.guids) AS guids, latest(entity.names) AS names FROM NrAiIssue "
        f"WHERE issueId = '{lit(a.issue)}' SINCE 30 days ago")
if not iss or not iss[0].get("opened"):
    sys.exit("Issue not found in the last 30 days")
iss = iss[0]
T0 = int(iss["opened"]); T1 = T0 - a.before_min * 60000; W24 = (T1 - 86400000, T1)   # the 24 h before the incident window
cond = ng("query($a: Int!, $id: ID!) { actor { account(id: $a) { alerts { nrqlCondition(id: $id) { id name createdAt nrql { query } "
          "signal { aggregationWindow aggregationMethod } expiration { expirationDuration openViolationOnExpiration } terms { operator threshold thresholdDuration priority } } } } } }",
          {"a": acc, "id": a.condition_id})["account"]["alerts"]["nrqlCondition"]
cq = cond["nrql"]["query"]

def parts(query):
    """A NRQL query as (select, from-and-where, facet attributes), without FACET/LIMIT/TIMESERIES/time clauses."""
    m = re.match(r"(?is)\s*SELECT\s+(.*?)\s+FROM\s+(.*)$", query)
    sel, rest = m.group(1), m.group(2)
    fm = re.search(r"(?is)\bFACET\s+(.*?)(?=\bLIMIT\b|\bTIMESERIES\b|\bSINCE\b|\bUNTIL\b|$)", rest)
    facets = [f.strip().strip("`") for f in fm.group(1).split(",")] if fm else []
    rest = re.split(r"(?i)\b(?:FACET|LIMIT|TIMESERIES|SINCE|UNTIL|COMPARE WITH|WITH TIMEZONE)\b", rest)[0].strip()
    return sel.strip(), rest, facets

def where(rest, c):
    m = re.search(r"(?i)\bWHERE\b", rest)
    return f"{rest[:m.start()]}WHERE ({c}) AND ({rest[m.end():].strip()})" if m else f"{rest} WHERE {c}"

def attr_of(sel):   # the attribute an aggregate reads, e.g. a dimensional metric's name
    m = re.search(r"`([^`]+)`", sel) or re.search(r"\(\s*([A-Za-z_]\w*(?:\.\w+)+)", sel)
    return m.group(1) if m else None

def scope(query, guid, name):
    """The condition's query for one entity, as a FROM ... WHERE that matches only rows carrying its signal."""
    sel, rest, facets = parts(query)
    f = next((x for x in facets if "guid" in x.lower()), None)
    n = next((x for x in facets if x.lower() in ("appname", "entity.name", "service.name", "entityname")), None)
    # otherwise the facet whose value is the entity's name in the 24 h before, e.g. containerName for a container
    for x in ([] if f or n else facets):
        if first(q(f"SELECT count(*) AS n FROM {where(rest, f'`{x}` = {chr(39)}{lit(name)}{chr(39)}')} SINCE {W24[0]} UNTIL {W24[1]}"), "n", 0):
            n = x
            break
    if f:
        rest = where(rest, f"`{f}` = '{guid}'")
    elif n:
        rest = where(rest, f"`{n}` = '{lit(name)}'")
    at = attr_of(sel)
    if at and re.match(r"(?i)\s*Metric\b", rest):
        rest = where(rest, f"`{at}` IS NOT NULL")
    return rest, (f and "__ENTITY_GUID__") or (n and "__ENTITY_NAME__"), f or n

def resolve_entity():
    if a.entity:
        return a.entity
    if iss.get("guids"):
        return iss["guids"][0]
    # no entity on the alert: match a name in the condition's query to an entity, for the user to confirm
    names = re.findall(r"(?i)\b(?:appName|service\.name|entity\.name)\s*(?:=|IN\s*\()\s*'([^']+)'", cq)
    for n in names:
        r = ng("query($q: String!) { actor { entitySearch(query: $q) { results { entities { guid name type } } } } }",
               {"q": f"name = '{lit(n)}' AND accountId = {acc}"})["entitySearch"]["results"]["entities"]
        if r:
            print(f"Entity resolved from the condition's query: {r[0]['name']} ({r[0]['type']}). Confirm it with the user.")
            return r[0]["guid"]
    return None

G = resolve_entity()

# --- alert quality: the condition's incidents in the last 30 days ---
inc = q(f"SELECT count(*) AS opened, filter(count(*), WHERE evaluationType = 'expiration') AS signal_loss, min(timestamp) AS first_at FROM NrAiIncident "
        f"WHERE conditionId = {int(a.condition_id)} AND event = 'open' FACET entity.guid, entity.name LIMIT 20 SINCE 30 days ago")
opened, lost = sum(r["opened"] for r in inc), sum(r["signal_loss"] for r in inc)
# a condition younger than 30 days: rates over its age (or the days since its first incident), not over 30
since = cond.get("createdAt") or min([r["first_at"] for r in inc if r.get("first_at")] or [T0])
days = max(1.0, min(30.0, (T0 - since) / 86400000 + 1 / 24))
ent_filter = f" AND entity.guid = '{G}'" if G else ""
dur = q(f"SELECT median(durationSeconds) AS med, percentile(durationSeconds, 90) AS p90, sum(durationSeconds) AS total FROM NrAiIncident "
        f"WHERE conditionId = {int(a.condition_id)} AND event = 'close'{ent_filter} SINCE 30 days ago")
win = (cond.get("signal") or {}).get("aggregationWindow") or 60
exp = cond.get("expiration") or {}

# --- posture, per entity ---
def minutes_series(rest):   # per-minute row counts over the 24 h, in 6-hour pieces (a TIMESERIES has at most 366 buckets)
    out = []
    for s in range(W24[0], W24[1], 6 * 3600000):
        out += [b["count"] for b in q(f"SELECT count(*) FROM {rest} SINCE {s} UNTIL {min(s + 6 * 3600000, W24[1])} TIMESERIES 1 minute")]
    return out

def gaps(series):
    longest = run = 0
    for c in series:
        run = run + 1 if not c else 0
        longest = max(longest, run)
    return longest

def rate(pct_minutes, any_week):
    return "good" if pct_minutes >= TH["good_minutes_pct"] else "sparse" if pct_minutes > 0 else ("sparse" if any_week else "missing")

def week_has(rest):
    return bool(first(q(f"SELECT count(*) AS n FROM {rest} SINCE {W24[1] - 7 * 86400000} UNTIL {W24[1]}"), "n", 0))

def posture(guid):
    e = ng("query($g: EntityGuid!) { actor { entity(guid: $g) { guid name type domain tags { key values } goldenMetrics { metrics { name title query } } "
           "relatedEntities(filter: {direction: BOTH}) { results { type source { entity { guid name type domain } } target { entity { guid name type domain } } } } } } }",
           {"g": guid})["entity"]
    if not e:
        skipped.append(guid)   # deleted since it alerted
        return None
    tags = {t["key"]: t["values"] for t in e.get("tags") or []}
    span = f"SINCE {W24[0]} UNTIL {W24[1]}"
    p = {"guid": guid, "name": e["name"], "domain": e["domain"], "type": f"{e['domain']} {e['type']}", "team": next((tags[k][0] for k in TEAM_TAGS if tags.get(k)), None)}
    # 1. golden metrics
    gms = []
    for m in (e.get("goldenMetrics") or {}).get("metrics") or []:
        sel, rest, _ = parts(m["query"])
        at = attr_of(sel)
        r2 = where(rest, f"`{at}` IS NOT NULL") if at and re.match(r"(?i)\s*Metric\b", rest) else rest
        mins = first(q(f"SELECT uniqueCount(floor(timestamp / 60000)) AS n FROM {r2} {span}"), "n", 0)
        gms.append({"name": m["name"], "title": m["title"], "query": m["query"], "pct": pct(mins, 1440), "rest": r2, "sel": sel})
    for g in gms:
        g["rating"] = rate(g["pct"], g["pct"] > 0 or week_has(g["rest"]))
    p["golden"] = {"metrics": [{k: g[k] for k in ("name", "title", "pct", "rating", "query")} for g in gms],
                   "rating": "missing" if all(g["rating"] == "missing" for g in gms) else
                             "good" if sum(g["rating"] == "good" for g in gms) * 2 > len(gms) else "sparse"}
    # 2. data inventory
    types = [t for ts in EVENTS.values() for t in ts]
    inv = q(f"SELECT count(*) AS rows, uniqueCount(floor(timestamp / 60000)) AS minutes FROM {', '.join(types)} "
            f"WHERE entityGuid = '{guid}' OR entity.guid = '{guid}' FACET eventType() LIMIT 50 {span}")
    p["inventory"] = {r["facet"]: {"rows": r["rows"], "pct": pct(r["minutes"], 1440)} for r in inv}
    log_where = f"entity.guid = '{guid}'"
    if "Log" not in p["inventory"]:
        sels = ", ".join(f"filter(uniqueCount(floor(timestamp / 60000)), WHERE `{x}` = '{lit(e['name'])}') AS m{i}" for i, x in enumerate(LOG_NAME_ATTRS))
        r = (q(f"SELECT {sels} FROM Log {span}") or [{}])[0]
        best_i = max(range(len(LOG_NAME_ATTRS)), key=lambda i: r.get(f"m{i}") or 0)
        if r.get(f"m{best_i}"):
            log_where = f"`{LOG_NAME_ATTRS[best_i]}` = '{lit(e['name'])}'"
            rows = first(q(f"SELECT count(*) AS n FROM Log WHERE {log_where} {span}"), "n", 0)
            p["inventory"]["Log"] = {"rows": rows, "pct": pct(r[f"m{best_i}"], 1440), "by": LOG_NAME_ATTRS[best_i]}
    p["log_where"] = log_where
    if "Log" in p["inventory"]:
        linked = first(q(f"SELECT filter(count(*), WHERE trace.id IS NOT NULL OR span.id IS NOT NULL) AS n FROM Log WHERE {log_where} {span}"), "n", 0)
        p["inventory"]["Log"]["linked_pct"] = pct(linked, p["inventory"]["Log"]["rows"])
    best = max([v["pct"] for v in p["inventory"].values()] or [0])
    p["inventory_rating"] = "good" if best >= TH["good_minutes_pct"] else "sparse" if p["inventory"] else "missing"
    # 3. relationships: the entity map, trace peers, shared tags
    nb = {}
    for r in (e.get("relatedEntities") or {}).get("results") or []:
        o = r["target"]["entity"] if r["source"]["entity"]["guid"] == guid else r["source"]["entity"]
        if o and o["type"] not in SKIP_TYPES and o["domain"] not in ("AIOPS", "NR1"):
            nb.setdefault(o["guid"], {"name": o["name"], "type": f"{o['domain']} {o['type']}", "via": f"map: {r['type']}"})
    if "Span" in p["inventory"]:
        for r in q(f"SELECT count(*) FROM Span WHERE trace.id IN (SELECT uniques(trace.id) FROM Span WHERE entity.guid = '{guid}' {span} LIMIT 1000) "
                   f"FACET entity.guid, entity.name LIMIT 20 {span}"):
            g2, n2 = r["facet"]
            if g2 and g2 != guid:
                nb.setdefault(g2, {"name": n2, "type": "", "via": "traces"})
    found_by_tags = False
    searches = [(k, f"tags.`{k}` = '{lit(tags[k][0])}'") for k in LOCAL_TAGS if tags.get(k)]
    ns, cl = next((k for k in ("k8s.namespaceName", "namespaceName") if tags.get(k)), None), next((k for k in ("k8s.clusterName", "clusterName") if tags.get(k)), None)
    if ns and cl:
        searches.insert(0, (ns, f"tags.`{cl}` = '{lit(tags[cl][0])}' AND tags.`{ns}` = '{lit(tags[ns][0])}'"))
    for k, sq in searches:
        if len(nb) >= TH["neighbours"]:
            break
        res = ng("query($q: String!) { actor { entitySearch(query: $q) { results { entities { guid name type domain } } } } }",
                 {"q": f"{sq} AND accountId = {acc}"})["entitySearch"]["results"]["entities"]
        for o in res:
            if o["guid"] != guid and o["type"] not in SKIP_TYPES and o["guid"] not in nb:
                nb[o["guid"]] = {"name": o["name"], "type": f"{o['domain']} {o['type']}", "via": f"tag {k}"}
                found_by_tags = True
    nb = dict(list(nb.items())[:TH["neighbours"]])
    if nb:   # the light check: does each neighbour's golden-metric data exist?
        ids = ", ".join(f"'{x}'" for x in nb)
        for r in q(f"SELECT uniqueCount(floor(timestamp / 60000)) AS n FROM Metric WHERE entity.guid IN ({ids}) AND metricName LIKE 'newrelic.goldenmetrics.%' "
                   f"FACET entity.guid LIMIT 20 {span}"):
            nb.get(r["facet"], {})["pct"] = pct(r["n"], 1440)
    p["neighbours"] = [{"guid": k, **v, "pct": v.get("pct", 0.0)} for k, v in nb.items()]
    strong = any(not n["via"].startswith("tag") for n in p["neighbours"])
    p["relationships_rating"] = "good" if strong else "sparse" if found_by_tags else "missing"
    # 4. change events, 30 days before the incident window
    ch = q(f"SELECT count(*) FROM ChangeTrackingEvent, Deployment WHERE entityGuid = '{guid}' OR entity.guid = '{guid}' FACET eventType() "
           f"SINCE {W24[1] - 30 * 86400000} UNTIL {W24[1]}")
    p["changes"] = {r["facet"]: r["count"] for r in ch}
    p["changes_rating"] = "good" if p["changes"] else "missing"
    # the workflow compares with the same window a week earlier: is there anything there?
    wk = (T1 - 7 * 86400000, T0 + 15 * 60000 - 7 * 86400000)
    p["last_week_rows"] = first(q(f"SELECT count(*) AS n FROM {', '.join(types)} WHERE entityGuid = '{guid}' OR entity.guid = '{guid}' SINCE {wk[0]} UNTIL {wk[1]}"), "n", 0)
    # 5. the alert's own signal, minute by minute
    rest, ph, attr = scope(cq, guid, e["name"])
    s = minutes_series(rest)
    k = max(1, win // 60)
    wins = [any(s[i:i + k]) for i in range(0, len(s), k)]
    p["signal"] = {"pct": pct(sum(1 for c in s if c), len(s)), "windows_pct": pct(sum(wins), len(wins)), "longest_gap_min": gaps(s), "scoped_by": attr, "from": rest, "placeholder": ph}
    p["signal"]["rating"] = rate(p["signal"]["pct"], p["signal"]["pct"] > 0 or week_has(rest))
    return p

others = [r["facet"][0] for r in sorted(inc, key=lambda r: -r["opened"]) if r["facet"][0] and r["facet"][0] != G][:TH["other_entities"]]
skipped = []
P = [posture(g) for g in ([G] if G else []) + others]
main = P[0] if G and P[0] else None
P = [x for x in P if x]

# --- the rating ---
per_day, med, total = opened / days, first(dur, "med") or 0, first(dur, "total") or 0
span_txt = "the last 30 days" if days >= 30 else f"the {days:.1f} days since the condition was " + ("created" if cond.get("createdAt") else "first alerted")
signals = [
    ("Incidents in 30 days", f"{opened} opened, {per_day:.1f} a day over {span_txt}", "not worth it" if opened < TH["min_incidents"] else "tune first" if per_day > TH["max_per_day"] else None),
    ("Time open (this entity)", f"{pct(total, days * 86400):.1f}% of {span_txt}", "tune first" if pct(total, days * 86400) > TH["max_open_pct"] else None),
    ("Median duration (this entity)", f"{med:,.0f} s; aggregation window {win} s", "tune first" if med and med < TH["min_median_windows"] * win else None),
    ("Opened on signal loss", f"{lost} of {opened} ({pct(lost, opened):.0f}%)", "tune first" if pct(lost, opened) > TH["max_signal_loss_pct"] else None),
    ("Entity", main["name"] + " (" + main["type"] + ")" if main else "none found", None if main else "not worth it"),
]
if main:
    signals.append(("The alert's signal (this entity)", f"data in {main['signal']['windows_pct']}% of its {win} s windows in the 24 h before",
                    "tune first" if main["signal"]["windows_pct"] < TH["check_minutes_pct"] else None))
    signals.append(("Last week (this entity)", "data in the same window a week before" if main["last_week_rows"] else "no data in the same window a week before",
                    None if main["last_week_rows"] else "pick another incident"))
if exp.get("openViolationOnExpiration") and main:
    g = main["signal"]["longest_gap_min"] * 60
    signals.append(("Signal-loss expiry against normal gaps", f"expiry {exp['expirationDuration']} s; longest gap in the 24 h before: {g} s",
                    "tune first" if exp["expirationDuration"] and exp["expirationDuration"] <= g else None))
flags = [x[2] for x in signals if x[2]]
rating = ("not worth it" if "not worth it" in flags else "tune the alert first" if "tune first" in flags
          else "pick another incident" if flags else "worth it")

# --- what the posture means for the workflow ---
def blind_and_paths(p):
    bs, paths, data = [], [], []
    inv = p["inventory"]
    data += [f"{t}: data in {v['pct']}% of minutes" + (f" (no entity GUID; matched by {v['by']})" if v.get("by") else "")
             for t, v in sorted(inv.items(), key=lambda kv: -kv[1]["pct"])]
    if p["golden"]["rating"] != "good":
        thin = [m for m in p["golden"]["metrics"] if m["rating"] != "good"]
        bs.append("Golden metrics with data in under {}% of minutes: {}; averages over a window hide gaps".format(
            TH["good_minutes_pct"], ", ".join(f"{m['title']} {m['pct']}%" for m in thin) or "none defined"))
    if "Log" not in inv:
        bs.append("No logs for this entity: log errors can't be checked")
    elif p["domain"] in SERVICE_DOMAINS and inv["Log"].get("linked_pct", 0) < TH["linked_logs_pct"]:
        bs.append("Logs aren't linked to traces (logs in context): errors can't be tied to requests")
    if "Span" not in inv and p["domain"] in SERVICE_DOMAINS:
        bs.append("No distributed traces: slow or failing calls can't be followed")
    if not any(t in INFRA for t in inv) and not any("INFRA" in n["type"] for n in p["neighbours"]):
        bs.append("No host or container data: resource problems underneath can't be checked")
    if p["relationships_rating"] == "missing":
        bs.append("No known dependencies (no map, trace or tag neighbours): a shared or upstream cause can't be checked")
    if not p["last_week_rows"]:
        bs.append("No data for this entity in the same window a week before: the checks' last-week comparison has nothing to compare with")
    if p["changes_rating"] == "missing":
        bs.append("No deployment or change events: a change-caused incident can't be confirmed")
    if p["signal"]["rating"] != "good":
        bs.append(f"The alert's own signal has data in only {p['signal']['pct']}% of minutes; longest normal gap {p['signal']['longest_gap_min']} min")
    paths.append("The alert's own signal per minute: the condition's query for this entity with TIMESERIES 1 minute")
    if "Span" in inv:
        paths.append("Traces: this entity's slowest or failing spans in the incident window (FROM Span WHERE entity.guid = the entity's GUID)")
    if "TransactionError" in inv or "JavaScriptError" in inv:
        paths.append("Errors: this entity's errors by class or message in the incident window")
    if "Log" in inv:
        paths.append(f"Logs: this entity's error logs in the incident window (FROM Log WHERE {p['log_where']})")
    if any(t in INFRA for t in inv):
        paths.append("Host or container: CPU, memory and restarts in the incident window")
    if p["changes"]:
        paths.append("Changes: deployments or change events in the 24 h before the alert")
    for n in [n for n in p["neighbours"] if n["pct"] > 0][:3]:
        paths.append(f"Neighbour {n['name']} ({n['via']}): its golden metrics in the incident window")
    return bs, paths, data

def bad_of(text):   # which way a golden metric gets worse, from its name
    return "up" if re.search(r"(?i)error|latency|duration|response|time|cpu|memory|restart|storage|disk|load", text) else "down"

def proposals(p):
    out, notes = [], []
    s = p["signal"]
    # E. the alert's own signal for this entity, worse in the direction the condition alerts on: the key check
    if s["placeholder"]:
        op = ((cond.get("terms") or [{}])[0].get("operator") or "ABOVE").upper()
        sel = re.sub(r"(?i)\s+AS\s+('[^']*'|`[^`]*`|\w+)\s*$", "", parts(cq)[0])
        if not re.search(r",(?![^()]*\))", sel):
            bad = "down" if op.startswith("BELOW") else "up"
            out.append({"key": "alert_signal", "name": "The alert's signal (" + sel[:60] + ")", "bad": bad, "threshold_pct": 50 if bad == "up" else 30,
                        "_ok": s["windows_pct"] >= TH["check_minutes_pct"],
                        "nrql": f"SELECT {sel} AS value FROM " + s["from"].replace(p["guid"], "__ENTITY_GUID__").replace(f"'{lit(p['name'])}'", "'__ENTITY_NAME__'")})
    for m in p["golden"]["metrics"]:
        sel, rest, _ = parts(m["query"])
        if m["pct"] < TH["check_minutes_pct"]:
            notes.append(f"{m['title']}: not proposed, data in only {m['pct']}% of minutes"); continue
        if sum(1 for c in out if c.get("_golden")) >= 3:   # room for the signal, a data check and a neighbour, at most 6 in all
            notes.append(f"{m['title']}: not proposed, 3 golden metrics already"); continue
        if re.search(r",(?![^()]*\))", sel):
            notes.append(f"{m['title']}: not proposed, its query selects more than one value"); continue
        sel = re.sub(r"(?i)\s+AS\s+('[^']*'|`[^`]*`|\w+)\s*$", "", sel)
        bad = bad_of(m["name"] + m["title"])
        out.append({"key": re.sub(r"[^a-z0-9_]", "_", m["name"].lower())[:30], "name": m["title"], "bad": bad, "threshold_pct": 50 if bad == "up" else 30, "_ok": True, "_golden": True,
                    "nrql": f"SELECT {sel} AS value FROM {rest.replace(p['guid'], '__ENTITY_GUID__')}"})
    if s["placeholder"] and (s["rating"] != "good" or pct(lost, opened) > TH["max_signal_loss_pct"]):
        out.append({"key": "signal_minutes", "name": "Minutes with the alert's signal", "bad": "down", "threshold_pct": 30, "_ok": True,
                    "nrql": "SELECT uniqueCount(floor(timestamp / 60000)) AS value FROM " + s["from"].replace(p["guid"], "__ENTITY_GUID__").replace(f"'{lit(p['name'])}'", "'__ENTITY_NAME__'")})
    for t, v in sorted(p["inventory"].items(), key=lambda kv: -kv[1]["pct"]):
        if v["pct"] >= TH["good_minutes_pct"] and len(out) < 6:
            ga = "entity.guid" if t in EVENTS["entity.guid"] else "entityGuid"
            up = "Error" in t
            out.append({"key": re.sub(r"[^a-z0-9_]", "_", t.lower())[:24] + "_rate", "name": f"{t} per minute", "bad": "up" if up else "down",
                        "threshold_pct": 50 if up else 30, "_ok": True, "nrql": f"SELECT rate(count(*), 1 minute) AS value FROM {t} WHERE {ga} = '__ENTITY_GUID__'"})
    nbs = sorted([n for n in p["neighbours"] if n["pct"] >= TH["good_minutes_pct"]], key=lambda n: n["via"].startswith("tag"))
    if nbs:
        n = nbs[0]
        gm = (ng("query($g: EntityGuid!) { actor { entity(guid: $g) { goldenMetrics { metrics { title query } } } } }", {"g": n["guid"]})["entity"] or {}).get("goldenMetrics", {}).get("metrics") or []
        if gm:
            sel, rest, _ = parts(gm[0]["query"])
            sel = re.sub(r"(?i)\s+AS\s+('[^']*'|`[^`]*`|\w+)\s*$", "", sel)
            bad = bad_of(gm[0]["title"] + sel)
            out.append({"key": "neighbour", "name": f"{n['name']}: {gm[0]['title']}", "bad": bad, "threshold_pct": 50 if bad == "up" else 30,
                        "nrql": f"SELECT {sel} AS value FROM {rest}", "note": f"a fixed neighbour of {p['name']} ({n['via']})"})
    if out:   # the key check: the first with enough data to compare (no data in it makes the verdict INCONCLUSIVE)
        next((c for c in out if c.get("_ok")), out[0])["key_check"] = True
    for c in out:
        c.pop("_ok", None), c.pop("_golden", None)
    # each proposal must return a number on a real window before it's offered
    for c in out:
        tq = c["nrql"].replace("__ENTITY_GUID__", p["guid"]).replace("__ENTITY_NAME__", lit(p["name"]))
        try:
            c["tested"] = first(q(f"{tq} SINCE {W24[1] - 3600000} UNTIL {W24[1]}"), "value")
        except SystemExit as x:
            c["tested"] = f"error: {str(x)[:120]}"
    return [c for c in out if isinstance(c.get("tested"), (int, float))], notes + [f"{c['name']}: dropped, test query gave {c['tested']!r}" for c in out if not isinstance(c.get("tested"), (int, float))]

if main:
    bs, paths, data = blind_and_paths(main)
    checks, notes = proposals(main)
else:
    bs, paths, data, checks, notes = ["No entity: the alert can't be tied to anything to investigate"], [], [], [], []
alert_notes = [f"{n}: {v}" for n, v, f in signals if f]
result = {"alert": {"issue": a.issue, "title": iss.get("title"), "opened": T0, "condition": {"id": cond["id"], "name": cond["name"], "query": cq,
                                                                                               "aggregationWindow": win, **exp}},
          "window_24h": W24, "thresholds": TH, "rating": rating, "signals": [{"signal": n, "value": v, "flag": f} for n, v, f in signals],
          "entities": P,
          "proposed": {"alertQuery": cq, "team": main and main["team"], "checks": checks, "not_proposed": notes,
                       "posture": {"entity": main and main["name"], "data": data, "blind_spots": bs, "paths": paths, "alert_notes": alert_notes,
                                   "neighbours": [f"{n['name']} ({n['via']})" for n in (main or {}).get("neighbours", [])]}}}

# --- the report ---
tz = a.tz
when = lambda ms: nr.when(ms, tz)
md = [f"# Assessment: {cond['name']}", "",
      f"Alert: {iss.get('title')} (issue `{a.issue}`), opened {when(T0)} ({tz}). Posture window: {when(W24[0])} to {when(W24[1])}, the 24 hours before the incident window.", "",
      f"## Is this alert worth an Autopilot investigation? **{rating.upper()}**", "", "| Signal | Value | Finding |", "|---|---|---|"]
md += [f"| {n} | {v} | {f or 'ok'} |" for n, v, f in signals]
md += ["", f"Condition: `{cq}`; aggregation window {win} s" + (f"; signal-loss expiry {exp['expirationDuration']} s, opens an incident: {'yes' if exp.get('openViolationOnExpiration') else 'no'}" if exp.get("expirationDuration") else "; no signal-loss expiry"), ""]
if skipped:
    md += [f"Skipped {len(skipped)} entit{'y' if len(skipped) == 1 else 'ies'} the condition alerted on that no longer exist: " + ", ".join(f"`{g}`" for g in skipped), ""]
md += ["## Instrumentation posture", "", "| Entity | Golden metrics | Data inventory | Relationships | Change events | Alert's own signal |", "|---|---|---|---|---|---|"]
for p in P:
    gm = ", ".join("{} {}%".format(m["title"], m["pct"]) for m in p["golden"]["metrics"]) or "none"
    iv = ", ".join("{} {}%".format(t, v["pct"]) for t, v in p["inventory"].items()) or "none"
    md.append(f"| {p['name']} ({p['type']}) | {p['golden']['rating']} ({gm}) "
              f"| {p['inventory_rating']} ({iv}) "
              f"| {p['relationships_rating']} ({len(p['neighbours'])} neighbours) | {p['changes_rating']} | {p['signal']['rating']} ({p['signal']['pct']}%, longest gap {p['signal']['longest_gap_min']} min) |")
md += ["", "Ratings: good is data in at least {}% of minutes; sparse is less; missing is none in 7 days. Relationships: good if the entity map or traces find a neighbour, sparse if only tags do.".format(TH["good_minutes_pct"]), ""]
if main:
    md += [f"Team tag: {main['team'] or 'none'}", ""]
    if main["neighbours"]:
        md += ["Neighbours: " + "; ".join(f"{n['name']} ({n['type'] + ', ' if n['type'] else ''}{n['via']}, golden metrics {n['pct']}%)" for n in main["neighbours"]), ""]
md += ["## Instrumentation blind spots", ""] + [f"- {b}" for b in bs] + ["", "## What the workflow would do", "", "Checks (each tested on the hour before the incident window):", ""]
md += [f"- {c['name']} (worse when {c['bad']}, threshold {c['threshold_pct']}%{', key check' if c.get('key_check') else ''}): `{c['nrql']}`" for c in checks] or ["- none"]
md += [f"- {n}" for n in notes] + ["", "Autopilot's investigation paths (at most 3 queries a run):", ""] + [f"- {x}" for x in paths]
if rating != "worth it":
    advice = {"not worth it": "pick another alert", "tune the alert first": "tune the alert first",
              "pick another incident": "pick an incident on an entity with a week of data before it, or wait a week"}[rating]
    md += ["", f"**Recommendation:** {advice}: " + "; ".join(alert_notes)
           + ". The workflow can still be built; it will carry these findings."]
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
(out / "assessment.json").write_text(json.dumps(result, indent=1))
(out / "assessment.md").write_text("\n".join(md) + "\n")
print(f"{rating.upper()}: " + ("; ".join(alert_notes) or "no flags"))
for p in P:
    print(f"  {p['name']}: golden {p['golden']['rating']}, inventory {p['inventory_rating']}, relationships {p['relationships_rating']}, "
          f"changes {p['changes_rating']}, signal {p['signal']['rating']} ({p['signal']['pct']}%, gap {p['signal']['longest_gap_min']} min)")
print(f"  {len(checks)} checks proposed, {len(bs)} blind spots; wrote {out / 'assessment.md'} and {out / 'assessment.json'}")
