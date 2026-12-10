"""NerdGraph helper for the nr-autopilot-alert-email skill. Every command reads, except create, update and start,
which change the account and refuse to run without --write.
Key: NEW_RELIC_API_KEY, or the macOS Keychain item named by --keychain or NR_KEYCHAIN. The key is never printed.
Region: US, switching to EU when the US endpoint answers "not authorized for account region" (or set NR_REGION=EU).
Usage: python3 -I nr.py --account <id> [--keychain <item>] <command> [options]   (add -h for the commands)"""
import argparse, base64, datetime as dt, json, os, re, subprocess, sys, time, urllib.error, urllib.request, uuid
from pathlib import Path

URL = {"US": "https://api.newrelic.com/graphql", "EU": "https://api.eu.newrelic.com/graphql"}
_region = os.environ.get("NR_REGION", "").upper() or None

def api_key(item):
    if os.environ.get("NEW_RELIC_API_KEY"):
        return os.environ["NEW_RELIC_API_KEY"]
    item = item or os.environ.get("NR_KEYCHAIN")
    if not item:
        sys.exit("No API key: set NEW_RELIC_API_KEY, or pass --keychain <item name>")
    r = subprocess.run(["security", "find-generic-password", "-s", item, "-w"], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"Keychain item {item!r} not found or not readable")
    return r.stdout.strip()

def gql(key, query, variables=None):
    global _region
    for region in ([_region] if _region else ["US", "EU"]):
        req = urllib.request.Request(URL[region], json.dumps({"query": query, "variables": variables or {}}).encode(),
                                     {"Content-Type": "application/json", "API-Key": key})
        try:
            d = json.load(urllib.request.urlopen(req, timeout=90))
            _region = region
            return d
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code == 403 and "region" in body and region == "US" and not _region:
                continue
            sys.exit(f"NerdGraph HTTP {e.code}: {body[:300]}")
    sys.exit("No region accepted this key for this account")

def data(d, *path):
    if d.get("errors"):
        sys.exit("NerdGraph error: " + "; ".join(e.get("message", "")[:300] for e in d["errors"]))
    for p in path:
        d = (d or {}).get(p)
    return d

def nrql(key, account, q):
    return data(gql(key, "query($a: Int!, $q: Nrql!) { actor { account(id: $a) { nrql(query: $q, timeout: 60) { results } } } }",
                    {"a": account, "q": q}), "data", "actor", "account", "nrql", "results") or []

def when(ms, tz):
    if not ms:
        return "-"
    from zoneinfo import ZoneInfo
    return dt.datetime.fromtimestamp(ms / 1000, ZoneInfo(tz)).strftime("%a %d %b %H:%M")

