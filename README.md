# nr-autopilot-alert-email

A Claude Code skill for an SC's POV. For one New Relic alert, it:
1. **assesses** whether the alert is worth an Autopilot investigation (alert quality) and whether the data behind it supports one (instrumentation posture, blind spots), and writes an `assessment.md` you can share with the customer;
2. **builds** a Workflow Automation prototype: fixed NRQL checks against last week, a rule-based verdict, then an Autopilot investigation that challenges that verdict, and an HTML email report;
3. **refines** it version by version.

It reads freely, but it asks for your explicit yes before every create, update or run. It never deletes anything.

## Install
1. Clone it into your skills folder:
   ```sh
   git clone https://source.datanerd.us/ssundar/nr-autopilot-alert-email.git ~/.claude/skills/nr-autopilot-alert-email
   ```
   To update later: `git -C ~/.claude/skills/nr-autopilot-alert-email pull`.
2. You need:
   - Claude Code;
   - `python3` (3.9 or later; macOS's built-in one works) and `jq`, for example `brew install jq`;
   - a New Relic **user** API key for the account, with Workflow Automation and Autopilot access. Keep it in the macOS Keychain (`security add-generic-password -s <item-name> -a "$USER" -w`; it prompts for the key) or in `NEW_RELIC_API_KEY`. Never paste it into the chat.
   - an alert condition that has fired at least 3 times in the last 30 days, on an entity that was already reporting a week before.
3. Start Claude Code in an empty folder and ask, for example: *"Use the nr-autopilot-alert-email skill on account <ID>. The key is in Keychain item <item-name>. Time zone <IANA name>."*

## What to test
- **Any entity type.** It has been run on APM, Kubernetes container and host alerts. Synthetics, browser, service levels, Lambda and anything else are especially welcome.
- **A US-region account.** Only EU has been tested; the region is detected automatically.
- **The assessment:** does `assessment.md` match what you know about the alert and the entity? Look for false blind spots, wrong ratings and odd numbers.
- **The email:** after the one test run, is the verdict right, and is Autopilot's investigation useful?

## Feedback
Open an issue: **Test report** for a run, start to finish, and **Stall or error** for a point where the skill stopped, failed or asked something odd. Both forms ask for the version: `git -C ~/.claude/skills/nr-autopilot-alert-email rev-parse --short HEAD`.

Remove customer names, account IDs and keys from anything you attach. Pull requests are welcome for fixes.

## Known limits
- One alert and one workflow at a time.
- A new entity (no data a week before) can't be compared with last week; the assessment says "pick another incident".
- Logs without an entity GUID are matched by name (for example `container_name`), which can pick up same-named containers in other clusters.
- A baseline alert that fires on an idle host raises no flag.
- Confidence and team read "not stated" when Autopilot writes its own report and doesn't name them.
