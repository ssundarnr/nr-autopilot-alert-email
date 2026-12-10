"""Build the workflow definition YAML from workflow.json and the step scripts in steps/.
Usage: python3 -I build.py <workflow.json> <out.yaml> [--steps <dir>]
--steps: a project copy of steps/ with edited scripts or prompt (default: the skill's own steps/).
Checks the config, writes the time zone's UTC offsets into the plan step (script.run has no zoneinfo), and asserts
the engine limits that validation doesn't catch (see references/engine-rules.md)."""
import json, re, sys, datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

args = sys.argv[1:]
HERE = Path(args[args.index("--steps") + 1]) if "--steps" in args else Path(__file__).parent / "steps"
cfg = json.loads(Path(args[0]).read_text())
out = Path(args[1])

# --- config checks: fail here, with the reason, rather than in a run ---
err = []
if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,80}", cfg.get("name", "")):
    err.append("name: letters, digits and _ only, starting with a letter")
checks = cfg.get("checks") or []
if not 1 <= len(checks) <= 8:
    err.append("checks: 1 to 8 (more pushes the evidence step past script.run's 10,000-character limit)")
for c in checks:
    k, q = c.get("key", ""), c.get("nrql", "")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", k):
        err.append(f"check key {k!r}: lowercase letters, digits and _")
    if not re.match(r"(?i)^SELECT\b.*\bAS\s+value\b", q):
        err.append(f"check {k}: the query must select one number AS value")
    if re.search(r"(?i)\b(SINCE|UNTIL|FACET|TIMESERIES|COMPARE WITH|WITH TIMEZONE|LIMIT)\b", q):
        err.append(f"check {k}: leave out SINCE/UNTIL/FACET/TIMESERIES/COMPARE WITH/LIMIT; the workflow adds the time clauses")
    if "${{" in q or "}}" in q:
        err.append(f"check {k}: the query may not contain '${{{{' or '}}}}'")
    if c.get("bad") not in ("down", "up"):
        err.append(f"check {k}: bad must be 'down' or 'up'")
if len({c.get("key") for c in checks}) != len(checks):
    err.append("check keys must be unique")
for f in ("accountId", "emailDestinationId", "timezone", "alertName"):
    if not cfg.get(f):
        err.append(f"{f} is missing")
cfg.setdefault("description", re.sub(r"[^A-Za-z0-9 _-]", "", f"Triage of {cfg.get('alertName', '')} alerts - fixed checks then Autopilot then email"))
if not re.fullmatch(r"[A-Za-z0-9 _-]*", cfg["description"]):
    err.append("description: letters, digits, spaces, _ and - only (the engine's rule)")
if any("${{" in str(cfg.get(f, "")) or "}}" in str(cfg.get(f, "")) for f in ("context", "alertName", "alertQuery", "description")):
    err.append("context, alertName, alertQuery and description may not contain '${{' or '}}'")
post = cfg.get("posture") or {}
if "${{" in json.dumps(post) or "}}" in json.dumps(post):
    err.append("posture may not contain '${{' or '}}'")
if err:
    sys.exit("workflow.json:\n  " + "\n  ".join(err))

# --- the zone's UTC offset changes from a year back to three years ahead, found hour by hour ---
tz, offsets = ZoneInfo(cfg["timezone"]), []
off = lambda s: int(dt.datetime.fromtimestamp(s, dt.timezone.utc).astimezone(tz).utcoffset().total_seconds())
t = int(dt.datetime.now(dt.timezone.utc).timestamp()) - 400 * 86400
end = t + 1500 * 86400
while t < end:
    o = off(t)
    if not offsets:
        offsets.append([0, o])
    elif offsets[-1][1] != o:
        lo, hi = t - 3600, t   # the change is in (lo, hi]: narrow it to the second, so every build gives the same instants
        while hi - lo > 1:
            mid = (lo + hi) // 2
            lo, hi = (lo, mid) if off(mid) == o else (mid, hi)
        offsets.append([hi, o])
    t += 3600
window = {"before_min": 30, "after_min": 15, **cfg.get("window", {})}
plan_cfg = {"timezone": cfg["timezone"], "window": window, "offsets": offsets,
            "checks": [{"key": c["key"], "nrql": c["nrql"]} for c in checks]}
# the evidence step gets each query once, filled in, from the plan (its size counts against the 10,000-character limit)
ev_cfg = {"timezone": cfg["timezone"], "checks": [{k: c[k] for k in ("key", "name", "bad", "threshold_pct", "key_check", "team") if k in c} for c in checks]}

SAFE = "| tojson | tojson"   # jq: a JSON string literal, read by json.loads() as is
# Script output is read from script.run's own payload output: JSON text, or an object. Fields are read inside the
# brackets, after a pipe: jackson-jq can't parse "(...).field" as a value inside an object.
get = lambda step, path: f'(.steps.{step}.outputs.payload | if type == "string" then fromjson else . end | {path})'
pick = lambda step, keys: "{" + ", ".join(f"{k}: {get(step, '.' + k)}" for k in keys) + "}"
quote = lambda s: "'" + s.replace("'", "''") + "'"   # YAML single-quoted scalar

