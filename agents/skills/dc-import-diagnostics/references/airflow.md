# Airflow operations

- [Describe an import DAG](#describe-an-import-dag)
- [List recent DAG runs](#list-recent-dag-runs)
- [List task instances for one DAG run](#list-task-instances-for-one-dag-run)
- [Derive the Batch job IDs of one DAG run](#derive-the-batch-job-ids-of-one-dag-run)
- [Read the deployed catalog entry](#read-the-deployed-catalog-entry)

Each import has one Airflow DAG in the Cloud Composer environment of the
effective environment. The DAG ID is the manifest `import_name`. Read Airflow
only through `GET` requests to the REST API of the configured webserver URL.
Never send a request that changes Airflow, and never run Airflow CLI commands
through `gcloud composer`.

Validate substituted values first. The webserver URL must match
`^https://[a-z0-9-]+\.composer\.googleusercontent\.com$`; never send the
access token to another host. The DAG bucket must match
`^[a-z0-9][a-z0-9._-]*$`. DAG IDs must match `^[A-Za-z0-9_-]+$`. DAG run IDs
must match `^[A-Za-z0-9_:+.-]+$`. Timestamps must be UTC RFC3339 with start
before end. Limits must be integers in the range each operation states.

## Request form

Every REST operation below gives a `<PATH>` and a `jq` `<PROJECTION>` for this
request. Feed the access token to `curl` through standard input; never print
or persist it:

```bash
(gcloud auth application-default print-access-token 2>/dev/null || gcloud auth print-access-token) | \
  sed -e 's/^/header = "Authorization: Bearer /' -e 's/$/"/' | \
  curl --config - \
    --fail-with-body \
    --silent \
    --show-error \
    --url '<WEBSERVER_URL><PATH>' | \
  jq '<PROJECTION>'
```

On a 401 or 403 response, report the missing access and stop. Do not try the
Airflow UI, the Airflow CLI, or other credentials.

## Describe an import DAG

### Use when

Checking whether an import has a deployed DAG, its deployed schedule, whether
it is paused, or when its next scheduled run starts.

### Required inputs

Manifest `import_name`, absolute import name, and the Airflow webserver URL
from the effective environment.

### Clarify when

A required input is missing or explicit prompt values conflict.

### Read-only operation

```text
<PATH>       = /api/v2/dags/<DAG_ID>
<PROJECTION> = {dag_id, description, is_paused, is_stale, has_import_errors,
                timetable_summary, timetable_description,
                next_dagrun_logical_date, next_dagrun_run_after,
                last_parsed_time, tags: [.tags[].name]}
```

### Preferred invocation

Run the request once. Require `description` to end with the resolved absolute
import name. Report an identity mismatch and stop if it does not.

- `timetable_summary` is the deployed cron. A difference from the manifest
  `cron_schedule` means the deployed catalog and the checkout differ; report
  both values.
- `is_paused` true means no scheduled run starts. It can differ from the
  manifest `disable_import_workflow` value in both directions.
- `next_dagrun_run_after`, when present, is the start of the next scheduled
  run.
- `is_stale` true means Airflow no longer finds the DAG in the deployed DAG
  files.
- The `scheduled` or `manual` tag shows whether the deployed catalog entry has
  a cron schedule.

A 404 response means the import has no DAG: it is excluded by
`exclude_import_workflow`, it is not in the deployed catalog, or the name is
wrong. Record that and continue. Do not search for a similarly named DAG.

### Expected output

Allowlisted DAG identity, schedule, paused state, next run, parse state, and
tags.

### Required bounds

Describe exactly one named DAG. Never list every DAG.

### Evidence to retain

Webserver URL, DAG ID, description match, paused state, deployed schedule,
next run, and observation time.

### Common failures

No DAG (404), missing access (401 or 403), paused DAG, DAG import errors,
identity mismatch, or schedule drift from the manifest.

## List recent DAG runs

### Use when

The runs of one import are needed: the latest run, a run in progress, whether
a scheduled run started, or every run in a time window.

### Required inputs

Manifest `import_name`, the Airflow webserver URL, a result limit, and
optionally an inclusive UTC start and exclusive UTC end.

### Clarify when

The import identity, limit, or time window is unresolved or conflicting.

### Read-only operation

```text
<PATH>       = /api/v2/dags/<DAG_ID>/dagRuns?limit=<LIMIT>&order_by=-run_after
<PROJECTION> = {total_entries,
                dag_runs: [.dag_runs[]
                  | {dag_run_id, state, run_type, triggered_by, logical_date,
                     run_after, start_date, end_date,
                     conf: (.conf // {}
                            | with_entries(select(.key | test("^skip"))))}]}
```

For a time window, append
`&run_after_gte=<START_RFC3339_UTC>&run_after_lt=<END_RFC3339_UTC>` to the
path.

### Preferred invocation

Run the request once. Runs are returned newest first. If no limit is given,
use 10.

- A `queued` or `running` run is an attempt in progress. It has no ET status
  event yet.
- A `success` run means every task succeeded or was skipped. It does not prove
  that a version was accepted; read the ET status for that.
- For a `failed` run, use
  [List task instances for one DAG run](#list-task-instances-for-one-dag-run).
- The projection keeps only the `skip*` keys of the run's `conf`. Never print
  the complete `conf`. An empty `conf` means the run used the DAG defaults.

A run older than the history Airflow retains is absent. Do not treat an
absent run as proof that no attempt occurred.

### Expected output

`total_entries` and bounded runs with run ID, state, run type, trigger,
logical date, start and end times, and the `skip*` settings.

### Required bounds

One DAG. A limit from 1 through 100. Report truncation when `total_entries`
exceeds the number of returned runs.

### Evidence to retain

Webserver URL, DAG ID, limit, UTC bounds when used, truncation, and the run
fields used in the answer.

### Common failures

No DAG (404), missing access (401 or 403), no run in the window, or more runs
than the limit.

## List task instances for one DAG run

### Use when

One exact DAG run must be inspected: which task failed, is running, or was
skipped.

### Required inputs

Manifest `import_name`, the Airflow webserver URL, and an exact DAG run ID
returned by [List recent DAG runs](#list-recent-dag-runs) or by the
`DagRunId` of a status event.

### Clarify when

The DAG run ID is missing or was not returned by selected evidence.

### Read-only operation

A DAG run ID contains `:` and `+`. Percent-encode it first:

```bash
jq -rn --arg id '<DAG_RUN_ID>' '$id | @uri'
```

```text
<PATH>       = /api/v2/dags/<DAG_ID>/dagRuns/<URL_ENCODED_DAG_RUN_ID>/taskInstances?limit=30
<PROJECTION> = {total_entries,
                task_instances: [.task_instances[]
                  | {task_id, state, try_number, operator, start_date,
                     end_date, duration}]}
```

### Preferred invocation

Run the request once. Report tasks in the order of
[DAG tasks](../../../common/references/import-automation/architecture.md#dag-tasks),
which also explains each task and when it is skipped.

- The first task in state `failed` is where the attempt stopped. Later tasks
  are `upstream_failed`.
- When `run_import_job` or `run_validation_job` failed or is running, inspect
  its exact Batch job. Task logs are not read through this operation.
- Report the states of the ingestion tasks as Airflow evidence only. Loader
  and serving state are out of scope.

### Expected output

Every task of the run with state, try number, operator, start and end times,
and duration.

### Required bounds

One exact DAG run. A run has fewer than 30 tasks; report truncation when
`total_entries` exceeds the number of returned tasks.

### Evidence to retain

Webserver URL, DAG ID, exact DAG run ID, and the task states used in the
answer.

### Common failures

Unknown DAG or run (404), missing access (401 or 403), or a run ID that was
not percent-encoded.

## Derive the Batch job IDs of one DAG run

### Use when

The import or validation Batch job of one exact DAG run must be inspected, and
no status event or import summary records its job ID. This is normal for a
run that is still in progress.

### Required inputs

Manifest `import_name` and the `logical_date` of one exact DAG run returned by
[List recent DAG runs](#list-recent-dag-runs).

### Clarify when

The run's `logical_date` is null.

### Read-only operation

```text
import job ID     = <name>-<epoch>
validation job ID = <import job ID cut to 58 characters, trailing "-" removed>-val

<name>  = the first 50 characters of the import_name, lowercased, with every
          character outside a-z, 0-9, and "-" replaced by "-", and leading
          and trailing "-" removed
<epoch> = the run's logical_date as UTC epoch seconds
```

When the import job ID does not start with a letter, it is prefixed with
`job-` and cut to 63 characters.

Compute `<epoch>` from the returned `logical_date`:

```bash
jq -rn --arg d '<LOGICAL_DATE>' '$d | sub("\\.[0-9]+"; "") | fromdateiso8601'
```

### Preferred invocation

Prefer a recorded job ID: the `JobId` of a status event whose `DagRunId`
equals the run ID, or the `job_id` of the run's import summary. Derive an ID
only when neither exists.

Label a derived ID as derived. Confirm it with
[Describe one Batch job](batch.md#describe-one-batch-job) and require the
job's import identity to equal the absolute import name. A run triggered with
its own job ID in `conf` does not follow this rule. If the exact job is not
found, report the job ID as unknown. Do not list Batch jobs.

### Expected output

The derived import and validation job IDs, labeled as derived, and whether
each was confirmed.

### Required bounds

One exact DAG run. At most two derived IDs.

### Evidence to retain

DAG run ID, `logical_date`, the derived IDs, and the confirmation result.

### Related repository sources

`generate_job_id` and `resolve_workflow_context` in the
[import workflow](../../../../import-automation/workflow/import_automation_workflow.py).

## Read the deployed catalog entry

### Use when

The configuration that Airflow deployed for one import must be compared with
the manifest in the checkout: the schedule, `config_override`, or
`resource_limits`.

### Required inputs

Manifest `import_name` and the DAG bucket from the effective environment.

### Clarify when

A required input is missing or explicit prompt values conflict.

### Read-only operation

```bash
gcloud storage cat \
  'gs://<DAGS_BUCKET>/dags/datacommons_airflow/imports_catalog.json' | \
jq --arg id '<DAG_ID>' \
  '[.[] | select(.dag_id == $id)
    | {dag_id, full_import_name, script_dir, cron_schedule, config_override,
       resource_limits, category}]'
```

### Preferred invocation

Read the one catalog object once. Require `full_import_name` to equal the
resolved absolute import name. An empty result means the import is not in the
deployed catalog. The catalog is deployed configuration, not live state: read
the paused state and the next run from the DAG.

### Expected output

At most one catalog entry, without curator addresses.

### Required bounds

Read one exact object. Never list the DAG bucket.

### Evidence to retain

Exact object URI, the entry fields used, and observation time.

### Common failures

Permission denied, missing object, no entry for the import, or an identity
mismatch.

### Related repository sources

The [catalog builder](../../../../import-automation/workflow/build_manifest_catalog.py)
and [DAG factory](../../../../import-automation/workflow/import_dags_factory.py).