def log_change(path, line):
    with open(path, "a") as f:
        f.write(f"{dt.datetime.now().isoformat(timespec='seconds')}  {line}\n")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", type=int, required=True)
    ap.add_argument("--keychain")
    ap.add_argument("--tz", default="UTC", help="time zone for printed times")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("whoami", help="the key's user, the account name and the region")
    sub.add_parser("caps", help="are the Workflow Automation actions this skill needs available?")
    sub.add_parser("conditions", help="alert conditions that opened alerts in the last 30 days")
    s = sub.add_parser("condition", help="one NRQL condition: query, thresholds, entities alerted"); s.add_argument("--id", required=True)
    s = sub.add_parser("issues", help="a condition's alerts (issues) in the last 30 days"); s.add_argument("--condition-name", required=True)
    sub.add_parser("destinations", help="email destinations")
    s = sub.add_parser("nrql", help="run one NRQL query"); s.add_argument("--query", required=True)
    s = sub.add_parser("validate", help="validate a workflow YAML (no change)"); s.add_argument("--yaml", required=True)
    s = sub.add_parser("workflow", help="a workflow's current version in the account"); s.add_argument("--name", required=True)
    for c in ("create", "update"):
        s = sub.add_parser(c, help=f"{c} the workflow from a YAML (CHANGES THE ACCOUNT)"); s.add_argument("--yaml", required=True)
        s.add_argument("--write", action="store_true"); s.add_argument("--log", required=True)
    s = sub.add_parser("start", help="start one run on a past alert (CHANGES THE ACCOUNT: runs Autopilot, sends an email)")
    for o in ("--name", "--issue", "--destination", "--log"):
        s.add_argument(o, required=True)
    s.add_argument("--version", type=int, required=True); s.add_argument("--write", action="store_true")
    s = sub.add_parser("run", help="wait for a run to finish and save its step events and logs"); s.add_argument("--run-id", required=True)
    s.add_argument("--out", required=True)
    a = ap.parse_args()
    key, acc = api_key(a.keychain), a.account
    if a.cmd in ("create", "update", "start") and not a.write:
        sys.exit(f"'{a.cmd}' changes the account: rerun with --write once the user has said yes")

    if a.cmd == "whoami":
        d = data(gql(key, "query($a: Int!) { actor { user { name email } account(id: $a) { id name } } }", {"a": acc}), "data", "actor")
        print(json.dumps({"user": d["user"], "account": d["account"], "region": _region}, indent=1))
    elif a.cmd == "caps":
        d = data(gql(key, "query($a: Int!) { actor { account(id: $a) { workflowAutomation { actionDefinitions { results { name } } } } } }", {"a": acc}),
                 "data", "actor", "account", "workflowAutomation", "actionDefinitions", "results") or []
        have = {x["name"] for x in d}
        need = ["newrelic.nrdb.query", "script.run", "newrelic.autopilot.run", "newrelic.notification.sendEmail"]
        print(json.dumps({n: n in have for n in need}, indent=1))
        if not all(n in have for n in need):
            sys.exit("Missing actions: ask the account's admin to enable Workflow Automation and Autopilot")
    elif a.cmd == "conditions":
        rows = nrql(key, acc, "SELECT count(*) AS alerts, latest(conditionName) AS name, latest(policyName) AS policy, uniques(entity.type) AS types, uniqueCount(entity.guid) AS ents, "
                              "latest(nrqlQuery) AS query, max(openTime) AS last FROM NrAiIncident WHERE event = 'open' FACET conditionId SINCE 30 days ago LIMIT 50")
        for r in rows:
            types = ", ".join(t for t in r.get("types") or [] if t) or "no entity"
            print(f"{r['facet']}  {r['alerts']:>5} alerts, last {when(r['last'], a.tz)}  {r['name']}  [{r['policy']}]  {r['ents']} entities: {types}\n        {(r['query'] or '')[:110]}")
    elif a.cmd == "condition":
        d = data(gql(key, "query($a: Int!, $id: ID!) { actor { account(id: $a) { alerts { nrqlCondition(id: $id) { __typename id name enabled policyId "
                          "nrql { query } signal { aggregationWindow } terms { operator threshold thresholdDuration priority } } } } } }", {"a": acc, "id": a.id}),
                 "data", "actor", "account", "alerts", "nrqlCondition")
        ents = nrql(key, acc, f"SELECT count(*) FROM NrAiIncident WHERE conditionId = {int(a.id)} AND event = 'open' FACET entity.name, targetName SINCE 30 days ago LIMIT 20")
        if d and "Baseline" in d.get("__typename", ""):
            d["thresholds_are"] = "standard deviations from the baseline"
        print(json.dumps({"condition": d, "alerted_entities": [{"entity": r["facet"][0], "target": r["facet"][1], "alerts": r["count"]} for r in ents]}, indent=1))
    elif a.cmd == "issues":
        # NRQL can't filter on NrAiIssue's conditionNames list, so the rows are filtered here
        rows = nrql(key, acc, "SELECT issueId, title, conditionNames, entity.names, activateTime, closeTime, event FROM NrAiIssue "
                              "WHERE event IN ('activate', 'close') SINCE 30 days ago LIMIT MAX")
        seen = {}
        for r in sorted(rows, key=lambda r: r["timestamp"]):
            if a.condition_name in (r.get("conditionNames") or []):
                x = seen.setdefault(r["issueId"], {"title": r["title"], "opened": None, "closed": None, "entity": re.sub(r"[\[\]'\"]", "", str(r.get("entity.names") or "")) or "no entity"})
                x["opened"] = r.get("activateTime") or x["opened"]
                x["closed"] = r.get("closeTime") or x["closed"]
        for iid, x in sorted(seen.items(), key=lambda kv: -(kv[1]["opened"] or 0))[:30]:
            print(f"{iid}  {x['entity']}  opened {when(x['opened'], a.tz)}  closed {when(x['closed'], a.tz)}  {x['title']}")
        if not seen:
            print("No alerts for that condition name in the last 30 days")
    elif a.cmd == "destinations":
        d = data(gql(key, "query($a: Int!) { actor { account(id: $a) { aiNotifications { destinations(filters: {type: EMAIL}) { entities { id name active properties { key value } } } } } } }",
                     {"a": acc}), "data", "actor", "account", "aiNotifications", "destinations", "entities") or []
        for e in d:
            print(f"{e['id']}  {'active' if e['active'] else 'inactive'}  {e['name']}  {[p['value'] for p in e['properties'] if p['key'] == 'email']}")
    elif a.cmd == "nrql":
        print(json.dumps(nrql(key, acc, a.query), indent=1))
    elif a.cmd == "validate":
        y = base64.b64encode(Path(a.yaml).read_bytes()).decode()
        d = data(gql(key, "query($a: Int!, $y: SecureValue!) { actor { account(id: $a) { workflowAutomation { workflowDefinitionValidation(definition: {yaml: $y}) "
                          "{ valid errors { message } } } } } }", {"a": acc, "y": y}), "data", "actor", "account", "workflowAutomation", "workflowDefinitionValidation")
        print(json.dumps(d, indent=1))
        if not d.get("valid"):
            sys.exit(1)
    elif a.cmd == "workflow":
        r = gql(key, "query($a: Int!, $n: String!) { actor { account(id: $a) { workflowAutomation { workflow(name: $n) { definition { name version } } } } } }", {"a": acc, "n": a.name})
        if any("not found" in e.get("message", "") for e in r.get("errors") or []):
            print("not found: no workflow with that name in this account")
            return
        d = data(gql(key, "query($a: Int!, $n: String!) { actor { account(id: $a) { workflowAutomation { workflow(name: $n) { definition { name version } } } } } }",
                     {"a": acc, "n": a.name}), "data", "actor", "account", "workflowAutomation", "workflow")
        print(json.dumps((d or {}).get("definition"), indent=1))
    elif a.cmd in ("create", "update"):
        y = base64.b64encode(Path(a.yaml).read_bytes()).decode()
        m = "workflowAutomationCreateWorkflowDefinition" if a.cmd == "create" else "workflowAutomationUpdateWorkflowDefinition"
        d = data(gql(key, f"mutation($s: String!, $y: SecureValue!) {{ {m}(scope: {{id: $s, type: ACCOUNT}}, definition: {{yaml: $y}}) {{ definition {{ name version }} }} }}",
                     {"s": str(acc), "y": y}), "data", m, "definition")
        log_change(a.log, f"{a.cmd} workflow {d['name']} -> account version {d['version']} (from {Path(a.yaml).name})")
        print(json.dumps(d, indent=1))
    elif a.cmd == "start":
        inputs = [{"key": "issueId", "value": a.issue}, {"key": "accountId", "value": str(acc)}, {"key": "emailDestinationId", "value": a.destination}]
        d = data(gql(key, "mutation($s: String!, $n: String!, $v: Int, $i: [WorkflowAutomationWorkflowRunInput!], $k: ID) { workflowAutomationStartWorkflowRun("
                          "scope: {id: $s, type: ACCOUNT}, definition: {name: $n, scopeType: ACCOUNT, version: $v}, workflowInputs: $i, idempotencyKey: $k, "
                          "options: {logLevel: TRACE}) { runId } }", {"s": str(acc), "n": a.name, "v": a.version, "i": inputs, "k": str(uuid.uuid4())}),
                 "data", "workflowAutomationStartWorkflowRun")
        log_change(a.log, f"start run {d['runId']} of {a.name} v{a.version} on issue {a.issue}, email to destination {a.destination}")
        print(json.dumps(d, indent=1))
    elif a.cmd == "run":
        out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
        q = f"SELECT timestamp, stepName, status, duration, errorMessage FROM WorkflowAutomationEvent WHERE runId = '{a.run_id}' SINCE 30 days ago LIMIT MAX"
        for i in range(40):   # up to ~7 minutes for a run still going
            ev = nrql(key, acc, q)
            if any(e["stepName"] is None and e["status"] in ("COMPLETED", "FAILED") for e in ev):
                break
            if not ev and i >= 5:
                sys.exit(f"No events for run {a.run_id} in the last 30 days: check the run ID and the account")
            time.sleep(10)
        (out / "events.json").write_text(json.dumps(ev, indent=1))
        for e in sorted(ev, key=lambda e: e["timestamp"]):
            if e["status"] != "STARTED":
                print(f"{e['stepName'] or 'RUN':16} {e['status']:10} {e['duration'] or ''} {e['errorMessage'] or ''}")
        time.sleep(20)   # logs arrive a little after the events
        logs = nrql(key, acc, f"SELECT * FROM Log WHERE `workflowAutomation.runId` = '{a.run_id}' SINCE 30 days ago LIMIT MAX")
        (out / "logs.json").write_text(json.dumps(logs, indent=1))
        P = "workflowAutomation.outputs."
        for l in logs:
            if l.get(P + "answer.card.body"):
                b = l[P + "answer.card.body"]
                try:
                    b = json.loads(b) if isinstance(b, str) else b
                    txt = "\n\n".join(x.get("value", "") for x in b if x.get("type") == "Text")
                except ValueError:
                    # Log cuts long attribute values, so the card's JSON can arrive unterminated: keep each Text value, the last one cut
                    vals = re.findall(r'"type":\s*"Text"[^{}]*?"value":\s*"((?:[^"\\]|\\.)*)', b) or re.findall(r'"value":\s*"((?:[^"\\]|\\.)*)', b)
                    txt = "\n\n".join(json.loads(f'"{v.rstrip(chr(92))}"') for v in vals) + "\n[cut in the Log record]"
                (out / "autopilot_answer.txt").write_text(txt)
            elif isinstance(l.get(P + "answer"), str) and l[P + "answer"].strip() and not (out / "autopilot_answer.txt").exists():
                (out / "autopilot_answer.txt").write_text(l[P + "answer"])   # a plain-text answer, not a card
            if l.get(P + "answer.threadId") and l.get(P + "answer.finalAnswer") in (None, "", "null"):
                # Autopilot finished with no answer: its reason, if any, is only in the thread
                t = data(gql(key, "query($t: ID!) { actor { collaboration { commentsByThreadId(threadId: $t, first: 20) { entities { agentId body } } } } }",
                             {"t": l[P + "answer.threadId"]}), "data", "actor", "collaboration", "commentsByThreadId", "entities") or []
                said = [c["body"] for c in t if c.get("agentId")]
                (out / "autopilot_thread.txt").write_text("\n\n".join(said))
                print("AUTOPILOT GAVE NO ANSWER:", said[0][:300] if said else "and nothing in its thread")
            if l.get(P + "payload.subject"):
                print("EMAIL SUBJECT:", l[P + "payload.subject"])
            if l.get(P + "payload.reason") is not None and l.get(P + "payload.evidence"):
                print("RULES:", l.get(P + "payload.verdict"), "| team", l.get(P + "payload.team"), "|", l.get(P + "payload.reason"))
        print(f"saved {len(ev)} events and {len(logs)} log rows to {out}")

if __name__ == "__main__":
    main()
