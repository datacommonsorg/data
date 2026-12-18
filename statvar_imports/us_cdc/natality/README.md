# CDC Wonder Natality Import (StatVar Processor)

## About the Dataset

This directory provides the fully automated StatVar Processor pipeline for
importing [CDC WONDER Natality data](https://wonder.cdc.gov/natality.html) into
Data Commons (`import_name: CDCWonderNatality`). It publishes annual (`P1Y`)
birth counts and maternal/infant health averages across three geographic
resolutions from 1995 to present:

- **Country (`output/country.csv`)**: National US totals (`country/USA`) for
  live birth count StatVars (`Count_BirthEvent_LiveBirth*`), aggregated from
  state totals with `measurementMethod: dcid:DataCommonsAggregate`.
- **State (`output/state.csv`)**: All 50 US states and the District of Columbia
  (`geoId/XX`).
- **County (`output/county.csv`)**: US counties with populations of 100,000 or
  higher (`geoId/XXXXX`).

### Measures Covered

1. Live Birth counts (`Count_BirthEvent_LiveBirth`)
2. Average Age of Mother (`Mean_MothersAge_BirthEvent_LiveBirth`, unit `Year`)
3. Average OE Gestational Age (`Mean_OeGestationalAge_BirthEvent_LiveBirth`, unit `Week`)
4. Average LMP Gestational Age (`Mean_LmpGestationalAge_BirthEvent_LiveBirth`, unit `Week`)
5. Average Birth Weight (`Mean_BirthWeight_BirthEvent_LiveBirth`, unit `Gram`)
6. Average Pre-pregnancy BMI (`Mean_PrePregnancyBMI_BirthEvent_LiveBirth`)
7. Average Prenatal Visits (`Mean_PrenatalVisitCount_BirthEvent_LiveBirth`)
8. Average Interval Since Last Live Birth (`Mean_IntervalSinceLastBirth_BirthEvent_LiveBirth`, unit `Month`)
9. Average Interval Since Last Other Pregnancy Outcome (`Mean_IntervalSinceLastPregnancyOutcomeNotLiveBirth_BirthEvent_LiveBirth`, unit `Month`)

Each measure is sliced across 6 active demographic dimensions (`Age of Mother 13`,
`Mother's Single Race 15`, `Mother's Education`, `Mother's Hispanic Origin`,
`Marital Status`, and `Mother's Nativity`) plus preserved historical age/race
breakdowns (672 existing KG StatVars total; 401 active 2022+ StatVars on
state/county and 46 active count StatVars on country).

## Prerequisites

- **Python environment**: From the repository root, run `./run_tests.sh -r` and
  activate `.env` (`source .env/bin/activate`).
- **Google Chrome / Chromium**: Required by Selenium in `download.py` for
  headless CDC WONDER form queries.
- **GCS read access**: Read access to
  `gs://unresolved_mcf/cdc/wonder/natality/` (historical 1995–2022 snapshots)
  and `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` (existing StatVar
  reuse).

## Directory Structure

```text
statvar_imports/us_cdc/natality/
├── download.py                       # Raw-only downloader (GCS historical CSVs + CDC WONDER live TSVs)
├── download_test.py                  # Hermetic unit tests for download.py
├── preprocess.py                     # Cleans, merges, aggregates, pivots, and shards data for SVP
├── preprocess_test.py                # Hermetic unit tests for preprocess.py
├── run_processor.sh                  # Parallel StatVarProcessor runner and atomic output promoter
├── cdcwonder_natality_pvmap.csv      # Unified PV map for measures, units, and all 83 demographic keys
├── cdcwonder_natality_metadata.csv   # Minimal non-default StatVarProcessor configuration
├── provenance.mcf                    # Provenance metadata for dc/base/CDCWonderNatality
├── manifest.json                     # Auto-refresh automation specification (weekly Fridays 09:00 UTC)
├── validation_config.json            # Date freshness and active-StatVar consistency rules
├── statvar_test_config.json          # Hermetic StatVarProcessor regression test configuration
├── test_data/                        # Representative raw/staged fixtures and expected SVP outputs
└── README.md                         # Pipeline documentation
```

## Pipeline Architecture & Preprocessing Rationale

All scripts run from `statvar_imports/us_cdc/natality/` (or with paths resolved
relative to the script directory):

1. **Raw Download (`download.py`)**:
   - Downloads unmodified historical baseline CSVs (`1995–2022`, brackets
     `95-02`, `03-06`, `07-20`, `16-22`) from
     `gs://unresolved_mcf/cdc/wonder/natality/{states,county}/<latest_date>/`
     into `input_files/historical/{states,county}/` via `util/file_util.py`.
   - Uses headless Chrome (Selenium) to dynamically discover available live
     years (`>= 2023`) on CDC WONDER Expanded Natality (`D149`) and saves
     unmodified TSV exports (un-sliced totals `2016–Present` plus all 6
     demographic slices in 5-year state chunks and 1-year county chunks) into
     `input_files/raw/`.
   - Fails fast on CDC WONDER error pages (`ERR_INVALID_RESPONSE`,
     `WONDER Message`, `too much data`) and retries transient failures with
     exponential backoff.

2. **Preprocessing (`preprocess.py`)**:
   Performs only transformations that `stat_var_processor.py` cannot execute
   natively:
   - **CDC WONDER footer/subtotal stripping & schema validation**: Strips
     multi-line caveat prose after the `"---"` sentinel and `"Total"` rows, and
     validates all 9 measure headers before processing.
   - **FIPS, slice, and placeholder filtering**: Excludes invalid/unidentified
     FIPS (`99`, `00`, `99999`, `00000`, `*999`), drops unmapped demographic
     codes (such as `NR` / `10`), omits `Average Age of Mother (years)` on the
     `Age of Mother 13` slice to match existing KG StatVars, and drops
     non-numeric placeholders (`Unreliable`, `Suppressed`, `Not Applicable`,
     etc.) so `dc-import genmcf` passes with zero lint errors.
   - **Chronological historical/live merge & `0.0` unknown placeholder cleanup**:
     Merges historical brackets in chronological order (`95-02` < `03-06` <
     `07-20` < `16-22`) followed by live CDC WONDER TSVs (`keep='last'`) while
     filtering `0.0` placeholder rows on `Not Available` marital/race unknown
     slices for `Year >= 2016`.
   - **Country aggregation**: Sums deduplicated State `Count_*` observations
     into `country/USA` rows with `measurement_method=DataCommonsAggregate`.
   - **Wide pivoting & County sharding**: Pivots up to 9 measures per
     `(place, year, demographic)` row (~8x row reduction) and partitions County
     rows deterministically (`crc32(place) % 12`) into `input_files/staged/`
     (`country.csv`, `state.csv`, `county_shard_00..11.csv`).

3. **StatVar Processing (`run_processor.sh`)**:
   - Caches `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` once locally so
     parallel workers reuse all 672 existing KG StatVars without emitting
     duplicate definitions.
   - Runs `tools/statvar_importer/stat_var_processor.py` in parallel across
     `country.csv`, `state.csv`, and all county shards using
     `cdcwonder_natality_pvmap.csv` and `cdcwonder_natality_metadata.csv`.
   - Verifies identical TMCF templates across all county shards, consolidates
     `output/county.csv` + `output/county.tmcf`, deduplicates any newly emitted
     MCFs via `tools/statvar_importer/mcf_file_util.py`, and atomically
     promotes `output/` and `counters/`.

## Running Locally

From the repository root with `.env` activated:

```bash
cd statvar_imports/us_cdc/natality
python3 download.py
python3 preprocess.py
./run_processor.sh
```

Generated outputs in `output/`:
- `country.csv` & `country.tmcf`
- `state.csv` & `state.tmcf`
- `county.csv` & `county.tmcf`
- Optional `*_stat_vars.mcf` (only if CDC introduces a new StatVar)

## Running Tests & Lint

From the repository root:

```bash
# Unit tests for download.py and preprocess.py
./run_tests.sh -p statvar_imports/us_cdc/natality

# Hermetic StatVar Processor regression tests (statvar_test_config.json)
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_cdc/natality

# Shell syntax and repository lint checks
bash -n statvar_imports/us_cdc/natality/run_processor.sh
./run_tests.sh -l
```

## Auto-Refresh & Validation

- **Schedule**: Weekly on Fridays at 09:00 UTC (`0 9 * * 5`), aligned with
  annual CDC WONDER natality releases.
- **Validation (`validation_config.json`)**:
  - `check_latest_date_freshness`: Verifies `Count_BirthEvent_LiveBirth` reaches
    at least 2022 with lag between 0 and 3 years.
  - `check_scoped_date_consistency_active_statvars`: Verifies all active 2022+
    StatVars share one uniform `MaxDate` (`46` on country, `401` on state and
    county).
  - Global defaults (`check_deleted_records_percent` at `0.1%`,
    `check_empty_import`, `check_missing_refs_count = 0`,
    `check_lint_error_count = 0`) apply automatically.
