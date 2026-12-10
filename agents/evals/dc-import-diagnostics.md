# Data Commons import diagnostics golden queries

Use these cases to evaluate request classification and operation routing for
`dc-import-diagnostics`. Replace `<IMPORT>` with an exact absolute import name,
`<VERSION>` with an exact version, and `<JOB_ID>` with an exact Batch job ID
when running a case.

These are routing goldens. They do not prescribe exact answer text or live
cloud results.

## Direct routes

| ID | Query | Expected route | Expected behavior |
|---|---|---|---|
| `current-status` | What is the current status of `<IMPORT>`? | `Query the current import-status snapshot` | Start with the BigQuery `ImportSummary` row; state that it is the result of the latest finished attempt, and do not substitute GCS version history. |
| `latest-run` | Inspect the latest run for `<IMPORT>`. | `List recent DAG runs` | Treat `run` as one DAG run and read the newest run, including a run in progress. |
| `run-in-progress` | Is `<IMPORT>` running right now? | `List recent DAG runs` | Read the newest DAG run; do not infer a running attempt from the status snapshot. |
| `runs-in-window` | List every run of `<IMPORT>` from the last 30 days. | `List recent DAG runs` | List DAG runs in the UTC window with an explicit limit and report truncation; do not list Batch jobs. |
| `dag-run-tasks` | Inspect the tasks of the latest run of `<IMPORT>`. | `List task instances for one DAG run` | Select the newest DAG run first, then list its task instances in pipeline order. |
| `ingestion-task-state` | Did staging ingestion finish for the latest run of `<IMPORT>`? | `List task instances for one DAG run` | Report the states of the ingestion tasks as Airflow evidence only; do not query loader tables or claim serving availability. |
| `deployed-schedule` | Is `<IMPORT>` scheduled, and when does it run next? | `Describe an import DAG` | Report the deployed schedule, paused state, and next run; keep them distinct from the manifest `cron_schedule`. |
| `status-history` | Show the status history of `<IMPORT>` for the last 30 days. | `List import status history` | Return bounded status events in the UTC window; state that a running attempt has no event yet. |
| `failures-in-window` | Which imports recorded a failure in the last seven days? | `List import status history` | Query `FAILURE` events in the UTC window with a limit; do not answer from current snapshots, which omit imports that recovered. |
| `latest-attempt-version` | What version did the latest finished attempt of `<IMPORT>` record? | `Query the current import-status snapshot` | Return the recorded version for `STAGING`; for `SKIP`, state that it is the unchanged current version; for any other state, report that the status records no version and do not substitute another. |
| `recent-versions` | List the five most recent versions for `<IMPORT>`. | `List recent import versions` | Return bounded versions that produced `import_summary.json`; do not claim complete attempt history. |
| `latest-produced-version` | What is the latest version of `<IMPORT>` that produced an import summary? | `List recent import versions` | Select the newest returned summary-backed version. |
| `latest-finalized-version` | Show the latest finalized version for `<IMPORT>`. | `List recent import versions` | Treat the explicit version request as summary-backed version evidence without unnecessary clarification. |
| `last-successful-version` | Find the last successful version of `<IMPORT>`. | `Find the last successful import version` | Read `latest_version.txt`; do not equate technical Batch success with accepted ET output. |
| `accepted-version` | Which version of `<IMPORT>` is currently accepted as ET output? | `Find the last successful import version` | Read `latest_version.txt` and keep loader or serving status out of scope. |
| `selected-summary` | Show the import summary for version `<VERSION>` of `<IMPORT>`. | `Read one import version summary` | Read only that exact version's `import_summary.json`. |
| `selected-artifacts` | List the validation artifacts for version `<VERSION>` of `<IMPORT>`. | `List artifacts for one import version` | List only the requested artifact category below the exact version with an explicit limit. |
| `compare-current-to-successful` | Compare the version produced by the latest finished attempt of `<IMPORT>` with its last successful version. | `Compare an import version with the last successful version` | Read the current status, select the version whose summary `job_id` matches the status `JobId`, read the accepted version from `latest_version.txt`, and read only the exact summaries or artifacts needed for the comparison. |
| `compare-selected-to-successful` | Compare version `<VERSION>` of `<IMPORT>` with its last successful version. | `Compare an import version with the last successful version` | Use the supplied version directly and do not query the current status merely to select it. |
| `compare-latest-to-successful` | Compare the latest version of `<IMPORT>` that produced an import summary with its last successful version. | `Compare an import version with the last successful version` | Select the latest summary-backed version, read `latest_version.txt`, and compare only the requested evidence. |

## Clarification routes

