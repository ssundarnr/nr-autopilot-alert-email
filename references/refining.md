# Refining a workflow

Each change is one turn of the loop:
1. Edit `workflow.json`. For changes to a script or the prompt, copy the skill's `scripts/steps/` into the project as `steps/` once, edit it there, and build with `--steps steps`.
2. Build the next version: `build.py workflow.json workflow_v<N>.yaml [--steps steps]`.
3. Run `mock.py` with `--fixture fixture.json` (the saved data from the first run, so the comparison is like for like) and `--html mock_v<N>.html`. Fix it until it runs.
4. Validate with `nr.py validate`.
5. Show the user what changed. After their yes, run `nr.py update --write --log changes.log`.
6. After a second yes, re-run on the same alert (`nr.py start`, then `nr.py run --out runs/v<N>`).
7. Compare with the previous version: the verdict, the confidence, the team, the checks table and the actions. Say what changed and why.
8. Add a line to `CHANGELOG.md`: the version, the change, and the result on the test alert.

A change is done when the re-run completes and the comparison shows the intended difference, and no other.

## Common refinements
| The user wants | Change |
|---|---|
| A check flagged too often, or too rarely | `threshold_pct` on that check |
| Another signal | add a check (8 at most); test its query first |
| An unhelpful wrong team | `teams` with what each owns, or `team` on each check |
| Autopilot ignoring a known pattern (payday, campaigns, nightly batch) | `context`: one sentence each |
| A longer or earlier window | `window` |
| More baseline weeks | `steps/plan.py` (more windows) and `steps/evidence.py` (compare against each). This adds a query per week per check, so watch the 10,000-character limit |
| Rules by layer (a funnel: if A is down, the failure is at or before A) | replace the verdict block in `steps/evidence.py`, keeping "no data is never healthy" |
| Another section in the email | `steps/evidence.py` (a new HTML field), then add it to `message` in `build.py`, or in a project copy |
| A blind spot Autopilot named (the email's "What the rules missed") | add the check it suggests, or a `threshold_pct` change; test its query first |
| The customer fixed instrumentation or tuned the alert, or Autopilot named an instrumentation gap | re-run `assess.py` on the same alert, compare `assessment.md` with the last one, and copy the new `proposed.posture` (and any new checks) into `workflow.json` |
| A different reply from Autopilot | `steps/prompt.txt`, keeping the `VERDICT / CONFIDENCE / TEAM / RULES / SUMMARY / FINDINGS / BLIND SPOTS / ACTIONS` lines that `steps/reply.py` reads. When Autopilot investigates, it often writes its own markdown report instead; `reply.py` then puts that report in the email, rendered, so the form is a preference, not a dependency. The prompt asks for the VERDICT line first either way. Run `scripts/test_reply.py` after any change here or to `reply.py`. Keep a query cap (3 by default): with open-ended drilling, Autopilot can use up its analysis budget and give no answer (`engine-rules.md`) |

When a step script grows towards 9,000 characters (with data, as `mock.py` reports), split it into two steps: the second reads the first's `payload`.

## Going live (only when the user asks)
These change how alerts are handled in the account, so each one needs its own yes:
1. **Email list:** point `emailDestinationId` at the team's destination, then rebuild and update.
2. **Workflow Automation destination:** in Alerts → Destinations, add a Workflow Automation destination. It asks for a user API key; the user chooses whose.
3. **Routing:** in Alerts → Workflows, add a workflow for the alert's policy, filtered to the condition. Send to the destination from step 2, with the issue ID and the account ID as inputs. Check for copies of the same condition in other policies; routing both gives two emails per alert.
4. When it's ready for production, drop the `PROTOTYPE_` prefix by creating it again under the new name; the old one stays until the user deletes it.

## The workflow's README.md
Write one after the first successful run, and update it with each version:
- **What it does:** one paragraph.
- **The assessment:** the rating and the main blind spots, pointing to `assessment.md`.
- **The checks,** as a table: name, worse when, threshold, query.
- **The verdict rules.**
- **How to re-run it:** the `nr.py start` command.
- **The versions,** pointing to `CHANGELOG.md`.
- **The setup still needed:** routing, and the email list.
