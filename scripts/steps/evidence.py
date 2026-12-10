# Workflow step "evidence" (script.run, PYTHON_3_13). The workflow pastes the alert title, the plan's labels, time
# clauses and filled-in check queries, and each check's value today (<key>_0) and last week (<key>_1) into __IN__ (jq tojson | tojson).
# Output: the rule-based verdict, the evidence text for Autopilot, and the checks and Diagnostics tables for the email.
import json

I = json.loads(__IN__)
C = json.loads(__CONFIG__)
P, V = I["plan"], I["values"]

def val(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None

num = lambda v: "n/a" if v is None else (f"{v:,.0f}" if abs(v) >= 100 or v == int(v) else f"{v:,.3g}")
fmt = lambda p: "n/a" if p is None else f"{p:+.1f}%".replace("-", "−")

rows, flags, missing = [], [], []
for c in C["checks"]:
    a, b = val(V.get(c["key"] + "_0")), val(V.get(c["key"] + "_1"))
    pct = None if a is None or b is None or b == 0 else round((a - b) / abs(b) * 100, 1)
    th = c.get("threshold_pct", 15)
    if a is None or b is None:
        # no data is never healthy
        status, flagged = "⚠️ Not checked (no data)", False
        if c.get("key_check"):
            missing.append(c["name"])
    elif c["bad"] == "down" and b == 0:
        # nothing last week to fall from, e.g. the entity is newer than a week: not a comparison, so not "normal"
        status, flagged = "⚠️ Not checked (zero last week)", False
        if c.get("key_check"):
            missing.append(c["name"])
    else:
        flagged = (pct is not None and (pct < -th if c["bad"] == "down" else pct > th)) or (c["bad"] == "up" and b == 0 and a > 0)
        status = "✖ Worse than last week" if flagged else "✔ Normal"
    rows.append({"c": c, "a": a, "b": b, "pct": pct, "status": status, "flagged": flagged})
    if flagged:
        flags.append(rows[-1])

if missing:
    verdict, reason = "INCONCLUSIVE", "no comparison for " + ", ".join(missing) + "; check by hand"
elif flags:
    verdict = "NEEDS ATTENTION"
    reason = "; ".join(f"{r['c']['name']} {fmt(r['pct']) if r['pct'] is not None else 'up from 0'} against last week" for r in flags)
else:
    verdict, reason = "LIKELY FALSE POSITIVE", "every check is within its threshold of last week"
team = "none" if verdict == "LIKELY FALSE POSITIVE" else next((r["c"]["team"] for r in flags if r["c"].get("team")), "not stated")

lab = P["labels"]
ev = [f"Alert: {I.get('title') or 'n/a'}" + (f", entity {P['entity']}" if P.get("entity") else "") + f". Opened {P['t0_local']} ({C['timezone']}). Incident window {lab[0]}; last week {lab[1]}.",
      f"Time clauses: today {P['clauses'][0]}; last week {P['clauses'][1]}.",
      "Checks, today against last week:"]
for r in rows:
    c = r["c"]
    ev.append(f"- {c['name']} ({'lower' if c['bad'] == 'down' else 'higher'} is worse, threshold {c.get('threshold_pct', 15)}%): "
              f"{num(r['a'])} vs {num(r['b'])}, {fmt(r['pct'])}; {r['status']}" + (" FLAG" if r["flagged"] else "") + f". Query: {P['base'][c['key']]}")
ev.append(f"Rule-based verdict: {verdict}; team: {team}; reason: {reason}.")

esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
TD = 'style="border:1px solid #ccc;padding:4px 8px"'
tr = lambda cells, tag="td": "<tr>" + "".join(f"<{tag} {TD}" + (' align="left"' if tag == "th" else "") + f">{x}</{tag}>" for x in cells) + "</tr>"
checks_html = ('<table style="border-collapse:collapse;font-size:13px">' + tr(["Check", esc(lab[0]), esc(lab[1]), "% change", "Status"], "th")
               + "".join(tr([esc(r["c"]["name"]), num(r["a"]), num(r["b"]), fmt(r["pct"]), esc(r["status"])]) for r in rows) + "</table>")
diag_html = "".join(f"<p style='margin:6px 0 2px'><b>Query {i}: {esc(r['c']['name'])}</b></p>"
                    f"<pre style='white-space:pre-wrap;font-size:12px;background:#f6f6f6;padding:6px;margin:0'>{esc(P['base'][r['c']['key']] + ' ' + P['clauses'][0])}</pre>"
                    f"<p style='margin:2px 0 8px;font-size:12px'>Result: today {num(r['a'])}, last week {num(r['b'])}</p>"
                    for i, r in enumerate(rows, 1))
print(json.dumps({"verdict": verdict, "team": team, "reason": reason, "flags": [r["c"]["name"] for r in flags],
                  "evidence": "\n".join(ev), "checks_html": checks_html, "diag_html": diag_html}))
