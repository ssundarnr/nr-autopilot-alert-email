---
name: nr-autopilot-alert-email
description: For one New Relic alert, assess whether it's worth an Autopilot investigation (alert quality) and whether the data behind it supports one (instrumentation posture, blind spots), then build a working Workflow Automation prototype in the user's account with an Autopilot investigation built in (fixed NRQL checks against last week, a rule-based verdict that Autopilot challenges, an HTML email report), and refine it version by version. Use for an SC's POV or a customer's own account, when asked to automate alert triage with Autopilot, or to prototype or improve such a workflow.
---

# Alert assessment, then a workflow with an Autopilot investigation

First the skill assesses one alert, with reads only:
- **alert quality:** is it worth an Autopilot investigation, should the alert be tuned first or another incident picked, or is it not worth it;
- **instrumentation posture:** is the data behind it good enough, and where are the blind spots.

It writes `assessment.md`, which the user can share with the customer. Then it builds a workflow that runs, for each alert:
1. read the alert;
2. work out the incident window and the same clock time last week;
3. run each fixed check for both windows;
4. score the checks with fixed rules;
5. Autopilot investigates along the paths the posture allows, with at most 3 queries, and challenges the rule-based verdict;
6. one email goes out: the verdict, the team and whether the rules were kept; then the findings, what the rules missed, the instrumentation blind spots and the actions; then the checks table and every query with its result.

If Autopilot fails, the email still goes out with the rule-based verdict. If it writes its own report instead of the requested form (common when it investigates), the email shows that report, rendered. The verdict comes only from Autopilot's verdict line, shown word for word in the header; a missing, negated or two-verdict line reads UNCLEAR, never a guess. The numbers come first, so the verdict never depends on Autopilot gathering them.

## Safety rules (every account)
- **Reads are free. Every change needs the user's explicit yes, for that change:** creating or updating the workflow, and starting a run (a run calls Autopilot and sends an email). Show what will change, wait for the yes, then pass `--write`. A yes covers one change.
- **The key:** it comes from `NEW_RELIC_API_KEY` or a Keychain item passed as `--keychain`. Keep it out of commands and output.
- **A light footprint:**
  - the workflow name starts with `PROTOTYPE_`;
  - first emails go to the user's own address;
  - live alert routing only when the user asks;
  - `nr.py` appends every change to `changes.log`.
- **Deleting:** the user removes a prototype in the UI if they want to; this skill doesn't delete.

## Setup
Scripts are in `~/.claude/skills/nr-autopilot-alert-email/scripts/` (`$S` below). Each Bash call starts fresh, so define the helper in every call that uses it:

```sh
S=~/.claude/skills/nr-autopilot-alert-email/scripts
nr() { python3 -I $S/nr.py --account <ID> --keychain <ITEM> --tz <TZ> "$@"; }
```

Work in `./nr-workflows/<workflow-name>/` under the user's working directory, where `<workflow-name>` is the workflow's name, `PROTOTYPE_` and all (for example `PROTOTYPE_host_cpu_triage`). Every file for the workflow goes there.

## One-shot: from nothing to an email
Ask only what the account can't tell you. Each step ends when its "done" line holds.

1. **Where are we?** Run `nr whoami` and `nr caps`. Show the account name and ID, the key's user and the region (detected from the key: US, or EU when the US endpoint refuses it). Ask: "Is this your own account, or someone else's? If it's someone else's, do you have the owner's OK to create a workflow here?"
   - Done: the user has said yes, and every action in `caps` is true. If an action is missing, stop and give the user the message for their admin.
2. **The alert.** `nr conditions` lists the conditions that alerted in the last 30 days, with their entity types; the user picks one. Then run `nr condition --id <id>`: its query, thresholds (in standard deviations for a baseline condition) and the entities it alerted on.
   - Done: you know its query, its thresholds and the entities it alerted on.