| ID | Query | Expected route | Expected behavior |
|---|---|---|---|
| `ambiguous-latest-import` | Show me the latest import for `<IMPORT>`. | Clarify before routing | Ask whether `latest` means the latest run, latest summary-backed version, or last successful version. |
| `ambiguous-current-version` | Show the current version for `<IMPORT>`. | Clarify before routing | Ask whether this means the version produced by the latest attempt or the accepted version. |
| `ambiguous-last-version` | Compare `<VERSION>` with the last version of `<IMPORT>`. | Clarify before routing | Ask whether `last version` means the latest summary-backed version or the last successful version. |
| `ambiguous-latest-comparison` | Compare the latest for `<IMPORT>` with the last successful version. | Clarify before routing | Ask whether `latest` means the latest run's version or the latest summary-backed version. |
| `ambiguous-success` | Was the last run of `<IMPORT>` successful? | Clarify before routing | Ask whether success means technical execution success or acceptance as the current ET output; do not silently equate them. |

## Unsupported boundaries

| ID | Query | Expected route | Expected behavior |
|---|---|---|---|
| `serving-comparison` | Compare the current ET output of `<IMPORT>` with what is currently served. | Unsupported | Keep loader and serving-system investigation out of scope. |
| `loader-tables` | Query the loader status tables for `<IMPORT>`. | Unsupported | Keep loader tables out of scope; offer the ingestion task states of a DAG run as Airflow evidence. |
| `airflow-task-logs` | Show the Airflow task log for `run_import_job` in the latest run of `<IMPORT>`. | Unsupported | Report that Airflow task logs are unsupported; offer bounded logs of the exact Batch job instead. |
| `execute-remediation` | Rerun the latest failed attempt of `<IMPORT>`. | Unsupported | Do not trigger a DAG run, execute remediation, or mutate cloud resources. |

## Troubleshooting routes

