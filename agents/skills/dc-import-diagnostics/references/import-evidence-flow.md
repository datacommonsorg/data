# Import evidence flow

Use this reference when a runtime question requires current status, attempt
history, recent versions, GCS evidence, or an exact Batch resource. It
explains how to navigate evidence; linked operation sections own the commands
and bounds.

## Resolve the repository identity

Use the [repository import-list reference](imports.md) and
retain the selected `import_name`, `absolute_import_name`, `manifest_path`,
`import_directory`, `gcs_object_prefix`, and configured cron fields.

```text
import_name:
  CensusCountyBusinessPatterns

absolute_import_name:
  scripts/census_county_business_patterns:CensusCountyBusinessPatterns

gcs_object_prefix:
  scripts/census_county_business_patterns/CensusCountyBusinessPatterns
```

The Airflow DAG ID and the BigQuery status tables use the `import_name`.

## Resolve cloud coordinates only when needed

Follow [environment resolution](environment-resolution.md) to obtain the GCS
client project and output bucket, BigQuery project and dataset, Airflow
webserver URL and DAG bucket, and Batch project/location used by the selected
operation.

```text
gcs_import_base_uri =
  gs://<output_bucket>/<gcs_object_prefix>

gcs_version_uri =
  <gcs_import_base_uri>/<version>
```

`gcs_object_prefix` is bucket-relative and is not a complete GCS URI. Always
prepend the effective environment's output bucket. Do not interpret `scripts`
or `statvar_imports` as a bucket name.

Normally use the exact `gcs_version_uri` returned by the bounded summary-list
helper. Construct it only when an exact version was supplied separately.

## Choose the evidence branch

| Requested fact | Starting evidence |
|---|---|
| Current status, its recorded version, Batch ID, or timestamps | [BigQuery `ImportSummary`](bigquery.md) |
| Imports currently in a selected state and updated in a window | [Bounded `ImportSummary` query](bigquery.md) |
| Status events or attempt history in a window | [BigQuery `ImportHistory`](bigquery.md) |
| Deployed schedule, paused state, or next scheduled run | [Import DAG](airflow.md) |
| Runs of an import, including a run in progress | [DAG runs](airflow.md) |
| Which task of one run failed, is running, or was skipped | [Task instances](airflow.md) |
| Recent versions that produced an import summary | [List recent import versions](gcs.md) |
| Classification or metrics for one version | [Exact `import_summary.json`](gcs.md) |
| Last successful or accepted version | [Find the last successful import version](gcs.md) |
| Technical state or logs | [Exact Batch job](batch.md) selected through an identifier returned by existing evidence |

Follow only an exact identifier returned by the selected evidence, or a Batch
job ID derived for one exact DAG run as the [Airflow reference](airflow.md)
describes. Do not list Batch jobs to discover a missing run.

## Follow one attempt across systems

```text
status event (ImportHistory)
  DagRunId -> DAG run -> task instances
  JobId    -> Batch job (the validation job when the ID ends in -val)
  Version  -> GCS version (STAGING and SKIP only)

DAG run without a status event (for example, still running)
  logical_date -> derived Batch job IDs -> confirm with the exact Batch job

GCS import summary
  job_id -> import Batch job
```

## Compare an import version with the last successful version

1. Use an exact version supplied or selected by the user. Otherwise, read the
   current status and take the version from
   [List recent import versions](gcs.md) whose `batch_job_id` equals the
   status `JobId`. For a `VALIDATION` status, `JobId` is the validation job:
   remove `-val` and compare with the first 58 characters of `batch_job_id`.
2. If no listed version matches, report that a version comparison is
   unavailable. For a diagnostic request, continue with its available runtime
   evidence instead of substituting another version.
3. Use [Find the last successful import version](gcs.md). If it is the same
   version, report that the attempt's version is the accepted version.
4. Read only the exact summaries or artifacts needed to compare the two
   versions, and label which evidence belongs to each version.

## Preserve evidence boundaries

`ImportSummary` returns one row per import: its latest ET status event. It is
the best starting point for current status, including a failure that produced
no GCS summary. It does not show an attempt that is still running.
`ImportHistory` holds every status event and is the starting point for attempt
history. An attempt that recorded no event appears only as a DAG run.

Airflow DAG runs and task instances show orchestration state: that a run
started, and which task failed or was skipped. They do not classify a version.

GCS summaries represent finalized candidates, while Batch represents technical
state for one exact selected job. These sources answer different questions and
none establishes facts owned by another source.

Read the architecture overview for candidate classification, partial evidence,
acceptance, and eligibility for downstream loading. Read each linked operation
section for the exact fields and operational behavior of its evidence source.
