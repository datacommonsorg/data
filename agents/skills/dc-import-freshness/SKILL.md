---
name: dc-import-freshness
description: >-
  Decides whether one Data Commons import is fresh or stale, with
  upstream-vs-graph evidence and a license check. Use when asked if an import
  is fresh, stale, or up to date. For multiple imports, invoke once per import;
  for Cloud Batch or Airflow failures use dc-import-diagnostics.
---

# Is This Import Fresh?

Decide whether one import is `FRESH`, `STALE`, `UNKNOWN`, or `NOT_APPLICABLE`.
Back the answer with **evidence**: the latest value the source has published,
compared with the latest value Data Commons shows for the same StatVar and
place.

## Inputs

| Input | Resolution |
|---|---|
| `{import_name}` | Exact import name. Ask before any check if missing. |

## Guardrails

- Follow the CLI and GCP authentication setup in
  [dependency-setup.md](../../dependency-setup.md). Run everything with your own
  login. Do not use or impersonate a service account.
- Treat every resource (repository, BigQuery, GCS, external sites) as read-only.
- Read GCS key/secret objects (e.g., `api_key.json`) with
  `gcloud storage ls -l` metadata only. Probe external URLs credential-free with
  `probe_source_url.py`.
- Reuse the scripts in [scripts/README.md](scripts/README.md) and
  shared `util/`/`tools/` modules via `./agents/common/run_python.sh` rather
  than writing one-off Python scripts in `/tmp` or scratch folders. Check
  reusable gaps into `scripts/` with unit tests, or ask before writing an
  ad-hoc script.
- Verify Source Date against the primary agency. Record `UNKNOWN` only when an
  actual read or probe fails, and name the exact blocker. Keep the report
  schema fixed.

## Three Dates

Base the verdict on verified observation dates, not file `mtime` or
`latest_version.txt`:

- **Graph Date:** live production dates from
  `datcom-store.spanner_dc_graph_prod_DEFAULT.KeyValueStore`
  (`newest_graph_date`, `oldest_statvar_max_date`).
- **Artifact Date:** staged `MaxDate` in GCS
  `input*/genmcf/summary_report.csv`.
- **Source Date:** latest observation period published by the **primary
  official agency**.

Dates in `provenance.mcf` and its live graph copy are hints, because they are
declared by hand and often missing. Use them when present, and report any that
disagree with the verified dates:

- `latestObservationDate`: cross-check against Graph Date.
- `importedSourceReleaseDate`, `lastDataRefreshDate`: when the import last
  picked up data.
- `nextSourceReleaseDate`, with `sourceReleaseFrequency`: whether a new release
  is due.

## Verdict

**Fresh?** compares Graph Date with Source Date and nothing else:

| Verdict | Rule |
|---|---|
| `FRESH` | Graph Date matches Source Date (or the final archived release) for every StatVar the source still publishes. Ignore forecasts and placeholder dates (invalid dates such as year `3120`). |
| `STALE` | Graph Date lags Source Date for at least one StatVar the source still publishes. |
| `UNKNOWN` | Graph Date or Source Date could not be read. |
| `NOT_APPLICABLE` | Disabled, `INACTIVE`, wiped out, consolidated, or a static `PLACE`/`ENTITY` import without dated observations. |

**Cause** explains a `STALE` verdict (leave it empty otherwise):

| Cause | Signal |
|---|---|
| `PIPELINE_BLOCKED` | ET `State` is `VALIDATION` or `FAILURE`. |
| `PROMOTION_LAG` | ET `State` is `STAGING` or `SKIP`, and Artifact Date is newer than Graph Date (Spanner `ImportVersionHistory.Version` is behind `ImportSummary.LatestVersion`, e.g., when `skip_prod_ingestion` is on). |
| `SCRIPT_OR_URL_ISSUE` | Frozen/hardcoded URL, year-loop bug, PVMap/config/metadata year cap, date-parsing bug, or lagging configured mirror. |
| `NOT_YET_PULLED` | Pipeline healthy and URL dynamic, but the newer release has not been picked up yet (e.g., cron timing). |
| `OTHER` | None of the above; explain in `Why`. |

