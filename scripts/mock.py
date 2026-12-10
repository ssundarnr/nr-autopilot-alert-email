"""Run a built workflow YAML locally the way Workflow Automation does, before any change to the account:
${{ }} expressions are evaluated with jq (each ending at the first "}}", as the engine does), step scripts run with
script.run's import rule and their data pasted in, and each filled script must stay under 9,000 characters
(the engine rejects more than 10,000). The engine runs jackson-jq 1.6.2 in jq 1.6 mode; jq on the PATH is close enough
for the expressions build.py writes (set JQ to another binary).
Data: --live reads the alert and every check query from the account (reads only) and saves them as a fixture;
--fixture replays a saved one (no reads, so no key needed). Autopilot's reply is canned, never real: --answer
card (the requested form, LIKELY FALSE POSITIVE) | plain (an override, NEEDS ATTENTION) | report (its own markdown report) |
failed (no answer: the rule-based verdict stands) | file:<answer.txt> (a saved real reply).
Usage: python3 -I mock.py <workflow.yaml> --issue <issueId> --account <id> [--keychain <item>] (--live <fixture.json> | --fixture <fixture.json>)
                          [--answer card] [--html out.html]"""
import argparse, builtins, importlib.util, json, os, re, subprocess, sys
sys.dont_write_bytecode = True   # importing nr.py would leave a __pycache__ in the skill
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("yaml"); ap.add_argument("--issue", required=True); ap.add_argument("--account", type=int, required=True)
ap.add_argument("--keychain"); ap.add_argument("--live"); ap.add_argument("--fixture"); ap.add_argument("--answer", default="card")
ap.add_argument("--html")
a = ap.parse_args()
if bool(a.live) == bool(a.fixture):
    sys.exit("give exactly one of --live <save to> or --fixture <replay from>")
JQ, LIMIT = os.environ.get("JQ", "jq"), 9000
y = Path(a.yaml).read_text()

if a.live:
    spec = importlib.util.spec_from_file_location("nr", Path(__file__).parent / "nr.py"); nr = importlib.util.module_from_spec(spec); spec.loader.exec_module(nr)
    key = nr.api_key(a.keychain)
    fx = {"issue": None, "queries": {}}
    run_q = lambda q: fx["queries"].setdefault(q, nr.nrql(key, a.account, q))
else:
    fx = json.loads(Path(a.fixture).read_text())
    run_q = lambda q: fx["queries"][q] if q in fx["queries"] else sys.exit(f"fixture has no result for: {q[:120]}")

def jq(expr, ctx, raw=False):
    r = subprocess.run([JQ, "-r" if raw else "-c", expr], input=json.dumps(ctx), capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"jq failed: {expr[:150]} -> {r.stderr.strip()}")
    return r.stdout.rstrip("\n") if raw else json.loads(r.stdout)

def fill(text, ctx):  # an input that is one whole ${{ }} keeps its type; one inside text is pasted in as text
    m = re.fullmatch(r"\s*\$\{\{(.*?)\}\}\s*", text, re.S)
    if m:
        return jq(m.group(1), ctx)
    return re.sub(r"\$\{\{(.*?)\}\}", lambda mm: jq(mm.group(1), ctx, raw=True), text, flags=re.S)

unquote = lambda v: v.strip()[1:-1].replace("''", "'") if v.strip().startswith("'") and v.strip().endswith("'") else v.strip()
ALLOWED = {"json", "datetime", "dateutil", "re", "math", "argparse"}   # script.run's import rule

def run_script(code, params):
    real = builtins.__import__
    def guarded(name, g=None, l=None, fromlist=(), level=0):
        if (g or {}).get("__name__") == "__main__" and name.split(".")[0] not in ALLOWED:
            raise ImportError(f"Import of module '{name}' is not allowed")
        return real(name, g, l, fromlist, level)
    out, argv, stdout = [], sys.argv, sys.stdout
    class Cap:
        write = lambda self, s: out.append(s)
        flush = lambda self: None
    sys.argv, sys.stdout, builtins.__import__ = ["script.py", *params], Cap(), guarded
    try:
        exec(compile(code, "script.py", "exec"), {"__name__": "__main__"})
    finally:
        sys.argv, sys.stdout, builtins.__import__ = argv, stdout, real
    return "".join(out).strip()

FORM = ("VERDICT: LIKELY FALSE POSITIVE\nCONFIDENCE: 80%\nTEAM: none\nRULES: KEPT - mock reason\n\nSUMMARY:\n- mock reply\n\n"
        "FINDINGS:\n- mock query: mock result\n\nBLIND SPOTS:\n- mock blind spot; a check that would cover it\n\nACTIONS:\n- none")
