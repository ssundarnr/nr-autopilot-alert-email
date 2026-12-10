# workflow.json

`build.py` turns this file into the workflow YAML. Refining a workflow means editing this file and rebuilding, not editing the YAML.

```json
{
  "name": "PROTOTYPE_checkout_throughput_triage",
  "description": "Triage of Low checkout throughput alerts - fixed checks then Autopilot then email",
  "accountId": 1234567,
  "alertName": "Low checkout throughput",
  "alertQuery": "SELECT rate(count(*), 1 minute) FROM Transaction WHERE appName = 'checkout'",
  "timezone": "Europe/London",
  "window": {"before_min": 30, "after_min": 15},
  "emailDestinationId": "<an email destination ID from nr.py destinations>",
  "context": "The checkout service takes payments for the web shop. Weekend traffic is about half of weekday traffic.",
  "teams": [
    {"name": "Checkout team", "owns": "checkout service, payment errors"},
    {"name": "Platform team", "owns": "hosts, Kubernetes, network"}
  ],
  "posture": {
    "entity": "checkout",
    "data": ["Transaction: data in 99% of minutes", "Span: data in 60% of minutes"],
    "blind_spots": ["No logs for this entity: log errors can't be checked"],
    "paths": ["Traces: this entity's slowest or failing spans in the incident window"],
    "alert_notes": [],
    "neighbours": ["payments-api (map: CALLS)"]
  },
  "checks": [
    {"key": "throughput", "name": "Requests per minute", "bad": "down", "threshold_pct": 20, "key_check": true, "team": "Checkout team",
     "nrql": "SELECT rate(count(*), 1 minute) AS value FROM Transaction WHERE entityGuid = '__ENTITY_GUID__'"},
    {"key": "errors", "name": "Error rate %", "bad": "up", "threshold_pct": 50, "team": "Checkout team",
     "nrql": "SELECT percentage(count(*), WHERE error IS true) AS value FROM Transaction WHERE entityGuid = '__ENTITY_GUID__'"}
  ]
}
```

## Fields
- **accountId:** the account the workflow runs in (a number).
- **name:** the workflow's name in the account. Start it with `PROTOTYPE_`; letters, digits and `_` only.
- **description** (optional): letters, digits, spaces, `_` and `-` only.
- **alertName:** the alert condition's name, used in the prompt and email.
- **alertQuery** (optional): the condition's NRQL query (`assessment.json` → `proposed.alertQuery`). Autopilot gets it to look for what the checks miss about the alert's own signal.
- **timezone:** an IANA name. Windows and baselines use local clock time, so "last week" stays the same clock time across a clock change.
- **window:** minutes before and after the alert opened (default 30 and 15).
- **emailDestinationId:** the default destination. A run can name another one.
- **context** (optional): two or three sentences Autopilot needs and can't find in the data: what the service does, its normal patterns, known noise.
- **teams** (optional): the teams Autopilot may name, each with what it owns. Offer the entity's team tag (`proposed.team`) and add it only if the user confirms. Without teams, Autopilot names a team only if the data shows the owner; otherwise the email says "not stated" and to follow the manual process.
- **posture** (optional): copied from `assessment.json` → `proposed.posture` (see `assessment.md`). Its `data`, `blind_spots`, `alert_notes`, `neighbours` and `paths` go into the Autopilot prompt; `blind_spots` also goes into the email as a fixed section. Edit the lists freely; they're plain text.
- **checks:** 1 to 8. Each needs:
  - **key:** lowercase, used in step names;
  - **name:** what the email shows;
  - **nrql:** one number `AS value`, with no `SINCE`/`UNTIL`/`FACET`/`TIMESERIES`/`LIMIT` (the workflow adds the time clauses);
  - **bad:** `down` if lower is worse (throughput, orders, logins), `up` if higher is worse (errors, latency);
  - **threshold_pct** (default 15): how far worse than last week counts as a flag;
  - **key_check** (optional): if this check has no data, the verdict is INCONCLUSIVE;
  - **team** (optional): the team to engage when this check is flagged.

  `__ENTITY_NAME__` and `__ENTITY_GUID__` in `nrql` are replaced with the alerting entity's name and GUID from each alert.

## Choosing the checks
Start from the assessment's proposals (`assessment.json` → `proposed.checks`). Each has been tested and has data in at least half the minutes; the key check is the first with enough data to compare (a key check with no data makes the verdict INCONCLUSIVE). Then fill gaps from this list, so that between them 3–6 checks say whether the alert is real:
1. **The alert's own signal** against last week: the condition's query, cut to one number `AS value` and scoped to the entity. If the condition facets by entity, swap the `FACET` for `WHERE <entity attribute> = '__ENTITY_GUID__'` (or `__ENTITY_NAME__`).
2. **The entity's golden metrics,** where the posture rates them good: throughput (`bad: down`), error rate and latency (`bad: up`). If they're sparse, an average over the window hides gaps: prefer a "minutes with data" check (`uniqueCount(floor(timestamp / 60000))`).
3. **One upstream or downstream signal:** a neighbour from the posture, or one the user names (a dependency, a synthetic journey, log errors).
4. **A control,** if one exists: a similar population that shares only part of the path, such as the same metric on the other hosts or pods. If it moved too, the cause is shared. Give it the same `bad` as the check it mirrors and a name starting "Control:". The rules flag it like any other check; Autopilot reads the pair, and says when the cause is shared.

Run each proposed query with `nr nrql --query "<query> SINCE 1 hour ago"` on a real window, with a real entity in place of the placeholders. A check counts only once it returns a number. Show the user each check as name, `bad`, threshold and query, and let them confirm or edit.

**The verdict rules** (in `steps/evidence.py`):
- a key check has no data → INCONCLUSIVE;
- any check is flagged → NEEDS ATTENTION, with the team of the first flagged check that names one;
- otherwise → LIKELY FALSE POSITIVE, team none.

No data is never healthy. The rules have blind spots, so Autopilot's job is to challenge their verdict (see `steps/prompt.txt`). To replace these rules, see `refining.md`.
