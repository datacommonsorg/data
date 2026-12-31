# BLS QCEW (Quarterly Census of Employment and Wages)

Automated StatVar Processor import for `BLS_QCEW`, covering U.S. Bureau of Labor
Statistics (BLS) NAICS-based Quarterly Census of Employment and Wages data from
**2026 onward**.

## Source and Coverage

- **Landing page:** https://www.bls.gov/cew/downloadable-data-files.htm
  (table `cew_naics_data`, **CSVs Single Files** columns: *Quarterly* and
  *Annual Averages*).
- **Archive URL pattern:**
  - Quarterly: `https://data.bls.gov/cew/data/files/<YYYY>/csv/<YYYY>_qtrly_singlefile.zip`
  - Annual: `https://data.bls.gov/cew/data/files/<YYYY>/csv/<YYYY>_annual_singlefile.zip`
- **Documentation:** https://www.bls.gov/opub/hom/cew/concepts.htm
- **Release calendar:** https://www.bls.gov/cew/release-calendar.htm (quarterly,
  `P3M`, typically published ~5–6 months after quarter end; annual averages
  publish after Q4, typically ~May–July of the following year).
- **License:** Public domain (https://www.bls.gov/bls/linksite.htm).
- **Automated coverage:** `2026` through the current calendar year (no
  hardcoded upper-year cutoff; future years such as `2027` are checked
  automatically via the `{year}` archive URL pattern). Not-yet-published recent
  archives returning HTTP `404` are skipped until BLS publishes them.
- **Geographies:** U.S. (`country/USA`), states/territories (`geoId/<2-digit>`),
  counties (`geoId/<5-digit>`), and MSAs/CBSAs (`geoId/C<4-digit>0`, when
  non-zero `own_code` rows are published).
- **Measures:**
  - Quarterly (`qcew_pvmap_quarter.csv`): `qtrly_estabs` (`P3M`),
    `total_qtrly_wages` (`P3M`), `avg_wkly_wage` (`P3M`), and
    `month1_emplvl` / `month2_emplvl` / `month3_emplvl` (`P1M`).
  - Annual (`qcew_pvmap_annual.csv`): `annual_avg_estabs`, `annual_avg_emplvl`,
    `total_annual_wages`, `annual_avg_wkly_wage`, and `avg_annual_pay` (`P1Y`).

## Historical Data (1990–2025)

Data prior to 2026 is **not** re-downloaded or re-processed by this pipeline. It
is preserved as frozen resolved MCF in storage:

- In the Cloud Batch executor, `ingest_historic_data` defaults to `true`. At the
  end of each run, the executor copies every `*.mcf*` file from:
  ```text
  gs://<bucket>/statvar_imports/us_bls/bls_qcew/BLS_QCEW/historic/
  ```
  into `<version>/historic/genmcf/`, which is included in the default
  `graph_path` (`/*/genmcf/*.mcf*`) alongside `input0/genmcf/`.
- Before enabling or running this import in a bucket (`datcom-import-test` for
  dev, `datcom-prod-imports` for prod), stage the 1990–2023, 2024, and 2025
  resolved `*.mcf*` shards **flat** under `historic/` (distinct filenames, no
  subdirectories, so `/*/genmcf/*.mcf*` matches them). Because Import Differ and
  `validation_config.json` inspect only `input0/`, a missing `historic/` folder
  does not fail the job on its own.
- Note that `historic/` is copied server-side on every scheduled run (~487 GiB
  across 1,081 `nodes.mcf` shards for 1990–2025). The `cron_schedule` in
  `manifest.json` is monthly (`0 4 1 * *`, 1st of each month at 04:00 UTC) to
  limit recurring compute and storage churn for BLS's quarterly (`P3M`) release
  cadence.

## Prerequisites

- Repository Python environment (from the repo root: `./run_tests.sh -r`, then
  `source .env/bin/activate`).
- Outbound HTTPS access to `data.bls.gov`. Requests send a contact
  `User-Agent` header (`support@datacommons.org`) to follow BLS's automated
  retrieval policy.
- Read access to the two existing StatVar MCF files on GCS (or override
  `EXISTING_STATVAR_MCF` with local paths):
  - `gs://unresolved_mcf/bls/qcew/statvars/merged_statvar.mcf` (byte-identical
    to the 2026-08-07 refresh's `bls_qcew_statvars_merged_statvar.mcf`,
    2025-11-05 snapshot).
  - `gs://unresolved_mcf/bls/qcew/statvars/bls_qcew_stat_vars.mcf` (the 1,789
    QCEW StatVars added later in Data Commons schema, including NAICS
    `238xxx`, `44134`, `45712`, and `51921` DCIDs, so they are reused without
    modifying `util/naics_codes.py`).
- Sufficient compute for full runs: `manifest.json` requests `cpu: 64`,
  `memory: 512` (GiB), `disk: 1024` (GB) (`n2-highmem-64`).

## Important Files

| File | Purpose |
|---|---|
| `manifest.json` | Auto-refresh specification, schedule, inputs, `source_files`, and `resource_limits`. |
| `download.py` | Thin wrapper around `util/download_util_script.py` that downloads and extracts 2026+ NAICS CSV Single Files using the `{year}` URL pattern. |
| `run.sh` | Shards extracted CSVs by 2-character `area_fips` prefix via `util/file_sharder.py`, copies existing StatVar MCFs once, runs `stat_var_processor.py` in parallel across shards, normalizes `bls_qcew.tmcf`, and merges new StatVar MCFs. |
| `qcew_common_metadata.csv` | StatVar Processor config (2026-08-07 refresh settings plus offline API flags shared by `run.sh` and `statvar_test_config.json`). |
| `qcew_common_pvmap.csv` | Shared PV map rules (`area_fips`, `own_code`, `industry_code`) used by both quarterly and annual runs. |
| `qcew_pvmap_quarter.csv` | Quarterly-specific PV map rules (`year`, `qtr`, quarterly/monthly measures). |
| `qcew_pvmap_annual.csv` | Annual-specific PV map rules (`year`, annual measures). |
| `provenance.mcf` | Curated `dc/base/BLS_QCEW` provenance node included in `node_mcf`. |
| `validation_config.json` | Import-specific validation rules (merged with global defaults). |
| `download_test.py` | Hermetic unit tests for download and extraction. |
| `statvar_test_config.json`, `test_data/` | Hermetic StatVar Processor regression tests and fixtures for quarterly and annual PV maps. |

## Running the Pipeline

Run from the import directory (`statvar_imports/us_bls/bls_qcew/`) with the
repository `.env` activated:

```bash
cd statvar_imports/us_bls/bls_qcew
python3 download.py --start_year=2026
bash run.sh
```

### Processing Steps and Additional Logic Beyond Schema Mapping

1. **Download (`download.py`):**
   - Loops from `--start_year` (default `2026`) through `--end_year` (default:
     current calendar year) over the two `data.bls.gov` `{year}` singlefile URL
     templates (`qtrly` and `annual`). A thin wrapper is used instead of
     invoking `util/download_util_script.py` directly in `manifest.json`
     because `download_util_script.py` takes a single static `--download_url`,
     exits non-zero on HTTP `404`, and unzips into the same directory as the
     ZIP.
   - Sends a `HEAD` request over a shared `requests.Session` (retrying only
     transient `429`/`5xx` and connection/timeout errors). Skips HTTP `404`
     only for archives that may not be published yet (`quarter` when
     `year >= current_year`, `annual` when `year >= current_year - 1`); fails
     on `404` for older required years, on other HTTP errors (e.g., `403`), or
     when zero archives are downloaded.
   - Downloads each ZIP directly into `raw_files/` via
     `util/download_util_script.py:download_file(..., unzip=False)` and
     extracts it into a staged folder before atomically replacing
     `input_files/extracted/{quarter,annual}/<YYYY>/` via
     `download_util_script.unzip_file()` (which rejects invalid ZIPs / HTML
     soft-404s with `ValueError`). `raw_files/` is preserved on exception
     (along with any saved `.error.txt` HTTP error payloads or corrupt files)
     so failed Cloud Batch runs still upload them via `manifest.json`
     `source_files`, while `input_files/extracted/` stays atomic so `run.sh`
     never reads partial extracts. Verifies each archive yields exactly one
     non-empty CSV.
2. **Sharding (`run.sh` via `util/file_sharder.py`):**
   - Splits each extracted CSV under
     `input_files/extracted/{quarter,annual}/<YYYY>/*.csv` into
     `input_files/shards/{quarter,annual}/<prefix>_{quarter,annual}_<YYYY>.csv`
     using `util/file_sharder.py` (`--shard_key=area_fips`,
     `--shard_key_prefix_length=2`, `--shard_encoding=utf-8-sig`,
     `--shard_threads=1` to avoid Python GIL/lock contention under hash
     routing). Rows and headers are preserved without filtering or mapping, and
     per-shard counts are logged by `file_sharder.py`.
   - Guards against `file_sharder.py` exiting `0` on bad inputs by verifying a
     4-digit year directory, an `area_fips` header column, and at least one
     produced shard CSV per input file.
   - This step exists outside `stat_var_processor.py` because singlefile CSVs
     are ~0.4–2+ GB and `stat_var_processor.py`'s `parallel_process()` runs
     shards sequentially (`task.get()` inside the submission loop). Sharding by
     `area_fips[:2]` keeps all `own_code` rows for every place in one shard so
     `#Aggregate,sum` remains exact while bounding per-worker memory.
3. **Parallel StatVar Processing (`run.sh`):**
   - Copies `EXISTING_STATVAR_MCF` entries from GCS once into a temporary folder.
   - Runs `stat_var_processor.py` on quarterly and annual shards in parallel
     (largest-first, capped by `MAX_PARALLEL`, default `min(nproc, 32)`),
     passing `qcew_common_pvmap.csv` with the frequency-specific PV map and
     writing per-shard counters to `counters/<stem>_counters.csv`. Offline
     flags (`reconcile_nodes`, `recon_lookup_api`, `output_only_new_statvars`,
     `generate_schema_mcf`, `check_url`, and empty `dc_api_key`/`maps_api_key`
     so `setup_config()` keeps default `resolve_places=False`) are configured
     in `qcew_common_metadata.csv` so parallel workers do not rate-limit the
     Data Commons API and `statvar_test_config.json` exercises the same
     processor mode.
     `generate_schema_mcf` stays disabled because
     `schema_generator.get_schema_nodes()` queries the DC API per shard;
     `genmcf` `check_missing_refs_count` catches any undefined NAICS or schema
     references.
   - **All-ignored shards:** If a shard emits 0 observation rows, `run.sh`
     verifies that every input row matches the PV map's `#ignore` rules
     (`own_code` in `{0, 9}` or `area_fips` in `{USCMS, USMSA, USNMS}`) and
     omits that empty CSV; otherwise it fails. It also fails if every shard for
     a present frequency is empty.
   - Keeps non-empty per-shard CSVs separate in `output/` for parallel `genmcf`,
     verifies identical CSV headers and normalized TMCFs across all shards,
     writes `output/bls_qcew.tmcf`, and merges/filters any new StatVar MCF
     nodes via `mcf_file_util.py` (`--append_values=False`) and `mcf_filter.py`
     (`--ignore_existing_nodes=False`, excluding DCIDs already in
     `EXISTING_STATVAR_MCF`) into `output/bls_qcew_stat_vars.mcf` (omitting the
     file if empty).
   - Atomically swaps the staged directory into `output/`.

### Known PV Map Parity Notes (from 2026-08-07 refresh)

The PV map rules preserve exact mapping parity with the 2026-08-07 refresh
and existing 2024–2025 data (shared rules are factored into
`qcew_common_pvmap.csv` without altering mapping semantics):

- **Ownership aggregation (`own_code:8`):** `own_code` `0` and `9` are ignored,
  and `#Aggregate,sum` sums all remaining ownership codes (`1`, `2`, `3`, `4`,
  `5`, and `8`) into the un-owned total StatVars (e.g.,
  `Count_Worker_NAICSTotalAllIndustries`). Because `own_code=8` is total
  government (`1 + 2 + 3`), government counts/wages are included twice in those
  aggregated totals, matching legacy `qcew.go` and the 2025 refresh.
- **Disclosure codes:** Rows with non-empty `disclosure_code` (such as `N` or
  `-`) are not filtered out by the PV maps, so BLS's suppressed `0` values are
  emitted as `0`.
- **MSA/CSA shards (`C1`–`C4`, `CS`):** Starting in 2025 annual and 2026
  quarterly singlefiles, BLS publishes only `own_code=0` rows for these areas.
  Because `own_code:0` is ignored, those shards emit 0 observations and are
  omitted from `output/`.
- **Debug/empty columns:** `qcew_common_metadata.csv` keeps `#input` (relative
  shard path when invoked via `run.sh`) and `unit` (empty in current PV maps,
  producing `StrSplit_EmptyToken_unit` warnings in `genmcf`).

## Validation

`validation_config.json` extends the global defaults in
`tools/import_validation/validation_config.json` with:

- `check_min_value`: `MinValue >= 0`.
- `check_min_date_starts_at_2026`: ensures `MinDate` starts at `2026` (no
  pre-2026 overlap with `historic/` and no dropped 2026 data).
- `check_core_quarterly_statvars_coverage_and_consistency`: all 6 core
  `NAICSTotalAllIndustries` quarterly/monthly StatVars exist, share one
  `MaxDate`, and cover at least 3,200 places.
- `check_core_quarterly_max_date_freshness`: core quarterly/monthly `MaxDate`
  (`YYYY-MM`) is within 9 months of the current month.
- `check_annual_max_date_freshness`: once expected (`>= 2027-08-01`),
  `WagesAnnual_Worker_PrivatelyOwnedEstablishment_NAICSTotalAllIndustries` is
  within 1 calendar year (Aug–Dec) or 2 calendar years (Jan–Jul).
- `check_total_statvar_count`: at least 20,000 distinct StatVars.

## Testing

From the repository root with `.env` activated:

```bash
# Unit tests for download.py
./run_tests.sh -p statvar_imports/us_bls/bls_qcew

# StatVar Processor regression tests (quarterly and annual PV maps)
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_bls/bls_qcew

# Repository lint checks
./run_tests.sh -l
```

## Refresh Procedure

The import runs automatically via `manifest.json` (`cron_schedule: "0 4 1 * *"`).
When a run introduces new StatVars (written to `output/bls_qcew_stat_vars.mcf`),
add persistent definitions (with sentence-cased `name`) to the Data Commons
schema (`bls_qcew_stat_vars.mcf`) and refresh
`gs://unresolved_mcf/bls/qcew/statvars/bls_qcew_stat_vars.mcf` so future runs
reuse them directly.

### Freezing Completed Years into `historic/` and Updating `--start_year`

As additional years accumulate from 2026 onward, older finalized years can be
frozen into `historic/` to keep incremental Cloud Batch runs bounded:

1. **Wait for the finalized year:** Confirm the target year's Annual Averages
   (published ~May–July of the following year) and final Q4 quarterly revisions
   have been ingested in production.
2. **Stage the year's resolved MCF shards in `historic/`:** Copy that year's
   resolved `*.mcf*` shards **flat** (with distinct filenames that do not
   collide with existing shards) into `historic/` in both dev and prod buckets:
   - `gs://datcom-import-test/statvar_imports/us_bls/bls_qcew/BLS_QCEW/historic/`
   - `gs://datcom-prod-imports/statvar_imports/us_bls/bls_qcew/BLS_QCEW/historic/`
   Verify shard counts, byte sizes, and zero year overlap against existing
   `historic/` shards (and add the corresponding frozen `historic/<YYYY>/`
   entry to the Data Commons manifest if serving historic tables separately).
3. **Update `--start_year` and validation bounds:**
   - Bump `download.py --start_year=<next_year>` in `manifest.json` (`scripts`)
     and update `_comment` to reflect the new frozen year range.
   - Update `check_min_date_starts_at_2026` (rule ID, description, and
     `min_year = <next_year>` condition) in `validation_config.json`.
   - Update year-range references in this `README.md`.
4. **Verify in dev before merging:** Run a full dev Cloud Batch job with the
   updated `manifest.json` and `validation_config.json`, confirm all validation
   checks pass and `historic/genmcf/` includes the newly frozen shards, then
   merge the PR.