# card: the requested form as a card; plain: markdown-ish bold labels, and an override; report: Autopilot's own
# report under its own headings, ignoring the form (seen in real runs); failed: no answer
RESP = {"card": {"finalAnswer": json.dumps({"card": {"body": [{"type": "Text", "value": FORM}]}})},
        "plain": {"finalAnswer": "**VERDICT:** NEEDS ATTENTION\n**CONFIDENCE:** 70%\n**TEAM:** not stated\n**RULES:** OVERRIDDEN - the mock found a gap\n\n"
                                 "SUMMARY:\n- mock reply\n\nFINDINGS:\n- mock query: a 10-minute gap\n\nBLIND SPOTS:\n- an average hides the gap; count minutes with data\n\n"
                                 "ACTIONS:\n1. Check the flagged service"},
        "report": {"finalAnswer": json.dumps({"card": {"body": [{"type": "Text", "value":
                   "# Alert verdict\n\n## Verdict\n**LIKELY FALSE POSITIVE** with 70% confidence.\n\n## Key finding: sparse signal, not an outage\n"
                   "The signal went silent for 10 minutes, but it is sparse anyway:\n- data in under half of the minutes\n- values steady either side of the gap\n\n"
                   "## Blind spots\n**No logs:** errors can't be checked.\n\n## Recommended actions\n- Review the alert's threshold"}]}})},
        "failed": None}
steps = re.split(r"\n(?=  - name: )", y.split("\nsteps:\n", 1)[1])
ctx = {"workflowInputs": {"issueId": a.issue, "accountId": a.account, "emailDestinationId": "mock"}, "steps": {}}
for st in steps:
    name = re.match(r"  - name: (\S+)", st).group(1)
    action = (re.search(r"\n    action: (\S+)", st) or [None, None])[1]
    if action == "newrelic.nrdb.query":
        q = fill(unquote(re.search(r"\n      query: (.+)", st).group(1)), ctx)
        assert isinstance(q, str) and q.startswith("SELECT"), f"{name}: query is {q!r}"
        sel = re.search(r"- name: (\w+)\n\s+expression: (.+)", st)
        out = {sel.group(1): jq(unquote(sel.group(2)), {"results": run_q(q)}), "success": True}
        print(f"{name:16} query -> {json.dumps(out[sel.group(1)])[:110]}")
    elif "type: error" in st:
        if fill(re.search(r"\n    condition: (.+)", st).group(1), ctx) is True:
            sys.exit(f"{name}: the run stops here ({re.search(r'message: (.+)', st).group(1)})")
        out = {}
    elif action == "script.run":
        code = re.search(r"      script: \|\n(.*?)(?=\n      parameters:|\Z)", st, re.S).group(1)
        code = fill("\n".join(l[8:] for l in code.split("\n")), ctx)
        params = [str(fill(unquote(p), ctx)) for p in re.findall(r"\n        - (.+)", st.split("      parameters:", 1)[1])] if "parameters:" in st else []
        print(f"{name:16} script {len(code):>6,} chars" + ("  OVER LIMIT" if len(code) > LIMIT else ""))
        if len(code) > LIMIT:
            sys.exit(f"{name}: script over {LIMIT:,} characters with its data pasted in; use fewer checks or shorter queries")
        out = {"payload": run_script(code, params), "success": True}
        if name == "evidence":   # the real verdict of this mock; the subject below carries the canned Autopilot answer's
            ev = json.loads(out["payload"])
            print(f"{'':16} rule-based verdict: {ev['verdict']} ({ev['reason']})")
    elif action == "newrelic.autopilot.run":
        prompt = fill("\n".join(l[8:] for l in re.search(r"      prompt: \|\n(.*?)\n      context:", st, re.S).group(1).split("\n")), ctx)
        print(f"{name:16} prompt {len(prompt):,} chars; answer: canned ({a.answer}), not a real Autopilot reply")
        resp = {"finalAnswer": {"card": {"body": [{"type": "Text", "value": Path(a.answer[5:]).read_text()}]}}} if a.answer.startswith("file:") else RESP[a.answer]
        sel = unquote(re.search(r"- name: answer\n\s+expression: (.+)", st).group(1))
        out = {"success": resp is not None, "answer": jq(sel, {"response": resp}) if resp is not None else None,
               "errorMessage": None if resp is not None else "Autopilot timed out"}
    elif action == "newrelic.notification.sendEmail":
        subject = fill(re.search(r"\n      subject: (.+)", st).group(1), ctx)
        html = fill(unquote(re.search(r"\n      message: (.+)", st).group(1)), ctx)
        print(f"{name:16} {subject}\n{'':16} {len(html):,} chars of HTML")
        if a.html:
            Path(a.html).write_text('<meta charset="utf-8">' + html)   # the file only; the email itself is sent as UTF-8
        out = {"success": True}
    else:
        out = {}
    if name == "getIssue":   # the alert itself, read once
        fx["issue"] = out.get("issue")
    ctx["steps"][name] = {"outputs": out}
if a.live:
    Path(a.live).write_text(json.dumps(fx, indent=1))
    print(f"fixture saved to {a.live}")