## Steps

### 1. Read the manifest, `provenance.mcf`, URLs, and code traps

```bash
./agents/common/run_python.sh \
  agents/skills/dc-import-freshness/scripts/extract_import_urls.py \
  --repo_root . --import_name '{import_name}'
```

The script extracts literal URLs hardcoded in the import's scripts/configs
(`code_http_urls`) and parses `provenance.mcf` into `provenance_mcf_fields`.
Read `provenance.mcf` (when present), `README.md`, the download scripts (for
URLs built dynamically or scraped at runtime), and external GCS configs
(`gcloud storage cat gs://unresolved_mcf/...`).

The import's own download script (listed under `scripts` in its
`manifest.json`) should keep `sourceDataUrl` in step with the URL it fetches.
Flag a `sourceDataUrl` that differs from the fetched URL or pins an old year.

Check every pattern in [corner_cases.md §1–2](references/corner_cases.md), then
record `URL Status`:

| URL Status | Meaning |
|---|---|
| `OK_DYNAMIC` | The import fetches the latest data. |
| `HARDCODED_STALE_URL` | The script or config pins an old URL or year. |
| `BROKEN_OR_MOVED` | The URL fails or the data has moved. |
| `MANUAL_OR_MIRROR` | The import reads hand-staged files or a secondary copy. |
| `STALE_KG_METADATA` | The import fetches the right URL, but the `url` or `sourceDataUrl` stored in the live graph is outdated or wrong. |
| `EXTERNAL_OR_UNKNOWN` | The import is not in `datacommonsorg/data`; continue with Step 2. |

If the verdict is clearly `NOT_APPLICABLE` here (disabled or static import),
skip to Step 5.

**Done when** manifest flags, `provenance.mcf` fields, acquisition method,
runtime URLs, and `URL Status` are recorded.

### 2. Read the live graph

