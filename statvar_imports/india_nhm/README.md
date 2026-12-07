# India National Health Mission (IndiaNHM)

Semi-automated `StatVarProcessor` import pipeline for India's Health Management
Information System (HMIS) healthcare statistics published by the National Health
Mission (NHM), Ministry of Health and Family Welfare (MoHFW), Government of
India.

## Dataset Overview

- **Import Name**: `IndiaNHM`
- **Source**: [MoHFW HMIS Portal](https://hmis.mohfw.gov.in/)
  ([Standard Reports](https://hmis.mohfw.gov.in/#!/standardReports))
- **Coverage**:
  - **Places**: `738` active places in the `2008-09`–`2019-20` baseline
    (`1` Country `country/IND`, `36` States/UTs via ISO 3166-2, and `702`
    Districts via LGD codes; Dadra and Nagar Haveli `wikidataId/Q46107` appears
    at both levels). The committed crosswalks support `39` Country/State/UT ISO
    codes (including `isoCode:IN-LA` Ladakh `wikidataId/Q200667`) and `738` LGD
    districts (`777` pre-resolved entries, all verified against the Data Commons
    Knowledge Graph).
  - **Variables**: `36` existing Data Commons `StatisticalVariable`s across
    Birth Control, Child/Infant Health, General/Inpatient/Outpatient Stats, and
    Maternal Health (`35` reported at both State and District levels;
    `Count_PregnancyEvent` is reported at Country/State level only).
  - **Temporal Coverage**: Annual Indian financial years (`April–March`,
    encoded as `YYYY-03` with `observationPeriod: P1Y`). Currently staged:
    `FY 2008-09` through `FY 2019-20` (`2009-03` to `2020-03`).
- **Release Frequency**: Annual (`P1Y`), typically published 6–9 months after
  the Indian fiscal year closes on March 31.
- **Refresh Mode**: Semi-automated (`GCPCloudRunSemiAutomaticRefresh`). Cloud
  Scheduler triggers the Cloud Batch job weekly (`cron_schedule: "0 5 * * 1"`),
  which syncs staged raw workbooks from GCS, runs `preprocess.py` and
  `stat_var_processor.py`, validates outputs, and skips ingestion when there is
  no diff.

## Why Semi-Automated (Geo-Fencing & Pre-Processing Requirements)

The MoHFW HMIS portal (`https://hmis.mohfw.gov.in/#!/standardReports`) is:

1. **Geo-fenced / WAF-blocked** outside India (HTTP requests from GCP
   `us-central1` VMs and US corporate networks time out without an India egress
   IP).
2. **Interactive AngularJS SPA** requiring session-bound report selection and
   manual export of Excel/HTML workbooks.

Accordingly, verbatim annual HMIS workbooks are manually downloaded once a year
from an India-based network and uploaded unmodified to GCS:

```text
gs://unresolved_mcf/india_nhm/raw_source_files/
├── states/
│   ├── 2008-09.xls
│   ├── ...
│   └── 2019-20.xls
└── districts/
    ├── 2008-2009.xlsx
    ├── ...
    └── 2019-2020.xlsx
```

## Manual Refresh SOP (Annual)

Set an annual recurring reminder (e.g., **October / November**) to check for new
HMIS annual releases:

1. From an **India-based network**, open
   `https://hmis.mohfw.gov.in/#!/standardReports`.
2. Navigate to **Standard Reports → Annual / Financial Year → All India
   State-wise** and export the new financial year workbook (e.g., `2020-21.xls`
   or `2020-21.xlsx`).
3. Navigate to **Standard Reports → Annual / Financial Year → All India
   District-wise** and export the corresponding district workbook (e.g.,
   `2020-2021.xlsx`).
4. Preserve the downloaded files **verbatim** (do not hand-edit cells or
   headers) and name them with the financial year pattern `YYYY-YY.{xls,xlsx}`
   or `YYYY-YYYY.{xls,xlsx}`.
5. Upload the verbatim files to GCS:
   ```bash
   gcloud storage cp <FY_SHORT>.xls gs://unresolved_mcf/india_nhm/raw_source_files/states/
   gcloud storage cp <FY_LONG>.xlsx gs://unresolved_mcf/india_nhm/raw_source_files/districts/
   ```
6. Wait for the next scheduled Cloud Batch run (`0 5 * * 1` UTC) or trigger a
   manual run. If HMIS introduces newly created districts or renamed headers,
   `preprocess.py` fails fast with the exact unmatched district/state tuple so
   `india_nhm_lgd_districts.csv` or `india_nhm_pvmap.csv` can be updated before
   re-running.

## Pre-Processing Logic Outside `stat_var_processor.py`

`preprocess.py` performs deterministic source normalization and place DCID
disambiguation that cannot be expressed directly in `stat_var_processor.py` or
`validation_config.json`, leaving all StatVar, facet, and scaling mappings to
`stat_var_processor.py`:

1. **GCS Sync (`util/file_util.py`)**: Syncs every `.xls`/`.xlsx` workbook
   under `--gcs_source_prefix/{states,districts}/` into local
   `raw_files/{states,districts}/` unchanged (retained in each run's GCS
   `source_files/` archive for full provenance and auditability).
2. **Dynamic Financial-Year Discovery**: Parses `YYYY-YY` / `YYYY-YYYY` from
   each workbook filename to derive the target FY label and `observationDate`
   (`(start_year + 1)-03`), with no hardcoded end-year ceiling so future annual
   workbooks are automatically picked up.
3. **Dual Format Parsing (HTML-`.xls` and Binary `.xlsx`)**: Legacy HMIS
   state-level `.xls` files are HTML tables wrapped with a `.xls` extension
   while district files (and newer exports) are OpenXML `.xlsx` workbooks.
   `_is_html_workbook` inspects the leading 512 bytes for HTML markers
   (`<html`, `<!doctype`, or `<table`), reads matching files as HTML tables,
   and reads all other workbooks as Excel files, extracting only the target
   financial year column from multi-year comparison sheets.
4. **Preserving Missing Values**: Blank cells and non-numeric placeholders
   (`-`, `NA`, `N/A`, `NULL`, `NaN`) are emitted as empty strings (`""`) rather
   than coerced to `0`. This fixes a legacy pipeline defect that fabricated `91`
   spurious `0.0` state-level observations via `groupby().sum()`.
5. **Resilient Indicator Header Normalization**: Replaces `%` with `percent `,
   collapses all other non-alphanumeric punctuation and symbol runs (including
   `+`) to single spaces, and lowercases HMIS headers so they match the
   normalized keys in `india_nhm_pvmap.csv`. Both historical wording variants
   (including the `2017-18` / `2019-20` shortening from `'% Total Reported Live
   Births to Total Deliveries'` to `'% Live Births to Total Deliveries'`) are
   mapped in `india_nhm_pvmap.csv`.
6. **State-Aware District Disambiguation & Direct DCID Emission**:
   - Country and State/UT labels map via `INDIA_STATE_ISO_CODES` →
     `INDIA_ISO_TO_DCID` (`39` KG-verified Country/State/UT DCIDs including
     `IN-LA` Ladakh `wikidataId/Q200667`).
   - HMIS district workbooks omit an explicit State column and instead
     concatenate alphabetical per-state blocks delimited by serial-number
     resets (`S.No. == 1`). `preprocess.py` splits blocks on serial-number
     resets (plus the documented `2018-2019.xlsx` missing-reset boundary
     between Haryana's `Yamunanagar` and Himachal Pradesh's `Bilaspur`),
     supports an explicit State column if future HMIS exports add one, infers
     each block's state against `india_nhm_lgd_districts.csv`, and resolves
     every district within its state context directly to its canonical
     `wikidataId/Q...` DCID (no separate `places_resolved_csv` or live API
     calls needed).
   - This eliminates legacy `difflib`/`drop_duplicates` corruption across `14`
     twin/colliding districts (e.g., Aurangabad in Bihar vs Maharashtra, East/
     North/South/West Delhi vs Sikkim, Balrampur UP vs Chhattisgarh, Bilaspur
     Chhattisgarh vs HP, Hamirpur HP vs UP, Bijapur Chhattisgarh vs Karnataka,
     Pratapgarh Rajasthan vs UP) and recovers `18` districts silently dropped in
     legacy `ChildHealth`/`MaternalHealth` files.
   - **Sub-District Exclusion**: Mizoram HMIS reports `Aizawl East` and
     `Aizawl West` health zones (which have no district-level LGD codes and are
     only halves of Aizawl district LGD `261` / `wikidataId/Q1947322`).
     Both rows are explicitly excluded (`24` rows across `12` years) rather
     than mislabeling a sub-district zone as the full district.
   - **Fail-Fast Guards**: Raises `ValueError` on any unmapped State, unmapped
     District, or duplicate `(PlaceKey, Date)` key, and writes output CSVs
     atomically via temporary files.

## Facet & Scaling Policy

- **State/Country level (`Level:State`)**: `observationPeriod: P1Y`,
  `measurementMethod` unset (preserving live KG facets and avoiding SVObs
  key collisions on `wikidataId/Q46107`, Dadra and Nagar Haveli, which exists
  at both State/UT and District levels).
- **District level (`Level:District`)**: `observationPeriod: P1Y`,
  `measurementMethod: dcs:NHM_HealthInformationManagementSystem`.
- **Percentage StatVars (`scalingFactor: 100`)**: All `5` percentage StatVars
  carry `scalingFactor: 100` on **both** State and District levels:
  - `Count_BirthControlEvent_Vasectomy_AsFractionOf_Count_BirthControlEvent_Sterlization`
  - `Count_BirthControlEvent_IUCDInsertion_AsFractionOf_Count_BirthControlEvent`
  - `Count_BirthEvent_LiveBirth_AsFractionOf_Count_ChildDeliveryEvent`
  - `Count_Inpatient_Deceased_AsFractionOf_Count_Inpatient`
  - `Count_DeliveryEvent_Safe_AsFractionOf_Count_DeliveryEvent`

  Legacy District TMCFs omitted `scalingFactor: 100`, causing district
  percentages (stored on a `0–100` scale) to render `100x` too large in Data
  Commons. Fixing this produces an intentional one-time `13.58%` deletion diff
  on the first migration run against the legacy baseline (`validation_config.json`
  intentionally keeps the global default `0.1%` deletion threshold for all
  subsequent refreshes; approve the one-time migration diff manually).

## Repository Files

| File | Purpose |
|---|---|
| `manifest.json` | Cloud Batch / Scheduler specification (`IndiaNHM`, weekly `0 5 * * 1`, `node_mcf: "output_files/*_stat_vars.mcf"`, `source_files` retention, `validation_config_file`). |
| `preprocess.py` | Syncs raw HMIS workbooks from GCS, resolves Country/State/UT and District names to canonical DCIDs, and writes `input_files/india_nhm_states.csv` and `input_files/india_nhm_districts.csv`. |
| `preprocess_test.py` | Hermetic unit tests covering FY parsing, HTML-`.xls` and binary `.xlsx` parsing, missing-value preservation, twin-district disambiguation, `Aizawl East/West` exclusion, DCID coverage, fail-fast errors, and GCS sync. |
| `india_nhm_pvmap.csv` | StatVarProcessor PV map with `#`-prefixed header and lowercase punctuation-free keys for all `36` StatVars and level facets. |
| `india_nhm_metadata.csv` | Minimal StatVarProcessor config (omits defaults). |
| `india_nhm_lgd_districts.csv` | Deduplicated `738`-district India LGD-to-DCID crosswalk (`StateName,DistrictCode,DistrictName,AlternateLabel,dcid`, 100% verified against live Data Commons KG). |
| `validation_config.json` | Import validation rules (`MAX_DATE_CONSISTENT`, `MIN_VALUE_CHECK` `>= 0`, `SQL_VALIDATOR` coverage/freshness across all `36` StatVars, and `SQL_VALIDATOR` guard on the `3` NL/Golden-gated StatVars). |
| `test_data/` | Representative sample inputs (`india_nhm_states_input.csv`, `india_nhm_districts_input.csv`) and expected `stat_var_processor.py` outputs (`india_nhm_output.csv`, `india_nhm_output.tmcf`) covering Country, State/UT, District, dual-level `Q46107`, and twin-district disambiguation. |

## Prerequisites & Local Execution

Run commands from the repository root (`data/`) with `.env` activated
(`./run_tests.sh -r`):

### 1. Run Unit Tests & Lint

```bash
./run_tests.sh -p statvar_imports/india_nhm
./run_tests.sh -l statvar_imports/india_nhm
```

### 2. Run Full Pipeline Locally

From `statvar_imports/india_nhm/`:

```bash
# Step 1: Sync staged workbooks from GCS and produce normalized CSVs
../../.env/bin/python preprocess.py \
  --gcs_source_prefix=gs://unresolved_mcf/india_nhm/raw_source_files \
  --raw_dir=raw_files \
  --output_dir=input_files

# Step 2: Run StatVarProcessor
../../.env/bin/python ../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/india_nhm_states.csv,input_files/india_nhm_districts.csv \
  --pv_map=india_nhm_pvmap.csv \
  --config_file=india_nhm_metadata.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output_files/india_nhm_output \
  --output_counters=counters/india_nhm_counters.csv
```

### 3. Run on Cloud Batch (Test Bucket)

From the repository root (`data/`):

```bash
./import-automation/executor/run_import.sh \
  -p datcom-infosys-dev \
  -b datcom-import-test \
  -d executor-$USER \
  -batch statvar_imports/india_nhm/manifest.json
```

## Verification Summary (Initial Migration Run)

- **Cloud Batch Job**: `indianhm-balit-20261204-045934` (`datcom-infosys-dev`,
  `us-central1`, bucket `datcom-import-test`, staging version
  `2026_12_03T21_02_15_772828_08_00`). Runnable 0 (executor + `genmcf`) exited
  `0`; Runnable 1 (BQ differ + validator) completed with `status=VALIDATION`
  solely on the intentional one-time `check_deleted_records_percent` migration
  flag below.
- **Output Volume**: `281,365` StatVarObservations across `36` StatVars and
  `738` places (`2009-03` to `2020-03`), `0` new StatVars generated (`36/36`
  reused from KG).
- **`import-tool.jar genmcf` (`input0/genmcf/report.json`)**:
  `0 fatal, 0 error(s)` across `281,365` rows and `2,824,908` existence checks.
- **Import Differ vs Production CNS Baseline (`269,088` obs → `281,365` obs,
  net `+12,277` / `+4.56%`)**:
  - **Deleted (`36,546`, `13.58%`)**: `36,183` legacy District percentage rows
    missing `scalingFactor: 100` (re-added with `scalingFactor: 100`), `142`
    mislabeled `Aizawl` sub-district rows, `130` legacy wrong-state twin
    district rows, `91` legacy fabricated state `0.0` rows.
  - **Added (`48,823`)**: `39,544` properly scaled District percentage rows
    (`36,183` facet-corrected + `3,361` recovered), `9,205` recovered District
    count rows across legacy-dropped/disambiguated districts, `74` recovered
    State rows for `Count_BirthEvent_LiveBirth_AsFractionOf_Count_ChildDeliveryEvent`
    (`2018-03` and `2020-03`).
  - **Modified (`1,638`)**: Value corrections exclusively across the `14`
    twin/colliding districts previously corrupted by legacy `difflib`/`drop_dup.py`
    (`0` state modifications).
  - **Schema Diff**: `0` added, `0` deleted, `0` modified.
- **Validation Rules (`validation_output.csv`, `7/8 PASSED`)**:
  - **PASSED (`7/8`)**: `check_empty_import`, `check_missing_refs_count`,
    `check_lint_error_count` (`0` errors), `check_india_nhm_max_date_consistent`,
    `check_india_nhm_min_value`, `check_india_nhm_coverage_and_freshness`, and
    `check_india_nhm_gated_statvars`.
  - **FAILED (`1/8`, expected one-time migration flag)**:
    `check_deleted_records_percent` (`13.58%` / `36,546` of `269,088` baseline
    observations exceeds the global `0.1%` threshold due to the intentional
    `scalingFactor: 100` District facet fix and data-quality corrections above;
    the `0.1%` threshold is intentionally preserved for all subsequent
    refreshes).