def block(text, indent):
    pad = " " * indent
    return "\n".join(pad + line if line.strip() else "" for line in text.rstrip("\n").split("\n"))

def script_step(name, src, expr=None, params=None, config=None):
    # the 10,000-character limit counts the script with its data pasted in, so comment lines are left out
    code = "\n".join(l for l in (HERE / src).read_text().split("\n") if not l.lstrip().startswith("#"))
    if config is not None:
        # "} }" is still JSON, and keeps the engine from reading "}}" as the end of an expression
        code = code.replace("json.loads(__CONFIG__)", "json.loads(" + repr(json.dumps(config, ensure_ascii=False).replace("}}", "} }")) + ")")
    if expr:
        expr = expr.replace("}}", "} }")   # the engine ends ${{ }} at the first "}}"
        # quoted keys, so a key like "end" doesn't read as a jq keyword; text inside string literals is left alone
        expr = re.sub(r'"(?:[^"\\]|\\.)*"|([{,]\s*)([A-Za-z_]\w*):', lambda m: m.group(0) if m.group(1) is None else f'{m.group(1)}"{m.group(2)}":', expr)
        code = code.replace("json.loads(__IN__)", "json.loads(${{ " + expr + " " + SAFE + " }})")
    lines = [f"  - name: {name}", "    type: action", "    action: script.run", "    version: '1'", "    inputs:",
             "      runtime: PYTHON_3_13", "      script: |", block(code, 8)]
    if params:
        lines += ["      parameters:"] + [f"        - {p}" for p in params]
    return "\n".join(lines)

def nrql_step(key):
    return "\n".join([f"  - name: q_{key}", "    type: action", "    action: newrelic.nrdb.query", "    version: '1'",
                      "    ignoreErrors: true", "    inputs:", "      accountIds: ${{ [.workflowInputs.accountId] }}",
                      f"      query: ${{{{ {get('plan', '.q.' + key)} }}}}",
                      "      selectors:", "        - name: value", "          expression: '.results[0].value'"])

qkeys = [f"{c['key']}_{i}" for c in checks for i in (0, 1)]
teams = cfg.get("teams") or []
lines = lambda head, xs: [head] + [f"- {x}" for x in xs] if xs else []
posture_text = "\n".join(
    ([f"Instrumentation, checked when the workflow was built (for {post['entity']}):"] if post.get("entity") else [])
    + lines("Data available:", post.get("data")) + lines("Blind spots in the data (don't look for what's missing):", post.get("blind_spots"))
    + lines("Alert history:", post.get("alert_notes")) + lines("Known neighbours:", post.get("neighbours"))
    + lines("Investigation paths:", post.get("paths"))) + ("\n" if post else "")
team_text = ("exactly ONE team to engage: " + "; ".join(f"{t['name']} ({t['owns']})" if t.get("owns") else t["name"] for t in teams) + "; or none."
             if teams else "the ONE team to engage only if the data shows who owns the failing part; otherwise write not stated.")
prompt = ((HERE / "prompt.txt").read_text().replace("__ALERT__", cfg["alertName"]).replace("__ACCOUNT__", str(cfg["accountId"]))
          .replace("__CONTEXT__", (cfg.get("context", "").strip() + "\n") if cfg.get("context") else "")
          .replace("__ALERT_QUERY__", f"The alert condition's query: {cfg['alertQuery'].strip()}\n" if cfg.get("alertQuery") else "").replace("__POSTURE__", posture_text).replace("__TEAMS__", team_text)
          .replace("__EVIDENCE_TEXT__", "${{ " + get("evidence", ".evidence") + " }}"))
ROOM = 9000 - 300 - sum(len(l) + 1 for l in (HERE / "reply.py").read_text().split("\n") if not l.lstrip().startswith("#"))
assert ROOM >= 2000, f"reply.py leaves only {ROOM} characters for Autopilot's answer"
# Autopilot's answer text: the card's "Text" items if it is a card, cut to fit the reply script's size limit
ANSWER = ('(.steps.autopilot.outputs.answer | if type == "string" then (. as $s | try fromjson catch $s) else . end) as $a | '
          '(if ($a | type) == "object" then ([$a | .card.body[]? | select(.type == "Text") | .value] | join("\\n\\n")) else "" end) as $t | '
          '(if $t != "" then $t elif $a == null then "" elif ($a | type) == "object" then ($a | tojson) else ($a | tostring) end) as $full | '
          # pasted in, a quote costs 4 characters: a reply that would encode to more than the room left in the reply script
          # (9,000 less its code and 300 for the rule-based verdict) is cut in proportion, so the script stays under the limit
          '($full[0:3000] + (if ($full | length) > 3000 then " [cut]" else "" end)) as $t3 | '
          '($t3 | tojson | tojson | length) as $n | '
          '(if $n > ' + str(ROOM) + ' then $full[0:($t3 | length) * ' + str(ROOM) + ' * 0.95 / $n | floor] + " [cut]" else $t3 end) as $txt | ')
