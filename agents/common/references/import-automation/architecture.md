# Import automation architecture

## Scope and ET boundary

This reference describes extraction and transformation (ET): read source data,
transform and validate it, and produce Data Commons-compatible artifacts.
Loading an eligible artifact into the serving system is a separate pipeline.
The Airflow DAG run that performs ET also triggers that pipeline. Its ingestion
tasks appear in the run, but loader and serving state are out of scope.

One logical import is one selected specification in a repository
`manifest.json`. Its repository-relative manifest directory plus `import_name`
form the absolute import identity. The manifest defines repository intent;
editing it does not prove that a schedule or runtime deployment changed.

## Core lifecycle

- An **ET attempt** is one run of the import's Airflow DAG. It can stop
  before producing a complete version.
- A **candidate ET version** is one version directory plus its exact
  `import_summary.json`, produced when an attempt reaches finalization.
- A **current ET output** (also called an accepted or promoted ET output) is an
  eligible candidate selected as the import's current ET result.
- **Eligible for downstream loading** means ET produced and accepted usable
  output. It does not mean the loader ran or serving data changed.

```text
ET attempt
  -> finalized candidate
       STAGING    -> eligible for acceptance -> current ET output
                                              -> eligible for downstream loading
       VALIDATION -> validation failed; current output unchanged
       SKIP       -> no meaningful change; current output unchanged

technical failure -> may stop before a version or summary exists
separate loader pipeline consumes eligible output (out of scope)
```

Acceptance is automatic ET behavior, not human approval. The current-output
pointer proves which version is current at read time.

The import job writes each summary with a preliminary `STAGING` status. The
validation job then overwrites that status with the final classification. A
`STAGING` summary shows eligibility only when the validation task of the same
DAG run succeeded or was skipped by configuration.

Successful Batch completion proves only the technical compute outcome. It does
not by itself prove that a version was accepted as the current ET output.

## Definition-to-run flow

```text
1. Define the import in Git
   manifest.json contains one or more import specifications.
   <directory-from-repository-root>:<import_name> is the absolute import name.

   example manifest:
     scripts/census_county_business_patterns/manifest.json
   example absolute import name:
     scripts/census_county_business_patterns:CensusCountyBusinessPatterns

2. Deploy the DAG
   a build step compiles every manifest.json into imports_catalog.json and
   syncs it, with the DAG code, to the Cloud Composer environment.
   Airflow registers one DAG per import specification. The DAG ID is the
   import_name, and cron_schedule becomes the DAG schedule.

3. Trigger an ET attempt
   the DAG schedule, or a manual trigger, starts one DAG run.
   a paused DAG starts no scheduled run.

4. Run the import job (task run_import_job)
   the task submits one Cloud Batch job and waits for it.
   the executor reads the selected manifest and source data and transforms
   the output. If finalization is reached, it writes a version directory and
   import_summary.json in GCS.

5. Validate and classify the candidate (task run_validation_job)
   the task submits a second Cloud Batch job and waits for it.
   the validator runs the differ and the validation rules against the current
   ET output, writes validation artifacts, and sets the summary status to
   STAGING, VALIDATION, or SKIP. A VALIDATION result fails the job.

6. Select the current ET output (task update_import_version)
   the task calls the import helper service, which checks the finalized
   summary. Only STAGING is eligible for acceptance; successful acceptance
   advances the current-output pointer, normally latest_version.txt.
   VALIDATION and SKIP leave it unchanged. The helper records the result as
   an ET status event in BigQuery.

7. Trigger downstream loading (out of scope)
   the remaining tasks trigger staging ingestion and then production
   ingestion of the accepted version, and wait for each.
```

There is one DAG per import specification, not one shared workflow. A DAG
exists only after a catalog that contains the import has been deployed.

## DAG tasks

| Order | Task | What it does | Skipped when |
|---|---|---|---|
| 1 | `run_import_job` | Submits the import Batch job and waits for it. | The run's `conf` sets `skipImportJob`. |
| 2 | `run_validation_job` | Submits the validation Batch job and waits for it. | `invoke_import_validation` is false, or the import job was skipped. |
| 3 | `update_import_version` | Accepts a `STAGING` candidate and records the ET status event. | Not skipped. |
| 4 | `trigger_staging_ingestion`, `wait_staging_ingestion` | Trigger staging ingestion and wait for it. | `skip_staging_ingestion` is true, or the version status does not allow ingestion. |
| 5 | `verify_golden_tests`, `await_human_approval` | Gate production ingestion. Present only for golden-test imports. | Not skipped. |
| 6 | `trigger_prod_ingestion`, `wait_prod_ingestion` | Trigger production ingestion and wait for it. | `skip_prod_ingestion` is true, the version status does not allow ingestion, or a gate failed. |
| 7 | `workflow_summary` | Fails the run when an earlier stage failed. | Not skipped. |

A failed task leaves every later task in the `upstream_failed` state. Tasks 4
to 6 belong to downstream loading: report their task states as Airflow
evidence, and do not infer loader or serving state from them.

These `config_override` keys change the DAG or its tasks:

| Key | Default | Effect |
|---|---|---|
| `exclude_import_workflow` | false | True creates no DAG for the import. |
| `disable_import_workflow` | false | True pauses the DAG when Airflow first creates it. The live paused state can differ. |
| `invoke_import_validation` | true | False skips the validation job. |
| `invoke_differ_tool` | true | False skips the differ in the validation job. |
| `ignore_validation_status` | false | True lets a candidate with a failed validation rule become `STAGING` or `SKIP`. |
| `enable_skip_status` | true | False classifies an unchanged candidate as `STAGING` instead of `SKIP`. |
| `skip_staging_ingestion` | false | True skips staging ingestion. |
| `skip_prod_ingestion` | false | True skips production ingestion. |

A run's `conf` can override the two ingestion keys for that run. A key is the
setting; the task states of a run show what happened. For any other key, read
`ExecutorConfig` in `import-automation/executor/app/configs.py`.

## Evidence is created at different points

Runtime records do not form one complete ledger:

- Airflow keeps one DAG run per ET attempt, with the state of each task. It
  shows how the attempt was triggered and which task failed or was skipped. It
  does not record import data facts.
- BigQuery `ImportHistory` is an append-only table of ET status events.
  `ImportSummary` is a view that returns the latest event per import. The
  pipeline writes an event when the import job or validation job fails and
  when `update_import_version` finishes, so a running attempt has no event
  yet.
- GCS version directories and summaries preserve finalized candidates.
  `latest_version.txt` normally identifies the current ET output.
- Batch records technical compute state for an exact known job ID.

Therefore, GCS history covers finalized versions, not all attempts. In
particular, a Batch failure before `import_summary.json` is written has no GCS
history entry. It appears as a failed task in the DAG run and as a `FAILURE`
status event. Do not interpret a missing summary as proof that no attempt
occurred.

## Resource cardinality

```text
per environment:          one Cloud Composer (Airflow) environment
per import specification: one DAG, unless excluded
per ET attempt:           one DAG run
per DAG run:              up to two Batch jobs: import and validation
per finalized candidate:  one GCS version directory and import_summary.json
per status change:        one ImportHistory event
per import:               one ImportSummary row when an event exists
```

## Evidence chain

| Layer | What it proves |
|---|---|
| Manifest | Versioned import definition and configured schedule intent |
| Airflow DAG | Deployed schedule and paused state, not ET completion |
| Airflow DAG run and task instances | One attempt: how it was triggered, and which tasks succeeded, failed, or were skipped |
| BigQuery `ImportHistory` | ET status events with the recorded version, Batch job ID, and DAG run ID when present |
| BigQuery `ImportSummary` | The latest status event per import; not history |
| Batch job/task | Technical compute request, state, resources, and task outcome for an exact job ID |
| Structured Batch logs | Bounded stage-level executor evidence for an exact job |
| GCS version and summary | Finalized candidate identity, classification, recorded ET linkage, and metrics |
| Current-output pointer | Which finalized candidate is the current ET output at read time |

Join systems only through exact identifiers returned by the selected evidence:

- The DAG ID equals the manifest `import_name`. Status events also use the
  `import_name`, not the absolute import name.
- A status event's `JobId` is an exact Batch job ID. The validation job ID is
  the import job ID, cut to 58 characters, plus `-val`.
- A status event written by `update_import_version` has a `Comment` that
  starts with `import-workflow:<DAG run ID>`.
- A summary's `job_id` is the import job ID.

Linked operational references define the valid fields. Do not correlate by
similar names or timestamps, and do not list Batch jobs to discover a missing
run.

## Sources of truth

- Use the repository manifest for versioned definition and configured schedule
  intent.
- Use the selected environment block plus explicit prompt overrides for cloud
  coordinates.
- Use the live Airflow DAG and DAG runs, BigQuery ET status, exact Batch
  resources, GCS, and structured logs for deployed or runtime facts.
- The repository's `import-automation/` code can explain DAG or helper
  behavior when that implementation detail is specifically needed. The
  deployed DAG code and live metadata remain runtime truth.
- Batch records the requested image URI. Historical source resolution is a
  separate debugging concern.

## Read details only when needed

- For version directories, summaries, pointer names, and historic data, read
  [artifact layout](artifact-layout.md).
- For exact import-definition fields, read the
  [manifest reference](manifest.md).

| Implementation question | Read on demand |
|---|---|
| How is a manifest turned into a scheduled DAG? | `import-automation/workflow/build_manifest_catalog.py` and `import_dags_factory.py` |
| What does each DAG task do, and how is a Batch job built? | `import-automation/workflow/import_automation_workflow.py` |
| How is a status event recorded and a version accepted? | `import-automation/helper/routes/imports.py` and `import-automation/helper/clients/schema.sql` |
| What happens inside the import job? | `import-automation/executor/main.py` and `import-automation/executor/app/executor/import_executor.py` |
| What happens inside the validation job? | `import-automation/validator/main.py` |
| How are versions, summaries, and pointers produced? | `import_executor.py` plus `artifact-layout.md` |

Read this code only for an internal orchestration question. It is not required
for repository lookup, schedule verification, current status, GCS versions, or
exact Batch inspection.
