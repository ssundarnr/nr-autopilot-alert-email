"""Replays Autopilot replies through steps/reply.py and checks the verdict each gives. Run after any change to reply.py
or the prompt's reply form. Built-in cases cover the forms Autopilot has used and the lines that must come out UNCLEAR;
add saved replies from a project's runs as <answer.txt>=<VERDICT>.
Usage: python3 -I test_reply.py [runs/v1/autopilot_answer.txt="LIKELY FALSE POSITIVE" ...]"""
import contextlib, io, json, sys
from pathlib import Path

SRC = (Path(__file__).parent / "steps" / "reply.py").read_text()
RULES = {"verdict": "NEEDS ATTENTION", "team": "a-team", "reason": "throughput down", "flags": []}
CASES = {"VERDICT: LIKELY FALSE POSITIVE\nCONFIDENCE: 80%": "LIKELY FALSE POSITIVE",
         "**VERDICT:** NEEDS ATTENTION\n**CONFIDENCE:** 70%": "NEEDS ATTENTION",
         "VERDICT: INCONCLUSIVE": "INCONCLUSIVE",
         "VERDICT: NEEDS ATTENTION, not a likely false positive": "NEEDS ATTENTION",
         "**Verdict:** **LIKELY FALSE POSITIVE** - Override NEEDS ATTENTION to low priority.": "LIKELY FALSE POSITIVE",
         "# Alert triage\n## Verdict\n\n**LIKELY FALSE POSITIVE** with 70% confidence.": "LIKELY FALSE POSITIVE",
         "**Verdict:** Likely a false positive (65%)": "LIKELY FALSE POSITIVE",
         "VERDICT: REAL INCIDENT - checkout errors up": "NEEDS ATTENTION",
         "VERDICT: INCONCLUSIVE, leaning false positive": "INCONCLUSIVE",
         # never a guess: a negated, two-verdict or missing verdict line is UNCLEAR
         "VERDICT: Not a false positive - NEEDS ATTENTION": "UNCLEAR",
         "VERDICT: NOT A REAL INCIDENT": "UNCLEAR",
         "VERDICT: False positive unlikely": "UNCLEAR",
         "VERDICT: Real incident ruled out": "UNCLEAR",
         "VERDICT: NEEDS ATTENTION or LIKELY FALSE POSITIVE": "UNCLEAR",
         "## Triage\nThe rule-based checks said NEEDS ATTENTION. After 3 queries this is a LIKELY FALSE POSITIVE.": "UNCLEAR",
         "## Triage\nThe drop is a reporting gap; traffic was steady.": "UNCLEAR"}

def verdict(answer):
    I = json.dumps(json.dumps({"answer": answer, "success": bool(answer), "error": None, "report": RULES}))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(SRC.replace("__IN__", I), {})
    return json.loads(out.getvalue())["verdict"]

cases = [(t.splitlines()[-1][:70], t, w) for t, w in CASES.items()] + [("no answer: the rules' verdict", "", RULES["verdict"])]
cases += [(p, Path(p).read_text(), w) for p, w in (arg.split("=", 1) for arg in sys.argv[1:])]
bad = 0
for name, text, want in cases:
    got = verdict(text)
    bad += got != want
    print(f"{'ok ' if got == want else 'BAD'} {got:22} {name}" + ("" if got == want else f" (expected {want})"))
print(f"{len(cases) - bad}/{len(cases)} right")
sys.exit(bad > 0)