title = "(.steps.getIssue.outputs.issue.title // " + json.dumps(cfg["alertName"]) + ")"
esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
# the instrumentation blind spots are fixed at build time, so they go into the message as text, not through a script
blind_html = ("<h3>Instrumentation blind spots" + (f" ({esc(post['entity'])})" if post.get("entity") else "") + "</h3><ul style=\"margin:0\">"
              + "".join(f"<li>{esc(b)}</li>" for b in post["blind_spots"]) + "</ul>") if post.get("blind_spots") else ""
message = (get("email", ".head") + " + " + get("reply", ".body") + " + " + json.dumps(blind_html) + " + " + get("reply", ".actions")
           + ' + "<h3>Checks (today against last week)</h3>" + ' + get("evidence", ".checks_html") + ' + "<h3>Diagnostics</h3>" + '
           + get("evidence", ".diag_html") + ' + "</div>"')

yaml = "\n".join([
    f"name: {cfg['name']}",
    "description: " + quote(cfg["description"]),
    "workflowInputs:",
    "  issueId:", "    type: String",
    "  accountId:", "    type: Int",
    "  emailDestinationId:", "    type: String", f"    defaultValue: {cfg['emailDestinationId']}",
    "steps:",
    # NRQL, not NerdGraph: newrelic.nerdgraph.execute needs an API key held as a workflow secret
    "  - name: getIssue", "    type: action", "    action: newrelic.nrdb.query", "    version: '1'", "    inputs:",
    "      accountIds: ${{ [.workflowInputs.accountId] }}",
    "      query: ${{ \"SELECT latest(title) AS title, min(activateTime) AS activatedAt, max(closeTime) AS closedAt, latest(entity.names) AS entity, latest(entity.guids) AS guid FROM NrAiIssue \" + \"WHERE issueId = '\" + .workflowInputs.issueId + \"' SINCE 30 days ago\" }}",
    "      selectors:", "        - name: issue", "          expression: '.results[0]'",
    "  - name: stopIfNoIssue", "    type: error", "    condition: ${{ .steps.getIssue.outputs.issue.activatedAt == null }}",
    "    message: Issue not found in the last 30 days",
    script_step("plan", "plan.py", config=plan_cfg, params=["--t0", "${{ .steps.getIssue.outputs.issue.activatedAt | floor | tostring }}",
                                                             "--closed", "${{ (.steps.getIssue.outputs.issue.closedAt // 0) | floor | tostring }}",
                                                             "--entity", "${{ ((.steps.getIssue.outputs.issue.entity // []) | .[0]) // \"\" }}",
                                                             "--guid", "${{ ((.steps.getIssue.outputs.issue.guid // []) | .[0]) // \"\" }}"]),
    *[nrql_step(k) for k in qkeys],
    script_step("evidence", "evidence.py", "{title: " + title + ", plan: " + pick("plan", ["labels", "clauses", "t0_local", "entity", "base"])
                + ", values: {" + ", ".join(f"{k}: .steps.q_{k}.outputs.value" for k in qkeys) + "}}", config=ev_cfg),
    "  - name: autopilot", "    type: action", "    action: newrelic.autopilot.run", "    version: '1'", "    ignoreErrors: true", "    inputs:",
    "      prompt: |", block(prompt, 8),
    "      context:",
    "        - description: accountId", f"          value: '{cfg['accountId']}'",
    "        - description: issueId", "          value: ${{ .workflowInputs.issueId }}",
    "      selectors:",   # finalAnswer if the response is an object, else the response itself
    "        - name: answer", "          expression: '(.response | objects | .finalAnswer) // (.response | strings) // (.response | tostring)'",
    script_step("reply", "reply.py", ANSWER + "{answer: $txt, success: .steps.autopilot.outputs.success, error: .steps.autopilot.outputs.errorMessage, report: "
                + pick("evidence", ["verdict", "team", "reason", "flags"]) + "}"),
    script_step("email", "email.py", "{title: " + title + ", plan: " + pick("plan", ["t0_local", "window", "opened", "closed"])
                + ", reply: " + pick("reply", ["verdict", "conf", "team", "rules", "note"]) + "}"),
    "  - name: sendEmail", "    type: action", "    action: newrelic.notification.sendEmail", "    version: '1'", "    inputs:",
    "      destinationId: ${{ .workflowInputs.emailDestinationId }}",
    "      subject: ${{ " + get("email", ".subject") + " }}",
    "      message: " + quote("${{ " + message + " }}"),
]) + "\n"

# each ${{ }} must end at its own closing "}}": brackets balanced and no "}}" inside, or the engine cuts it short
for m in re.finditer(r"\$\{\{(.*?)\}\}", yaml, re.S):
    body = re.sub(r'"(?:[^"\\]|\\.)*"', '""', m.group(1))
    assert all(body.count(a) == body.count(b) for a, b in ("()", "[]", "{}")), "unbalanced or cut-short expression: " + m.group(0)[:120]
assert len(yaml.encode()) < 50000, "definition over the 50 KB limit"
out.write_text(yaml)
print(f"{out}: {len(yaml.encode()):,} bytes, {yaml.count(chr(10) + '  - name: ')} steps, {len(checks)} checks")
