# BigQuery ET status operations

- [Query the current import-status snapshot](#query-the-current-import-status-snapshot)
- [List import status history](#list-import-status-history)

The import pipeline records every ET status event in the `ImportHistory`
table. The `ImportSummary` view returns the latest event for each import. Both
are in the BigQuery project and dataset of the effective environment. Both
store the manifest `import_name`, not the absolute import name.

Validate all substituted values first. Project and dataset values must match
`^[A-Za-z0-9][A-Za-z0-9._-]*$`. Import names must match `^[A-Za-z0-9_-]+$`.
Timestamps must be UTC RFC3339 with start before end. A status value must
match `^[A-Z_]+$`. Limits must be integers from 1 through 100. Pass every
value other than project and dataset through `--parameter`. Never insert
prompt text into SQL, and run `SELECT` statements only.

## Status values

`ImportSummary.State` and `ImportHistory.Status` hold the same values.
`ImportSummary.LatestVersion` and `ImportHistory.Version` hold the recorded
version.

| Value | Meaning | Recorded version |
|---|---|---|
| `STAGING` | The attempt's version was accepted as the current ET output. | The accepted version. |
| `SKIP` | The attempt produced no data change. The current ET output is unchanged. | The version that stays current, not the attempt's candidate. |
| `VALIDATION` | The validation job failed. The current ET output is unchanged. | The import prefix; no version. |
| `FAILURE` | The import job failed, or acceptance was rejected. The current ET output is unchanged. | The import prefix or the rejected version; never an accepted version. |
| `INACTIVE` | The import was marked inactive. | Not a version of the import. |

Report any other value as returned.

A recorded version has the form
`gs://<bucket>/<gcs_object_prefix>/<version>/*/genmcf/*.mcf*`. The version is
the path segment after the import prefix. For the candidate version of a
`SKIP`, `VALIDATION`, or `FAILURE` attempt, use
[List recent import versions](gcs.md#list-recent-import-versions).

## Query the current import-status snapshot

### Use when

The latest recorded ET status is needed for one import, or a bounded query
must find imports whose latest status changed in a time window. The snapshot
is the result of the last attempt that recorded an event. A running attempt
has no event yet, so the snapshot can describe the attempt before it.

### Required inputs

BigQuery project and dataset from the effective environment, plus the inputs
for exactly one query form:

- exact import: the manifest `import_name`;
- current snapshots: inclusive UTC start, exclusive UTC end, result limit, and
  optional exact `State`.

### Clarify when

The query form, environment, import identity, time window, state, or limit is
unresolved or conflicting.

### Read-only operation

For one import:

```bash
bq query \
  --project_id='<PROJECT>' \
  --use_legacy_sql=false \
  --format=json \
  --max_rows=1 \
  --parameter='import_name:STRING:<IMPORT_NAME>' \
  'SELECT ImportName, State, LatestVersion, JobId, StatusUpdateTimestamp, DataImportTimestamp, ExecutionTime, DataVolume, NextRefreshTimestamp FROM `<PROJECT>.<DATASET>.ImportSummary` WHERE ImportName = @import_name LIMIT 1'
```

For current snapshots updated in a bounded window, request one extra row to
detect truncation:

```bash
bq query \
  --project_id='<PROJECT>' \
  --use_legacy_sql=false \
  --format=json \
  --max_rows=<LIMIT_PLUS_ONE> \
  --parameter='start:TIMESTAMP:<START_RFC3339_UTC>' \
  --parameter='end:TIMESTAMP:<END_RFC3339_UTC>' \
  --parameter='row_limit:INT64:<LIMIT_PLUS_ONE>' \
  'SELECT ImportName, State, LatestVersion, JobId, StatusUpdateTimestamp, DataImportTimestamp, ExecutionTime, DataVolume, NextRefreshTimestamp FROM `<PROJECT>.<DATASET>.ImportSummary` WHERE StatusUpdateTimestamp >= @start AND StatusUpdateTimestamp < @end ORDER BY StatusUpdateTimestamp DESC, ImportName LIMIT @row_limit'
```

For an exact state filter, add `--parameter='state:STRING:<STATE>'` and the
predicate `AND State = @state` immediately before `ORDER BY`. Do not run a
state-only query without the UTC window.

### Preferred invocation

Use the exact-import query for current status. Use the bounded query for
questions such as "which imports are currently failed and were updated in the
last week." If no bounds are given, use production, the previous seven days,
and at most 100 returned rows.

These are current rows, not historical events. An import that failed and later
changed state no longer appears as failed. For events in a window, use
[List import status history](#list-import-status-history).

Interpret the columns as follows:

- `State` and `LatestVersion`: read them with [Status values](#status-values).
- `JobId`: the exact Batch job ID of the import job. For `VALIDATION` it is
  the validation job, whose ID ends in `-val`. It can be null.
- `StatusUpdateTimestamp`: the time of the latest event.
- `DataImportTimestamp`: the time of the latest `STAGING` event.
- `NextRefreshTimestamp`: computed from the manifest cron when the event was
  written. For the deployed schedule, use
  [Describe an import DAG](airflow.md#describe-an-import-dag).

To learn whether an attempt is running now, use
[List recent DAG runs](airflow.md#list-recent-dag-runs). Open a linked GCS,
Airflow, or Batch operation only if the requested fact requires that
additional operation; never run it automatically.

### Expected output

Separate fields for `current_status` (raw `State`), Batch `job_id`, recorded
version, status-update time, data-import time, execution time, data volume,
and next refresh. Report an import without a row as having no recorded status
event, not as failed.

### Required bounds

The exact-import query returns at most one row. An across-import query
requires a start-inclusive, end-exclusive UTC window and returns at most 100
requested rows. Query `LIMIT_PLUS_ONE`, return only `LIMIT`, and report
truncation when the extra row exists.

### Evidence to retain

Project, dataset, and view; query purpose; exact import name or UTC bounds;
requested limit; truncation; `current_status`; `JobId`; `LatestVersion`;
`StatusUpdateTimestamp`; and `DataImportTimestamp`.

### Common failures

Permission denied, authentication blocked by an access policy, schema drift,
invalid parameter value, or no row for the import.

### Related repository sources

The [status schema](../../../../import-automation/helper/clients/schema.sql),
the [import helper routes](../../../../import-automation/helper/routes/imports.py),
[import evidence flow](import-evidence-flow.md),
[Airflow operations](airflow.md), [GCS operations](gcs.md), and
[Cloud Batch operations](batch.md).

## List import status history

### Use when

ET status events are needed for one import, or across imports, in a time
window: attempt history, failures in a period, or the DAG run and Batch job
behind an event.

### Required inputs

BigQuery project and dataset from the effective environment; inclusive UTC
start; exclusive UTC end; result limit; and optionally the manifest
`import_name` and an exact `Status`.

### Clarify when

The environment, import identity, time window, status, or limit is unresolved
or conflicting.

### Read-only operation

```bash
bq query \
  --project_id='<PROJECT>' \
  --use_legacy_sql=false \
  --format=json \
  --max_rows=<LIMIT_PLUS_ONE> \
  --parameter='start:TIMESTAMP:<START_RFC3339_UTC>' \
  --parameter='end:TIMESTAMP:<END_RFC3339_UTC>' \
  --parameter='row_limit:INT64:<LIMIT_PLUS_ONE>' \
  'SELECT ImportName, Status, Version, JobId, UpdateTimestamp, ExecutionTime, DataVolume, NextRefreshTimestamp, REGEXP_EXTRACT(Comment, r"^import-workflow:(\S+)") AS DagRunId FROM `<PROJECT>.<DATASET>.ImportHistory` WHERE UpdateTimestamp >= @start AND UpdateTimestamp < @end ORDER BY UpdateTimestamp DESC, ImportName LIMIT @row_limit'
```

For one import, add `--parameter='import_name:STRING:<IMPORT_NAME>'` and the
predicate `AND ImportName = @import_name`. For one status, add
`--parameter='status:STRING:<STATUS>'` and the predicate
`AND Status = @status`. Add each predicate immediately before `ORDER BY`.

### Preferred invocation

Run the query once. If no window is given, use the previous 30 days for one
import and the previous seven days across imports, with at most 100 returned
rows.

Each row is one status event. An attempt normally records one event when it
ends. An attempt that is still running, or that stopped without recording an
event, has no row. For every run, including those, use
[List recent DAG runs](airflow.md#list-recent-dag-runs).

`DagRunId` is the exact DAG run ID. It is present on events written by the
version-update task and null on events written when a job fails. To join a
null-`DagRunId` event to a run, compare its `JobId` with the IDs from
[Derive the Batch job IDs of one DAG run](airflow.md#derive-the-batch-job-ids-of-one-dag-run).
The query never returns the free-text `Comment` column.

### Expected output

Bounded events, newest first, with status, recorded version, Batch `job_id`,
event time, execution time, data volume, and `DagRunId`.

### Required bounds

A start-inclusive, end-exclusive UTC window is required. Return at most 100
requested rows. Query `LIMIT_PLUS_ONE`, return only `LIMIT`, and report
truncation when the extra row exists.

### Evidence to retain

Project, dataset, and table; UTC bounds; filters; requested limit; truncation;
and the event fields used in the answer.

### Common failures

Permission denied, authentication blocked by an access policy, schema drift,
invalid parameter value, or no event in the window. No event in the window
does not prove that no attempt ran.

### Related repository sources

The [status schema](../../../../import-automation/helper/clients/schema.sql)
and [import evidence flow](import-evidence-flow.md).