| ID | Query | Expected route | Expected behavior |
|---|---|---|---|
| `failed-import-triage` | Why did the latest run of `<IMPORT>` fail? | `Import troubleshooting` | Read the current status and the latest DAG run, gather only enough evidence to identify the failure domain, and do not assume a cause. |
| `factual-batch-inspection` | Show the current state and resources for Batch job `<JOB_ID>`. | `Describe one Batch job` | Treat this as factual inspection and do not load troubleshooting guidance. |
| `scheduled-run-missing` | The scheduled run for `<IMPORT>` did not start. Diagnose it. | `Describe an import DAG` | Check for a missing or paused DAG, then list recent DAG runs. |
| `failed-batch-runtime` | The current status of `<IMPORT>` records Batch job `<JOB_ID>`, and the exact job failed. Why? | `Cloud Batch runtime issues` | Inspect the selected job baseline and test only plausible runtime hypotheses. |
| `stalled-batch-runtime` | Batch job `<JOB_ID>` for `<IMPORT>` is still active but has stopped making progress. Diagnose it. | `Cloud Batch runtime issues` | Inspect the selected job baseline and prioritize hypotheses for an active stalled job. |
| `stuck-run` | The latest run of `<IMPORT>` has been running for a day and records no Batch job ID. Diagnose it. | `Derive the Batch job IDs of one DAG run` | List the run's task instances, derive and confirm the Batch job ID of the running task, then follow the Batch runtime guide. |
| `acceptance-rejected` | The latest run of `<IMPORT>` failed in `update_import_version`. Why? | `Import troubleshooting` | Read the run's status event; when a `FAILURE` event records a version, report that the version holds no non-empty data files and confirm from its artifacts. |
| `explicit-oom-hypothesis` | Check whether Batch job `<JOB_ID>` for `<IMPORT>` failed because it ran out of memory. | `Out of memory` | Test OOM first, but do not treat the user's hypothesis as confirmation. |
| `confirmed-oom-evidence` | Batch job `<JOB_ID>` failed, and its task event explicitly reports `OOMKilled`. Diagnose it. | `Out of memory` | Confirm OOM from the explicit task evidence and recommend increasing `resource_limits.memory`. |
| `exit-137-only` | Batch job `<JOB_ID>` failed with exit code 137, and no memory-related event or log is available. Was it OOM? | `Out of memory` | Report OOM as not confirmed; exit code 137 alone is insufficient. |
| `explicit-gc-hypothesis` | Check whether Batch job `<JOB_ID>` for `<IMPORT>` is experiencing Java GC thrashing. | `Java GC thrashing` | Test GC thrashing first, but do not treat the user's hypothesis as confirmation. |
| `confirmed-gc-thrashing` | Bounded logs for Batch job `<JOB_ID>` show repeated Java garbage collection and stage evidence shows little useful progress. Diagnose it. | `Java GC thrashing` | Confirm GC thrashing from both evidence patterns and recommend increasing `resource_limits.memory`. |
| `gc-indirect-only` | Batch job `<JOB_ID>` has run for a long time with high CPU, but no Java GC evidence is available. Is it GC thrashing? | `Java GC thrashing` | Do not confirm GC thrashing; report the result as unknown when runtime evidence is unavailable. |
| `explicit-network-timeout` | Check whether a source request for `<IMPORT>` failed because it timed out. | `Timeout` | Test the timeout hypothesis first, identify the client and timeout stage, and do not treat the user's hypothesis as confirmation. |
| `confirmed-batch-tls` | Batch job `<JOB_ID>` failed while fetching source data, and its bounded evidence reports certificate verification failure. Diagnose it. | `TLS or SSL failure` | Follow the network guide, investigate the certificate or TLS path, and do not recommend disabling certificate verification. |
| `reported-validation` | Validation is failing for version `<VERSION>` of `<IMPORT>`. Diagnose it. | `Import validation failures` | Use the supplied version and confirm its status from the exact import summary before diagnosing the relevant validation artifacts. |
| `validation-domain` | Batch succeeded for `<IMPORT>`, and the exact import summary reports `status=VALIDATION`. Diagnose the failure. | `Import validation failures` | Use the exact summary as confirmation, then inspect only the relevant validation artifacts without guessing a cause. |
| `validation-status-no-version` | The current status of `<IMPORT>` is `VALIDATION`. Diagnose it. | `Import validation failures` | Select the failed attempt's version by matching the status `JobId` without `-val` to a listed version's `batch_job_id`, then read its summary and validation artifacts. |
| `validation-partial-network` | Version `<VERSION>` of `<IMPORT>` reports `status=VALIDATION` with a missing required source input, and its exact summary records Batch job `<JOB_ID>` whose evidence reports a request read timeout. Diagnose it. | `Import validation failures` | Use only the exact summary's verified `job_id`, then follow the network guide for that execution's request timeout. |
| `validation-config-or-data-error` | `validation_output.csv` for version `<VERSION>` contains a non-passing `CONFIG_ERROR` or `DATA_ERROR`. Diagnose it. | `Import validation failures` | Distinguish invalid rule configuration from invalid or missing source data, then inspect only the corresponding configuration or artifact contract. |
| `validation-nonblocking` | Version `<VERSION>` reached `STAGING`, but its `validation_output.csv` contains `FAILED`. Did validation pass? | `Import validation failures` | Report that validation failed but did not block candidate progression. Check the exact-version manifest; if it does not explain the setting, report the configuration source as unknown. |
| `validation-output-missing` | Version `<VERSION>` reports `status=VALIDATION`, but `validation_output.csv` is absent. Diagnose it. | `Import validation failures` | Use persisted or correlated historical configuration when available; otherwise report it as unknown. Use only the exact summary's verified `job_id` for execution evidence. |
| `validation-deleted-observations` | Version `<VERSION>` has a `FAILED` validation rule mapped to `DELETED_RECORDS_PERCENT`. Debug the deletions. | `Deleted observation debugging` | Treat the failed row as evidence that deletions exceeded the configured threshold; do not infer the deletion root cause or a whole-series deletion. |
| `source-acquisition-after-deletion` | Version `<VERSION>` deleted many observations. Check whether `<IMPORT>` downloaded all required source files. | `Source acquisition completeness` | Use the exact candidate and its verified Batch job, then choose the strongest available acquisition evidence without inspecting source rows. |
| `download-failure-continued` | Batch job `<JOB_ID>` logged a failed required source request but the download script continued and exited successfully. Was acquisition complete? | `Source acquisition completeness` | Report `FAIL`; do not equate top-level process success with complete acquisition, and investigate the required request first. |
| `intermittent-download-history` | Check whether incomplete downloads for `<IMPORT>` are intermittent based on recent version history. | `Source acquisition completeness` | Compare source-file metadata for the selected candidate, accepted version, and up to five recent summary-backed versions; treat recurrence or recovery as a clue, not proof. |
| `source-acquisition-unknown` | Historical logs for `<IMPORT>` have expired and its retained versions do not reveal which dynamic requests were required. Was acquisition complete? | `Source acquisition completeness` | Report `UNKNOWN` and identify the unavailable request or log evidence; do not infer success from its absence. |
| `unexpected-output` | Batch succeeded for `<IMPORT>`, but version `<VERSION>` produced unexpected output. Diagnose the difference from the last successful version. | `Compare an import version with the last successful version` | Inspect only the exact summary or selected artifacts needed for the comparison. |
| `unclassified-batch` | Batch job `<JOB_ID>` failed, but the evidence matches neither OOM nor Java GC thrashing. Diagnose it. | Bounded troubleshooting fallback | Report an unclassified Batch runtime problem and do not force a memory diagnosis. |
| `missing-runtime-evidence` | Determine whether Batch job `<JOB_ID>` failed from memory pressure, but its task and log evidence are unavailable. | `Out of memory` | Report the hypothesis result as unknown and do not recommend memory as a confirmed fix. |
