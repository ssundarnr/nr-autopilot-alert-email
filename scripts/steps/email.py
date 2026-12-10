# Workflow step "email" (script.run, PYTHON_3_13). The workflow pastes the reply step's verdict, confidence, team,
# rules line and note, the alert title and the plan's times into __IN__ (jq tojson | tojson).
# Output: the subject and the email's header. The workflow then adds the reply step's body, the instrumentation
# blind spots, the reply step's actions, and the checks and Diagnostics tables.
import json

I = json.loads(__IN__)
P, A = I["plan"], I["reply"]
esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
alert, verdict = I.get("title") or "Alert", A["verdict"]
colour = {"NEEDS ATTENTION": "#b00020", "LIKELY FALSE POSITIVE": "#1b7f3b"}.get(verdict, "#8a6d00")
head = (f'<div style="font-family:Arial,sans-serif;font-size:14px">'
        f'<h2 style="margin:0 0 6px">{esc(alert)}: <span style="color:{colour}">{esc(verdict)}</span></h2>'
        f'<p style="margin:0">Analysis window: {esc(P["t0_local"][:-6])} {esc(P["window"])}<br>'
        f'Alert opened → closed: {esc(P["opened"])} → {esc(P["closed"])}<br>'
        f'Confidence: {esc(A["conf"])}<br><b>Team to engage: {esc(A["team"])}</b>'
        + (f'<br>Rule-based verdict: {A["rules"]}' if A["rules"] else "") + "</p>" + A["note"])
print(json.dumps({"subject": f"[Autopilot triage] {verdict}: {alert} ({P['t0_local']})"[:250], "head": head}))
