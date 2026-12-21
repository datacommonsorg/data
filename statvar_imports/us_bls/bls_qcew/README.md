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
- **Automated coverage:** `2026` through the latest published year (no
  hardcoded upper-year cutoff; future years such as `2027` are discovered
  automatically from the landing page). Unpublished annual cells marked `NA`
  are skipped until BLS links the archive.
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
  across 1,081 `nodes.mcf` shards for 1990–2025). The default `cron_schedule` in
  `manifest.json` is weekly (`0 4 * * 6`, Saturday 04:00 UTC); adjust to a less
  frequent schedule if storage/copy cost becomes an issue.

## Prerequisites

- Repository Python environment (from the repo root: `./run_tests.sh -r`, then
  `source .env/bin/activate`).
- Outbound HTTPS access to `www.bls.gov` and `data.bls.gov`. BLS requires a
  contact `User-Agent` header (`support@datacommons.org` by default); generic
  browser/bot user agents may receive HTTP 403.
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
| `download.py` | Discovers, downloads, verifies, and extracts 2026+ NAICS CSV Single Files. |
| `preprocess.py` | Shards extracted singlefile CSVs verbatim by 2-character `area_fips` prefix. |
| `run.sh` | Copies existing StatVar MCFs once, runs `stat_var_processor.py` in parallel across shards, normalizes `bls_qcew.tmcf`, and merges new StatVar/schema MCFs. |
| `qcew_common_metadata.csv` | StatVar Processor config (copied verbatim from the 2026-08-07 refresh). |
| `qcew_pvmap_quarter.csv` | Quarterly PV map (copied verbatim from the 2026-08-07 refresh). |
| `qcew_pvmap_annual.csv` | Annual PV map (copied verbatim from the 2026-08-07 refresh). |
| `provenance.mcf` | Curated `dc/base/BLS_QCEW` provenance node included in `node_mcf`. |
| `validation_config.json` | Import-specific validation rules (merged with global defaults). |
| `download_test.py`, `preprocess_test.py` | Hermetic unit tests for download/extraction and sharding. |
| `statvar_test_config.json`, `test_data/` | Hermetic StatVar Processor regression tests and fixtures for quarterly and annual PV maps. |

## Running the Pipeline

Run from the import directory (`statvar_imports/us_bls/bls_qcew/`) with the
repository `.env` activated:

```bash
cd statvar_imports/us_bls/bls_qcew
python3 download.py --start_year=2026
python3 preprocess.py
bash run.sh
```

### Processing Steps and Additional Logic Beyond Schema Mapping

1. **Download (`download.py`):**
   - Fetches `downloadable-data-files.htm` via `util/download_util.py` and saves
     it unchanged to `raw_files/downloadable-data-files.htm`.
   - Parses the `CSVs Single Files` columns (using `colspan` and subheaders) of
     the NAICS table only (ignoring the SIC table) and selects all published
     `YYYY_{qtrly,annual}_singlefile.zip` links with `year >= --start_year`
     (and `<= --end_year` if specified). Fails on soft-404 / Access Denied
     pages, missing headers, or zero matching archives.
   - Streams each ZIP via `util/download_util_script.py` into a staging folder
     (with retries, backoff, and a shared `requests.Session`), checks ZIP magic
     bytes and structure, guards against Zip Slip, extracts the singlefile CSV
     into `input_files/extracted/{quarter,annual}/<YYYY>/`, and atomically
     swaps `raw_files/` and `input_files/extracted/` once all downloads succeed.
2. **Sharding (`preprocess.py`):**
   - Splits each extracted CSV into
     `input_files/shards/{quarter,annual}/<prefix>_{quarter,annual}_<YYYY>.csv`
     using the first 2 characters of `area_fips` (left-padding 4-digit numeric
     FIPS codes with `0` solely to compute the shard key; rows and headers are
     preserved verbatim). Writes row counts to `counters/shard_summary.json`.
   - This step exists outside `stat_var_processor.py` because singlefile CSVs
     are ~0.4–2+ GB and `stat_var_processor.py`'s `parallel_process()` runs
     shards sequentially (`task.get()` inside the submission loop). Sharding by
     `area_fips[:2]` keeps all `own_code` rows for every place in one shard so
     `#Aggregate,sum` remains exact while bounding per-worker memory.
3. **Parallel StatVar Processing (`run.sh`):**
   - Copies `EXISTING_STATVAR_MCF` entries from GCS once into a temporary folder.
   - Runs `stat_var_processor.py` on quarterly and annual shards in parallel
     (largest-first, capped by `MAX_PARALLEL`, default `min(nproc, 32)`),
     writing per-shard counters to `counters/<stem>_counters.csv`.
   - **All-ignored shards:** If a shard emits 0 observation rows, `run.sh`
     verifies that every input row matches the PV map's `#ignore` rules
     (`own_code` in `{0, 9}` or `area_fips` in `{USCMS, USMSA, USNMS}`) and
     omits that empty CSV; otherwise it fails. It also fails if every shard for
     a present frequency is empty.
   - Keeps non-empty per-shard CSVs separate in `output/` for parallel `genmcf`,
     verifies identical CSV headers and normalized TMCFs across all shards,
     writes `output/bls_qcew.tmcf`, and merges/deduplicates any new StatVar and
     schema MCF nodes (excluding DCIDs already in `EXISTING_STATVAR_MCF`) into
     `output/bls_qcew_stat_vars.mcf` and `output/bls_qcew_stat_vars_schema.mcf`.
   - Atomically swaps the staged directory into `output/`.

### Known PV Map Parity Notes (from 2026-08-07 refresh)

The PV maps and `qcew_common_metadata.csv` are kept verbatim from the
2026-08-07 refresh for parity with existing 2024–2025 data:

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
# Unit tests for download.py and preprocess.py
./run_tests.sh -p statvar_imports/us_bls/bls_qcew

# StatVar Processor regression tests (quarterly and annual PV maps)
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_bls/bls_qcew

# Repository lint checks
./run_tests.sh -l
```

## Refresh Procedure

The import runs automatically via `manifest.json` (`cron_schedule: "0 4 * * 6"`).
When a run introduces new StatVars (written to `output/bls_qcew_stat_vars.mcf`),
add persistent definitions (with sentence-cased `name`) to the Data Commons
schema (`bls_qcew_stat_vars.mcf`) and refresh
`gs://unresolved_mcf/bls/qcew/statvars/bls_qcew_stat_vars.mcf` so future runs
reuse them directly. If a future year (e.g., `2026`) is later frozen into
`historic/`, copy its resolved `*.mcf*` shards into `historic/` in both dev and
prod buckets before bumping `--start_year` in `manifest.json` and
`check_min_date_starts_at_2026` in `validation_config.json`.