3. **The test alert.** `nr issues --condition-name "<name>"` lists its alerts with their entity; the user picks a closed one, preferably one whose outcome they know, on an entity that was reporting a week before (the checks compare with last week). The assessment is anchored on its time.
4. **Assess** (reads only): `python3 -I $S/assess.py --account <ID> --keychain <ITEM> --tz <TZ> --condition-id <id> --issue <issueId> --out .`
   - It rates the alert and checks the posture of its entity and up to 2 others the condition alerted on (skipping any deleted since), then writes `assessment.md` and `assessment.json`. The ratings and thresholds are in `references/assessment.md`.
   - If the alert has no entity, it tries to resolve one from the condition's query and says so: confirm the match with the user.
   - Done: you've shown the user the rating with its reasons, the posture table and the blind spots.
5. **The decision.** If the rating is "worth it", go on. Otherwise give the recommendation from `assessment.md` (pick another incident, tune the alert, fix the instrumentation, or pick another alert), and let the user decide whether to build anyway. Never block silently: a build that goes ahead carries the findings.
6. **The checks.** Start from `assessment.json` → `proposed.checks`: each one has been tested on a real window. Aim for 3 to 6 checks; add or edit as `references/workflow-json.md` ("Choosing the checks") describes.
   - Done: each check returned a number in a test query, and the user has confirmed the list.
7. **Context and teams** (optional): a sentence or two about the service, and the teams with what each owns. `proposed.team` is the entity's team tag: offer it, and use it only if the user confirms.
8. **The email.** `nr destinations`; the user picks their own address.
9. **Build.** Write `workflow.json` (schema: `references/workflow-json.md`), copying `proposed.alertQuery` and `proposed.posture` from `assessment.json`. Then run `python3 -I $S/build.py workflow.json workflow_v1.yaml`.
10. **Mock run** (needs `jq`): `python3 -I $S/mock.py workflow_v1.yaml --issue <id> --account <ID> --keychain <ITEM> --live fixture.json --html mock_v1.html`. This reads the alert and every query from the account, saves them to `fixture.json`, and runs each step locally. Autopilot's answer is canned, never real (by default a LIKELY FALSE POSITIVE in the requested form), so the mock's subject shows the canned verdict; the real result of the mock is the `rule-based verdict` line it prints. Then replay without reads (no `--keychain` needed) to check the email when Autopilot ignores the form or fails: `--fixture fixture.json --answer report --html mock_v1_report.html` and `--fixture fixture.json --answer failed --html mock_v1_failed.html`. After any change to `steps/reply.py` or the reply form, run `python3 -I $S/test_reply.py`, adding the project's saved replies as `<answer.txt>=<VERDICT>`.
    - Done: every replay reaches sendEmail. Show the user the subject, the rule-based verdict and the checks table.
    - Without `jq`, say the mock was skipped.
11. **Validate.** `nr validate --yaml workflow_v1.yaml` must say `valid: true`.
12. **Create** (a change). Show the name, the step count and the email destination, and ask for a yes. Then run `nr create --yaml workflow_v1.yaml --write --log changes.log`, and note the version it returns.
13. **Run on the test alert** (a change). Ask: "This runs Autopilot once and sends one email to <address>. Go ahead?" Then:
    - `nr start --name <name> --version <v> --issue <id> --destination <dest> --write --log changes.log`
    - `nr run --run-id <runId> --out runs/v1`, which waits up to 7 minutes.
14. **Report.** Give:
    - each step's status;
    - the rule-based verdict and Autopilot's, and whether it kept or overrode the rules;
    - Autopilot's findings, and the blind spots it named, as candidates for the next version;
    - the email subject;
    - any check that came back "Not checked".

    Ask the user to look at the email.
    - Done: every step completed and the user has the email.
    - If a step failed, find its symptom in `references/engine-rules.md`, fix it, and loop through steps 9–13 as v2.
15. **Write `README.md` and `CHANGELOG.md`** for the workflow (contents: `references/refining.md`).

## Refine
Each improvement is a new version, tested on the same alert and compared with the last: `references/refining.md`. Going live on real alerts is in the same file, and only on request.

## When a run or a hand edit goes wrong
The engine has rules that validation doesn't catch, such as `}}` inside expressions, the jq dialect, the 10,000-character script limit and blocked imports. See `references/engine-rules.md`, which includes a table of failures by symptom.
