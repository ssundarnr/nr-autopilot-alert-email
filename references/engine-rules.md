# Workflow Automation engine rules

Learned from failed runs while building a production triage workflow (Nov–Dec 2026). `workflowDefinitionValidation` checks structure only and catches none of these; `build.py` and `mock.py` assert the ones they can. Read this before hand-editing a YAML or a step script, and when a run fails.

## Expressions (`${{ }}`)
- **jq is jackson-jq 1.6.2** (a Java port) in jq 1.6 mode, not standard jq. It can't parse `( … ).field` as a value inside `{ … }`. Read a step's field inside the brackets, after a pipe: `(.steps.X.outputs.payload | if type == "string" then fromjson else . end | .field)`.
- **`${{ }}` ends at the first `}}`**, even inside a string. Write nested closes as `} }`. `build.py` does this, and also keeps `}}` out of the settings it writes into scripts.
- Object keys that are jq keywords (`end`, `if`, `then`) must be quoted. `build.py` quotes every key.
- An input that is one whole `${{ }}` keeps its type (number, list, object); a `${{ }}` inside other text is pasted in as text.

## `script.run` (PYTHON_3_13)
- **10,000-character limit on the script with its data pasted in.** It's counted after `${{ }}` substitution and isn't checked by validation. The run fails with "Script length cannot exceed 10000 characters". Keep scripts lean, leave comment lines out (`build.py` does), and pass only the fields a step needs. `mock.py` stops at 9,000 to leave room.
- **Imports:** only `json`, `datetime`, `dateutil`, `re`, `math` and `argparse`. This includes imports made from C code for the script: `datetime.strftime` imports `time` and fails with "Import of module 'time' is not allowed". There is no `zoneinfo`, so `build.py` writes the time zone's UTC offsets into the plan step.
- **Output:** print one JSON object to stdout. Read it as `.steps.<name>.outputs.payload`, which is JSON text or an object (the read pattern above handles both).
- **Selectors on `script.run` are silently ignored** (a UI bug the WA team will fix). A selector named `payload` broke a step, and one named `data` came out empty.
- **Data into a script:** paste it as a JSON string literal with `| tojson | tojson` and read it with `json.loads()`. No `gsub`: its `\\` handling is engine-specific.
- **Arguments:** `parameters:` (a list) reach the script as `sys.argv`, so `argparse` works.

## `newrelic.nrdb.query`
- It runs as the workflow's user; no key is needed.
- `accountIds` takes a list: `${{ [.workflowInputs.accountId] }}`.
- Rows name their facets (`appName: ...`), with no `facet` key, unlike NerdGraph. TIMESERIES rows keep `beginTimeSeconds`.
- Use `ignoreErrors: true` on check queries, so a bad query leaves its value empty ("Not checked") and the run continues.
- **Alert details:** read the issue with NRQL on `NrAiIssue` (`WHERE issueId = '…' SINCE 30 days ago`); issues older than 30 days aren't found. `entity.names` and `entity.guids` come back as lists. NRQL can't filter on `NrAiIssue`'s list fields (`conditionNames`, `incidentIds`), so `nr.py issues` filters in Python.

## Other actions
- **`newrelic.nerdgraph.execute`** needs an API key held as a workflow secret (401 without one). Prefer `nrdb.query`.
- **`newrelic.autopilot.run`:** `finalAnswer` is always a string: plain text, JSON with `.card.body` ("Text" items), or a JSON array. Read it with the `answer` selector and the `ANSWER` jq in `build.py`. There is no prompt-length limit (3 KB is fine). It takes 20 s to a few minutes, and the reply varies run to run: it may leave out a section, or write only "none". Use `ignoreErrors: true`, so the email goes out if Autopilot fails. It can also end `status: completed` with `finalAnswer: null` and every other field null except `runId` and `threadId`: its reason is then only in the thread (`nr.py run` saves it).
- **`newrelic.notification.sendEmail`:** HTML in `message` works. New Relic's template adds "Hello," above it and a footer below. `destinationId` is an existing email destination ID.

## Running and reading runs
- There's no dry run or expression test: only a real run tests the engine. `mock.py` is the nearest local check.
- Start with `options: {logLevel: TRACE}` (`nr.py start` does) to get each step's inputs and outputs in `Log`. Read them with ``SELECT * FROM Log WHERE `workflowAutomation.runId` = '<runId>'``. Step statuses are in `WorkflowAutomationEvent WHERE runId = '<runId>'`.
- **Accounts in the EU region** answer the US endpoint with 403 "not authorized for account region". `nr.py` switches to the EU endpoint.
- Definitions are capped at 50 KB (`build.py` asserts this).
- The workflow's `description` may only contain letters, digits, spaces, `_` and `-` (validation reports this one).

## Failures by symptom
| Symptom | Cause | Fix |
|---|---|---|
| "jq expression raised an error", quoting an expression cut short | a `}}` inside the expression | write `} }` |
| "jq expression raised an error" on `(…).field` inside `{…}` | jackson-jq parsing | read the field after a pipe, inside the brackets |
| "Import of module 'time' is not allowed" | `strftime` or another C-level import | format dates by hand |
| "Script length cannot exceed 10000 characters" | the script plus its pasted data. Pasted text is JSON-encoded twice, so each quote costs 4 characters | fewer checks, shorter queries, or split the step. Keep fixed text (like the instrumentation blind spots) out of scripts, and pass a script's HTML to the message directly rather than through another script. Only `reply` carries Autopilot's answer, cut by the `ANSWER` jq in `build.py` to the room `reply.py` leaves (`ROOM`): a longer `reply.py` means less of the answer fits |
| "Unsupported type for variable" | an input expression gave null (for example a selector on `script.run`) | read `outputs.payload` |
| The email shows "Autopilot's report" instead of Summary / Findings | Autopilot investigated and wrote its own markdown report, not the reply form (common when it runs queries) | nothing is lost: `steps/reply.py` renders the report as the email's body, and takes the verdict only from its verdict line (`VERDICT:` or the line under a Verdict heading). A line that names no verdict or two, or says "not", gives UNCLEAR, and the header shows the line as written |
| A check "Not checked" in every run | the query returns no rows, or isn't `AS value` | run it with `nr.py nrql` on a real window |
| HTTP 401 on `nerdgraph.execute` | no API-key secret | use `nrdb.query` |
| "Autopilot did not return a readable answer" while Autopilot's status is `completed` | Autopilot ran out of its analysis budget ("used up its analysis budget before any agent returned results", in `autopilot_thread.txt`); seen when a FLAG sent it drilling, even when it was told to run at most two queries | the default prompt caps it at 3 queries along the posture's paths. If it still happens, lower the cap, or tell Autopilot to run none ("Judge only from this evidence"), which answered in testing; the rule-based email still goes out either way |
| "Issue not found in the last 30 days" | the issue is older, or the ID is wrong | pick a newer alert with `nr.py issues` |

## From the Workflow Automation team (Dec 2026)
- The jq engine is jackson-jq 1.6.2 in jq 1.6 mode.
- The `script.run` limit is counted after substitution, and validation doesn't check it; splitting scripts is the right approach.
- Selectors on `script.run` aren't supported (a UI bug to be fixed).
- There's no dry-run or expression-test feature.
- `finalAnswer` is always a string, and there's no prompt-length limit.
- HTML in `sendEmail` works.