Run the queries in [bq_queries.md](references/bq_queries.md), starting with
"Latest dates in the graph", which returns the `{prov_id}` that others need. Its
table says when each one applies. Compare the URLs stored in the graph
(including `descriptionUrl`, which links to the source's metadata) against local
`provenance.mcf` and flag outdated or wrong ones as `STALE_KG_METADATA`.

If "Latest dates in the graph" returns no rows, the graph has no dated data for
this import. Check the name in `manifest.json`, then use the pipeline status to
decide:

- Inactive, a static import without dates, or an import that writes to its own
  BigQuery table instead of the graph: `NOT_APPLICABLE`.
- "Last load into the graph" also returns no rows: `STALE`. Set the cause from
  `State`, and write "not in the graph" as the Data Commons side of the
  evidence.
- Anything else: `UNKNOWN`, with what you found.

**Done when** Graph Date, ET `State`, Spanner `Version`, KG metadata, and top 2
StatVars are recorded.

### 3. Confirm Source Date and gather evidence

1. Probe runtime URLs (pass `--workers` for multiple URLs). An `HTTP 200`/`206`
   on a frozen old-year URL is a silent staleness trap, not proof of freshness:

   ```bash
   ./agents/common/run_python.sh \
     agents/skills/dc-import-freshness/scripts/probe_source_url.py \
     '{url_1}' '{url_2}'
   ```

2. Find the Source Date at the primary official agency, searching on the top
   StatVars.
   - **Direct data URLs only:** record the downloadable file, queryable table,
     or API endpoint (e.g., `https://wonder.cdc.gov/ucd-icd10-expanded.html`)
     rather than a metadata page or PDF brief (e.g., `db581.htm`). Cite a PDF
     or metadata page only as secondary evidence when no direct URL exists.
   - **Same-party mirrors:** if the publisher serves the same dataset across
     multiple endpoints (e.g., GitHub mirror, S3, API, portal) and the
     configured endpoint lags, flag it to switch.
   - **URL-move triage:** when an upstream URL moves, note in the details table
     whether it is a **new domain** (requires a new provenance chain up to
     `Source`) or a **same-domain** structural change (assess whether the new
     dataset is a superset, subset, or new survey, and whether to keep the old
     dataset as a historical archive while auto-refreshing the new one).
3. Gather **evidence** for one StatVar and place. For `STALE`, pick a StatVar
   that lags:
   - **Upstream:** `(indicator, date, place, value)` read from the live data
     file, API response, or official table, with its URL. Download the file with
     the existing script, then search the downloaded copy for the latest rows:

     ```bash
     ./agents/common/run_python.sh util/download_util_script.py \
       --download_url='{url}' --output_folder='/tmp/{import_name}'
     ```

   - **Data Commons:** the latest date and value for the same StatVar and place
     from "Latest values for one place". If the verdict came from somewhere else
     (e.g., a GCS artifact, KG metadata, or config file), cite that source too.
4. Before setting the verdict, check every pattern in
   [corner_cases.md §3–5](references/corner_cases.md).

**Done when** the verdict is set and backed by evidence (or, for `UNKNOWN`, the
exact blocker).

### 4. Find the cause (STALE only)

Read the pipeline status, then inspect the staged artifacts for the latest
version with `gcloud storage cat '{gcs_file}'`:

- `gs://{output_bucket}/{gcs_prefix}/{version}/input*/genmcf/summary_report.csv`
  for Artifact Date.
- `input*/validation/validation_output.csv` for the exact failed rule. For a
  `FAILURE`, use the `JobId` from the pipeline status with
  `dc-import-diagnostics` to find the error.
- When a newer upstream file or changed URL exists, diff headers against the
  prior GCS dump (or use `tools/import_differ/` across output versions) to spot
  added, dropped, or renamed columns, and note the result in the details table:

  ```bash
  ./agents/common/run_python.sh \
    agents/skills/dc-import-freshness/scripts/diff_headers.py \
    --old 'gs://{prior_file}' --new '{newer_upstream_url}'
  ```

Combine with the Step 1 code findings to pick one Cause.

**Done when** Cause is set with a file, rule, header diff, or query result that
shows it.

### 5. Check the license

Run the [dc-import-license](../dc-import-license/SKILL.md) skill for
`{import_name}`. Every run includes this step.

**Done when** `License Status` is returned with a live citation or an exact
blocker.

### 6. Report

Lead with the answer:

```markdown
## {import_name}: STALE (cause: SCRIPT_OR_URL_ISSUE)

| | |
|---|---|
| **Evidence** | Upstream: `Count_Person`, `country/JPN`, 2025 = 123,456,789 ([e-Stat](https://...)) · Data Commons: latest 2020 = 126,146,099 |
| **Why** | One sentence; cite `file:line` for code causes. |
| **Latest data** | Data Commons (Graph Date): 2020 · Staged in GCS (Artifact Date): 2020 · Source (Source Date): 2025 |
| **Last pipeline run** | `SKIP` (no new data found) on 2026-12-20 |
| **URL mismatch** | Live graph: https://... · Import script: https://... |
| **License** | `COMPATIBLE` ([terms](https://...)) |
| **Fix** | One line. |
```

Include **URL mismatch** whenever two URLs that should agree do not (script,
`provenance.mcf`, live graph, or the source's current URL). Give both URLs in
full and label each with where it came from. Omit the row otherwise.

Follow with a details table: `Prov ID`, `Manifest Path`, `Automation Type`,
`URL Status`, runtime and KG `sourceDataUrl`, StatVars checked, and corner cases
hit (including header diffs and URL-move triage). Briefly define non-obvious
terms (`mirror lag`, `SKIP`, `STAGING`) when used.

For `FRESH`, still show evidence. For `UNKNOWN`, put the exact blocker in
**Evidence**.

**Done when** every row that applies is filled in with working links.
