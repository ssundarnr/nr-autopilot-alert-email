# Workflow step "reply" (script.run, PYTHON_3_13). The workflow pastes Autopilot's answer text (card "Text" items
# joined, cut to fit this script's size limit), its success flag and error, and the evidence step's verdict into
# __IN__ (jq tojson | tojson).
# Output: the verdict, confidence, team and rules line for the email's header, and two HTML parts for its body.
# The verdict comes only from Autopilot's verdict line; a missing, negated or two-verdict line is UNCLEAR, not a guess.
# The body is:
# - the reply in the requested form: Summary, Findings and What the rules missed, then the actions;
# - Autopilot's own report (it writes one when it investigates): the report itself, rendered, as the body;
# - no readable answer: the rule-based verdict and the action that follows from it.
# The HTML goes into the message directly, not through another script, so only this one carries the answer's size.
import json, re

I = json.loads(__IN__)
R = I["report"]
text = I.get("answer") or ""
clean = re.sub(r"[*`]", "", text)
esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def field(pattern):
    m = re.search(rf"(?:^|\|)[^\w|]*(?:{pattern})\s*:\s*([^|\n]+)", clean, re.I | re.M)
    return m.group(1).strip() if m else None

# bullets by section: a heading is a "#" line or a short line on its own such as "SUMMARY:"
sections, current = {}, None
for line in text.splitlines():
    raw = line.strip()
    s = re.sub(r"[*`]", "", raw)
    if re.match(r"^#+\s", s) or (re.match(r"^[A-Za-z][A-Za-z &()-]{2,40}:?$", s) and not re.match(r"^([-•]|\d+[.)])", s)):
        current = re.sub(r"^#+\s*|:$", "", s).strip().lower()
    elif current and re.match(r"^([-•*]|\d+[.)])\s+", raw):
        sections.setdefault(current, []).append(re.sub(r"^([-•*]|\d+[.)])\s+", "", raw))
# a heading matches a key at the start of a word: "Recommended actions" is "action", "Transaction data" isn't
pick = lambda *keys: next((v for k, v in sections.items() if any(re.search(rf"\b{x}", k) for x in keys)), [])

SYN = {"NEEDS ATTENTION": "NEEDS ATTENTION", "REAL INCIDENT": "NEEDS ATTENTION", "FALSE POSITIVE": "LIKELY FALSE POSITIVE",
       "INCONCLUSIVE": "INCONCLUSIVE"}
# the verdict line only: "VERDICT: ..." or the line under a "Verdict" heading; never a guess from the prose
said = field("VERDICT")
if said is None:
    lines = [re.sub(r"[*`]", "", l).strip() for l in text.splitlines()]
    at = next((i for i, l in enumerate(lines) if re.match(r"^#*\s*verdict:?$", l, re.I)), None)
    said = next((l for l in lines[at + 1:] if l), None) if at is not None else None
# its head, before the first dash, comma or full stop, must name one verdict and no "not":
# "LIKELY FALSE POSITIVE - override NEEDS ATTENTION" is a false positive; "Not a false positive" or "unlikely" is unclear
head = re.split(r"\s[-–—]\s|[–—;,.(:]", said or "")[0].upper()
named = {v for k, v in SYN.items() if k in head}
ai_verdict = named.pop() if len(named) == 1 and not re.search(r"\bNOT\b|\bNO\b|N'T\b|\bUNLIKELY\b|\bRULED OUT\b", head) else "UNCLEAR"

def md_inline(t):
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', esc(t))
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)

ul = lambda items: '<ul style="margin:0">' + "".join(f"<li>{md_inline(x)}</li>" for x in items) + "</ul>"
sec = lambda title, items: f"<h3>{title}</h3>" + ul(items) if items else ""

def render(md):   # Autopilot's markdown: headings, bullets, bold, code and links; everything else as paragraphs
    out, inlist = [], False
    for line in md.splitlines():
        s = line.strip()
        h, b = re.match(r"^#{1,6}\s+(.*)", s), re.match(r"^(?:[-•*]|\d+[.)])\s+(.*)", s)
        if inlist and not b:
            out.append("</ul>")
            inlist = False
        if h:
            out.append(f'<h4 style="margin:10px 0 4px">{md_inline(h.group(1))}</h4>')
        elif b:
            if not inlist:
                out.append('<ul style="margin:0">')
                inlist = True
            out.append(f"<li>{md_inline(b.group(1))}</li>")
        elif s and not re.match(r"^[-*_|: ]{3,}$", s):
            out.append(f'<p style="margin:4px 0">{md_inline(s)}</p>')
    return "".join(out) + ("</ul>" if inlist else "")

def act(verdict, team):
    t = (team or "").lower()
    why = {"INCONCLUSIVE": "the verdict is inconclusive.", "UNCLEAR": "Autopilot's verdict is unclear."}
    if verdict in why or t in ("", "not stated"):
        return ["Follow the manual process: " + why.get(verdict, "no team was named.")]
    return ["No team action required." if t == "none" else f"Engage {team}."]

used_ai = bool(I.get("success")) and bool(clean.strip())
rules, note = "", ""
if used_ai:
    # Autopilot's own words beside the parsed verdict, so a reader can check one against the other
    note = "<p>Autopilot's verdict line: " + (f"<i>{esc(said[:200])}</i>" if said else "<i>none in its reply</i>") + "</p>"
    verdict, team = ai_verdict, field("TEAM TO ENGAGE|TEAM") or "not stated"
    m = re.search(r"(\d{1,3})\s*%\s*confidence|confidence\D{0,20}(\d{1,3})\s*%", clean, re.I)
    conf = field("CONFIDENCE") or (m and f"{m.group(1) or m.group(2)}%") or "not stated"
    why = re.sub(r"(?i)^\s*(kept|overridden)\s*[-–—:,.]*\s*", "", field("RULES") or "")
    # kept or overridden comes from the two verdicts, not from what Autopilot says it did
    if verdict == "UNCLEAR":
        rules = f"{esc(R['verdict'])}; Autopilot's verdict is unclear, so read its reply below"
    else:
        rules = f"{esc(R['verdict'])}, {'kept' if verdict == R['verdict'] else 'overridden'} by Autopilot" + (f": {md_inline(why)}" if why else "")
    summary, findings, missed, actions = pick("summary"), pick("finding"), pick("blind"), pick("action")
    if summary and findings and missed and actions:   # the requested form
        body = sec("Summary", summary) + sec("Findings", findings) + sec("What the rules missed", missed)
        if re.sub(r"[\s.]", "", " ".join(actions)).lower() in ("", "none", "n/a"):
            actions = act(verdict, team)
        actions = sec("Recommended actions", actions)
    else:   # its own report: show it whole, so no finding is lost; its actions are in it
        body, actions = "<h3>Autopilot's report</h3>" + render(text), ""
else:
    verdict, conf, team = R["verdict"], "n/a (rule-based)", R["team"]
    note = ("<p><i>Autopilot did not return a readable answer" + (f" ({esc(I['error'])})" if I.get("error") else "")
            + "; this report uses the rule-based checks only.</i></p>")
    body = sec("Summary", [f"Rule-based finding: {R['reason']}."] + [f"Flagged: {x}" for x in R["flags"]])
    body += ("<h3>Autopilot's reply (no verdict found in it)</h3>" + render(text)) if text else ""
    actions = sec("Recommended actions", act(verdict, team))
print(json.dumps({"verdict": verdict, "conf": conf, "team": team, "rules": rules, "note": note, "body": body, "actions": actions}))
