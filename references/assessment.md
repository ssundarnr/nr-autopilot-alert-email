# The assessment (`assess.py`)

Reads only. It runs once at build time, for one alert, and again on request as a refine step. It's anchored on the alert, never on now: an entity may have changed or stopped reporting since.

## Alert quality: is this alert worth an Autopilot investigation?
From the condition's incidents (`NrAiIncident`) in the last 30 days, and its settings. Rates are over the condition's age (`createdAt`) when it's younger than 30 days:

| Signal | Flag | Default |
|---|---|---|
| Incidents in 30 days | fewer → not worth it; more a day → tune first | 3; 10 a day |
| Time open (this entity) | more → tune first | 50% |
| Median duration (this entity) | under N aggregation windows → tune first | 2 |
| Opened on signal loss (`evaluationType = 'expiration'`) | more → tune first | 50% |
| Entity | none, even after resolving one from the query → not worth it | |
| Signal-loss expiry | no longer than the signal's longest gap in the 24 h before → tune first | |
| The alert's signal (this entity) | data in fewer of its aggregation windows in the 24 h before → tune first | 50% |
| Last week (this entity) | no data in the same window a week before → pick another incident (the checks compare with last week) | |

The rating: **not worth it** if either "not worth it" flag is set; **tune the alert first** if any "tune first" flag is; **pick another incident** if only that flag is; **worth it** otherwise. Override any default with `--thresholds <file.json>`, for example `{"max_signal_loss_pct": 30}`; the keys are `DEFAULTS` in `assess.py`.

## Instrumentation posture: is the data good enough?
For the test alert's entity, plus up to 2 others the condition alerted on most (entities deleted since are skipped, with a note), over the 24 h before the incident window. Five dimensions, the same for every entity type:

| Dimension | Read | Good / sparse / missing |
|---|---|---|
| Golden metrics | NerdGraph `entity { goldenMetrics }`; minutes with data for each query | each: good with data in at least 90% of minutes, sparse with less, missing with none in the 7 days before. Overall: good if most are good, missing only if all are |
| Data inventory | one query over the event types that can carry an entity, `FACET eventType()`. Logs without the entity's GUID (common from Kubernetes and host forwarders) are matched by name: `container_name`, `k8s.pod.name`, `service.name`, `hostname` and others | good: one type with data in at least 90% of minutes; sparse: less; missing: none |
| Relationships | the entity map (`relatedEntities`), trace peers (spans sharing its `trace.id`), shared locality tags, narrowest first (cluster and namespace together, then host, then cluster); one hop, up to 10 neighbours, each checked for golden-metric data | good: the map or traces find a neighbour; sparse: only tags do; missing: none |
| Change events | `ChangeTrackingEvent`, `Deployment`, in the 30 days before | good: any; missing: none |
| The alert's own signal | the condition's query, scoped to the entity by a GUID or name facet, or else by the facet whose value is the entity's name (such as `containerName`), per minute | as golden metrics; also the longest normal gap |

Logs count as linked to traces (logs in context) when at least 10% have `trace.id` or `span.id`. Traces and logs in context are blind spots only for entities that serve requests (APM, external services, browser and mobile apps), not for hosts or containers.

Each gap becomes a named **instrumentation blind spot**, as does an entity with no data in the same window a week before (the checks' comparison would be against nothing). The team is proposed from the entity's `nr.team` (or `team`, `owner`) tag.

## What it proposes for the workflow (`assessment.json` → `proposed`)
- **checks:** at most 6. First, the alert's own signal for this entity, worse in the direction of the condition's operator. Then up to 3 of the entity's golden-metric queries with data in at least half the minutes (`check_minutes_pct`), rewritten to one `AS value`. Also:
  - when the signal is sparse or mostly opens on signal loss, a "minutes with the alert's signal" check;
  - an "<event type> per minute" check for each event type with good data;
  - at most one neighbour's golden metric.

  Each was tested on the hour before the incident window. The key check is the first with enough data to compare. `not_proposed` says what was left out and why.
- **posture:** goes into `workflow.json` as is. The prompt tells Autopilot what data exists, what's missing, the alert's history, the neighbours and the investigation paths. The email shows the blind spots as a fixed section.
- **team** and **alertQuery**.

## Sharing it
`assessment.md` is written for the user and the customer: the rating with each signal's number, the posture table per entity, the blind spots, and what the workflow would check and investigate. When the rating isn't "worth it", it ends with the recommendation. Re-run the assessment after the customer fixes instrumentation or tunes the alert, to show the change.
