# CDC NORS: Non-Infectious Disease Outbreaks (`CDC_NORS_NonInfectious`)

Automated StatVar Processor import for the CDC National Outbreak Reporting
System (NORS) public outbreak dataset (`5xkq-dg7x`).

## Source & Dataset Coverage

- **Source:** [CDC NORS Dashboard](https://wwwn.cdc.gov/norsdashboard/) /
  [CDC Data Catalog (`5xkq-dg7x`)](https://data.cdc.gov/Foodborne-Waterborne-and-Related-Diseases/NORS/5xkq-dg7x/about_data)
- **Download Endpoint (SODA3 CSV):**
  `https://data.cdc.gov/api/v3/views/5xkq-dg7x/export.csv`
- **Release Frequency:** Annual (states may revise prior years retroactively)
- **Temporal Coverage:** `1971-02` through latest published year-month
  (`observationPeriod: P1Y`, `measurementMethod: dcAggregate/NORSNonInfectiousDisease`)
- **Geographic Coverage:** 50 US states, District of Columbia, Guam, Puerto
  Rico, aggregated `country/USA` totals (sum of US states and territories), plus
  sovereign Pacific nations `country/PLW` (Republic of Palau) and `country/MHL`
  (Republic of the Marshall Islands), which are emitted without rolling up into
  `country/USA`. `Multistate`, `Northern Mariana Islands`, and `Virgin Islands`
  rows are explicitly `#ignore`d in `cdc_nors_places_pvmap.csv` to preserve
  parity with the production baseline.
- **Metrics:** Outbreak counts of `Illnesses`, `Hospitalizations`
  (`medicalStatus: PatientHospitalized`), and `Deaths`
  (`medicalStatus: PatientDeceased`) for `populationType: MedicalConditionIncident`
  across three aggregation levels:
  1. **Transmission Mode** (`Primary Mode`) — includes all outbreaks (including
     rows with blank or semicolon-delimited multi-etiology values).
  2. **Etiology** (`Primary Mode` + single `Etiology`) — single-etiology rows
     only.
  3. **Etiology Status** (`Primary Mode` + single `Etiology` +
     `Etiology Status`) — single-etiology rows with `Confirmed` or `Suspected`
     status (`medicalStatus` combined with `__` for hospitalizations/deaths).

## Prerequisites & Working Directory

Activate the repository Python environment from the repo root:

```bash
./run_tests.sh -r
source .env/bin/activate
```

Run import commands from this directory
(`statvar_imports/us_cdc/non_infectious_diseases/`). Reading
`gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` requires authenticated
`gcloud` / ADC credentials with read access to `gs://unresolved_mcf`.

## Pipeline Steps & Processing Beyond `stat_var_processor`

1. **Download (`download.py`):** Streams the unmodified raw SODA3 CSV export
   from `https://data.cdc.gov/api/v3/views/5xkq-dg7x/export.csv` with retries,
   exponential timeouts/backoff, soft-404/HTML/header validation, and atomic
   file promotion to `artifacts/CDC_NORS_NonInfectious/input_files/export.csv`.
   Replacing legacy unsorted SODA2 pagination fixes 44 duplicated/dropped rows
   at offsets 40,000 (`2016-02`) and 60,000 (`2022-01`).
2. **Preprocess (`preprocess.py`):** Performs only two steps that
   `stat_var_processor.py` cannot express directly, leaving the raw
   `export.csv` untouched:
   - **Zero-fill blank counts & strip thousands commas:** Replaces blank
     `Hospitalizations` and `Deaths` cells with `"0"` (and strips thousands
     commas from numeric count cells such as `"3,500"`). `stat_var_processor`
     skips blank value cells; omitting zero-fill would delete 15,273 baseline
     observations (`5.43%`).
   - **Partition rows for the 3 aggregation levels:** Writes
     `nors_transmission_mode.csv` (all rows), `nors_etiology.csv` (non-empty
     single-etiology rows), and `nors_etiology_status.csv` (non-empty
     single-etiology + single-status rows) under
     `artifacts/CDC_NORS_NonInfectious/staged/`. This preserves multi-etiology
     (`;`) and blank-etiology rows in Level 1 while preventing substring
     matching inside `;`-delimited cells in Levels 2–3 and avoiding invalid
     Cartesian combinations of `ConfirmedCase`/`SuspectedCase` without an
     etiology.
3. **StatVar Processor (`run_processor.sh`):** Downloads
   `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` once locally, runs
   `tools/statvar_importer/stat_var_processor.py` in parallel across the three
   staged CSVs using layered column-scoped PV maps (`#Aggregate,sum` and
   `multi_value_properties: observationAbout` for `country/USA` roll-up) and
   `statvar_remap.csv` (75 legacy `Or`->`_` DCID remaps for StatVars absent
   from `stat_vars.mcf`), merges the CSV/TMCF/MCF outputs into
   `artifacts/CDC_NORS_NonInfectious/output/NORS_NonInfectious_Disease.*`, and
   promotes outputs and counters atomically.

## Important Files

| File | Purpose |
| --- | --- |
| `manifest.json` | Auto-refresh config (`cron_schedule: 30 1 * * 6`), scripts, `import_inputs`, and `source_files`. |
| `download.py` | Standalone SODA3 raw CSV downloader (atomic write, retries, validation). |
| `preprocess.py` | Minimal count zero-filling and 3-level row partitioning. |
| `run_processor.sh` | Parallel 3-pass `stat_var_processor.py` runner and atomic output merger. |
| `cdc_nors_base_pvmap.csv` | Shared defaults (`observationDate`, `observationPeriod`, `measurementMethod`), `Year`/`Month` mappings, and value columns. |
| `cdc_nors_places_pvmap.csv` | Column-scoped (`State`) place DCID mappings, `country/USA` roll-up, Pacific nations, and `#ignore` rules. |
| `cdc_nors_transmission_mode_pvmap.csv` | Column-scoped (`Primary Mode`) `transmissionMode` mappings. |
| `cdc_nors_etiology_pvmap.csv` | Column-scoped (`Etiology`) normalized lowercase etiology mappings. |
| `cdc_nors_etiology_status_pvmap.csv` | Level 3 `Etiology Status` and combined `medicalStatus` (`__`) overrides. |
| `cdc_nors_statvar_processor_config.csv` | Non-default processor config (`header_rows`, `mapped_columns`, `multi_value_properties`, `recon_property`, `spell_check`, `output_columns`). |
| `statvar_remap.csv` | 75 DCID remaps for production StatVars not present in `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`. |
| `provenance.mcf` | Provenance metadata node (`dcid:dc/base/CDC_NORS_NonInfectious`). |
| `validation_config.json` | Scoped `SQL_VALIDATOR` freshness, coverage, and non-negative value bounds rules (replaces the legacy 2,637-row full-dump golden CSV). |
| `statvar_test_config.json` & `test_data/` | Hermetic StatVar Processor regression tests covering all 3 passes. |
| `download_test.py`, `preprocess_test.py` | Unit tests for download and preprocessing logic. |

## Running Locally & Refresh Procedure

```bash
cd statvar_imports/us_cdc/non_infectious_diseases
python3 download.py
python3 preprocess.py
./run_processor.sh
```

Automated refreshes run weekly via Cloud Batch (`cron_schedule: 30 1 * * 6`).
Validation combines repository defaults (`DELETED_RECORDS_PERCENT <= 0.1%`,
`EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT = 0`, `LINT_ERROR_COUNT = 0`) with
`validation_config.json`.

## Testing

Run unit tests and hermetic StatVar Processor regression tests from the repo
root:

```bash
./run_tests.sh -p statvar_imports/us_cdc/non_infectious_diseases
python3 statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/us_cdc/non_infectious_diseases
./run_tests.sh -l
```
