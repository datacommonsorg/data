# India Poverty (`IndiaPoverty`)

> **[Archived]**: This import (`IndiaPoverty`) is no longer refreshed because no new survey-based NITI Aayog National Multidimensional Poverty Index (NFHS) release has been published after the July 2023 Progress Review (NFHS-4 2015–16 revised & NFHS-5 2019–21 actuals), and the Planning Commission Lakdawala series (1974–2005) is discontinued. Historical 1974–2021 observations remain live in Data Commons, and the archived raw source files are available in the [public GCS archive](https://console.cloud.google.com/storage/browser/datacommons_public/import/archive/scripts/india_niti/india_poverty/IndiaPoverty/2026_12_15/source_files).

## 1. Overview
- **Import Name:** `IndiaPoverty`
- **Import Type:** `CustomScript` (`scripts/india_niti/india_poverty/download.py`, `scripts/india_niti/india_poverty/process_india_poverty.py`, and static `India_Poverty1.tmcf`)
- **Upstream Sources & License:**
  - NITI Aayog *India National Multidimensional Poverty Index: A Progress Review 2023* (NFHS-4 2015–16 revised & NFHS-5 2019–21 actuals): `https://www.niti.gov.in/sites/default/files/2023-08/India-National-Multidimentional-Poverty-Index-2023.pdf`
  - Planning Commission of India (Lakdawala Expert Group Uniform Recall Period poverty estimates, 1973–74 to 2004–05): stored as static baselines in `historical_data/India_Poverty1.csv` (1974–1994; Economic Survey 1997–98 Ch. 10: `https://www.indiabudget.gov.in/budget_archive/es97-98/chap101.pdf`) and `historical_data/India_Poverty2.csv` (2005 social-group rates; original upstream portal `https://socialjustice.gov.in/common/76672` and `https://socialjustice.gov.in/writereaddata/UploadFile/66961650351779.pdf` are discontinued and return `HTTP 503`, so the verified historical CSV is retained unchanged apart from `measurementMethod` and J&K `Q1180 -> Q66278313`).
  - **License:** Government Open Data License – India (`PublicDomain`, `https://ndap.niti.gov.in/static/media/Gazette_Notification_OGDL.bce101da.pdf`)
- **Geographic Coverage (`37` entities in Table 3; `22` entities in Table 2; Country in Table 1):**
  - All-India (`country/IND`)
  - `28` States (`wikidataId/Q*`)
  - `8` Union Territories (post-2019/2020 reorganization: Andaman & Nicobar Islands `wikidataId/Q40888`, Chandigarh `wikidataId/Q43433`, merged Dadra & Nagar Haveli and Daman & Diu `wikidataId/Q77997266`, Delhi `wikidataId/Q1353`, Jammu & Kashmir `wikidataId/Q66278313`, Ladakh `wikidataId/Q200667`, Lakshadweep `wikidataId/Q26927`, Puducherry `wikidataId/Q66743`)
- **Date Coverage:**
  - `1974`, `1978`, `1983`, `1988`, `1994`, `2005`: Planning Commission Lakdawala URP (`1973–74` to `2004–05`, mapped to survey end-year)
  - `2016`, `2021`: NITI Aayog National MPI (`2015–16` NFHS-4 revised -> `"2016"`; `2019–21` NFHS-5 actuals -> `"2021"`)
- **StatVars Covered (`10`):**
  - `Count_Person_BelowPovertyLevelInThePast12Months`
  - `Count_Person_BelowPovertyLevelInThePast12Months_AsFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Rural_BelowPovertyLevelInThePast12Months`
  - `Count_Person_Rural_BelowPovertyLevelInThePast12Months_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Urban_BelowPovertyLevelInThePast12Months`
  - `Count_Person_Urban_BelowPovertyLevelInThePast12Months_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Rural_BelowPovertyLevelInThePast12Months_ScheduledCaste_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Rural_BelowPovertyLevelInThePast12Months_OtherBackwardClass_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Urban_BelowPovertyLevelInThePast12Months_ScheduledCaste_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)
  - `Count_Person_Urban_BelowPovertyLevelInThePast12Months_OtherBackwardClass_AsAFractionOf_Count_Person` (`Percent`, `scalingFactor: 100`)

---

## 2. Methodology & Data Fixes
- Separates consumption-expenditure monetary poverty (Tables 1 & 2, `dcid:PlanningCommission_Lakdawala`) from multidimensional poverty headcount ratios (Table 3, `dcid:NITI_NationalMPI`) via explicit `measurementMethod` values.
- Remaps legacy Table 2 Jammu & Kashmir identifier `wikidataId/Q1180` to canonical `wikidataId/Q66278313`.
- Updates Table 3 directly from NITI Aayog *National Multidimensional Poverty Index: A Progress Review 2023* (pages 36–37, cross-checking both summary tables), replacing misdated/reorganized UT entries with:
  - Corrected `observationDate` (`"2016"` for revised `2015–16` NFHS-4 estimates; `"2021"` for `2019–21` NFHS-5 actuals)
  - Canonical UT DCIDs (`wikidataId/Q66743` for Puducherry, merged `wikidataId/Q77997266` for Dadra & Nagar Haveli and Daman & Diu, `wikidataId/Q66278313` for Jammu & Kashmir, and split `wikidataId/Q200667` for Ladakh).

---

## 3. Files
- `download.py`: Downloads and validates (`%PDF` magic bytes, atomic `0o644` write) the July 2023 NITI Aayog Progress Review PDF into `raw_data/`.
- `download_test.py`: Hermetic unit tests for `download.py` covering HTTP error propagation, soft-404 non-PDF rejection, session lifecycle, and CLI argument handling.
- `process_india_poverty.py`: Parses the local July 2023 NITI Aayog Progress Review PDF via `pdftotext`, applies Table 1–2 remediation, and atomically writes `output/India_Poverty{1,2,3}.csv`.
- `process_india_poverty_test.py`: Hermetic unit tests covering fixture end-to-end parity, cross-page consistency checks, unmapped-region and parse-guard errors, missing local PDF error handling, `pdftotext` failure/timeout handling, and atomic all-or-nothing validation (zero partial writes on failure).
- `India_Poverty1.tmcf`: Shared 7-column template MCF (`observationAbout`, `observationDate`, `value`, `variableMeasured`, `unit`, `scalingFactor`, `measurementMethod`).
- `historical_data/India_Poverty{1,2}.csv`: Baseline Planning Commission Lakdawala tables (`1974–1994` national rural/urban counts & rates; `2005` state/national social-group rates).
- `test_data/`: Minimal text/CSV fixtures and expected outputs for hermetic unit tests.

---

## 4. How to Run
- **Prerequisites:** Python 3.11+ with `requests`/`urllib3`, Poppler `pdftotext` installed on `$PATH`, and **Java 17+** (for `dc-import` / `run_import_tool.sh`).
- **Working directory:** Run all commands below from the repository root (`datacommonsorg/data`).

1. **Download the 2023 NITI Aayog Progress Review PDF into `raw_data/`:**
   ```bash
   python3 scripts/india_niti/india_poverty/download.py
   ```
2. **Generate remediated CSVs from the downloaded local PDF (`raw_data/India-National-Multidimentional-Poverty-Index-2023.pdf`):**
   ```bash
   python3 scripts/india_niti/india_poverty/process_india_poverty.py
   ```
   Or specify a custom local PDF path:
   ```bash
   python3 scripts/india_niti/india_poverty/process_india_poverty.py \
     --pdf_path=scripts/india_niti/india_poverty/raw_data/India-National-Multidimentional-Poverty-Index-2023.pdf
   ```
3. **Run hermetic unit tests (from repository root):**
   ```bash
   ./run_tests.sh -p scripts/india_niti/india_poverty/
   ```
4. **Validate with Data Commons Import Tool (`dc-import`):**
   - **With existence checks (`-e=true`, requires `DC_API_KEY`):** Export `DC_API_KEY` first (`export DC_API_KEY="<your-key>"`). Until `PlanningCommission_Lakdawala` and `NITI_NationalMPI` in `measurement_methods.mcf` are ingested into the Data Commons KG, include that schema `.mcf` file in the `genmcf` inputs so `-e=true` resolves them locally:
     ```bash
     export DC_API_KEY="<your-key>"
     import-automation/executor/scripts/run_import_tool.sh \
       -o=scripts/india_niti/india_poverty/output/genmcf \
       -r=LOCAL \
       -e=true \
       genmcf \
       scripts/india_niti/india_poverty/India_Poverty1.tmcf \
       scripts/india_niti/india_poverty/output/India_Poverty*.csv \
       <path-to-schema>/measurement_methods.mcf
     ```
     > **Important:** Passing `measurement_methods.mcf` also emits `instance_mcf_nodes.mcf` (`87` schema nodes) alongside `table_mcf_nodes_*.mcf` (`214` observations) in `output/genmcf/`. **Exclude `instance_mcf_nodes.mcf`** from staging/ingestion—only shard and ingest `table_mcf_nodes_India_Poverty*.mcf`. Once the schema is live in KG, omit `measurement_methods.mcf`.
   - **Offline generation without `DC_API_KEY`:** Omit `measurement_methods.mcf` (produces identical `214` observation nodes with no `instance_mcf_nodes.mcf`) and pass **both** `-s=false -sr=false` (`--stat-checks=false --summary-report=false`) alongside `-e=false`:
     ```bash
     import-automation/executor/scripts/run_import_tool.sh \
       -o=scripts/india_niti/india_poverty/output/genmcf \
       -r=LOCAL \
       -e=false -s=false -sr=false \
       genmcf \
       scripts/india_niti/india_poverty/India_Poverty1.tmcf \
       scripts/india_niti/india_poverty/output/India_Poverty*.csv
     ```
     *(Note: `-e=false` alone still queries `/v2/node` during default stat checks (`HTTP 401`), and `-s=false` without `-sr=false` throws a `NullPointerException` at `Processor.java:144` because `--summary-report` defaults to `true`.)*

---

## 5. Refresh Procedure
This is a **manual, one-time remediation import** (`NoAutomaticRefresh`, with no `manifest.json` and no automated refresh schedule): Planning Commission Lakdawala series are discontinued (`1974–2005`), and no official NFHS survey round beyond NFHS-5 (`2019–21`) has been published by NITI Aayog.

If NITI Aayog publishes a future NFHS-based National MPI Progress Review PDF:
1. Update `MPI_2023_PDF_URL` / `MPI_2023_PDF_FILENAME` in `download.py`, and update `DEFAULT_PDF_PATH` (plus page numbers, `REGION_TO_DCID`, or expected row counts if the table layout or UT/state list changes) in `process_india_poverty.py`.
2. Re-run `download.py` and `process_india_poverty.py` from repository root, update unit test fixtures in `test_data/`, and run `./run_tests.sh -p scripts/india_niti/india_poverty/`.
3. Run `dc-import genmcf`, shard `table_mcf_nodes_India_Poverty*.mcf` (excluding `instance_mcf_nodes.mcf`), upload to a new dated GCS/CNS folder, run `import_differ.py` against the previous prod version, and update the google3 manifest/provenance CL.

---

## 6. Verification Summary
- **Generated CSV Counts:** Table 1 = `30` rows, Table 2 = `110` rows, Table 3 = `74` rows (`37` places × `2` survey rounds), **Total = `214` observations**.
- **`dc-import genmcf`:** `214` `StatVarObservation` nodes generated (`140` `PlanningCommission_Lakdawala`, `74` `NITI_NationalMPI`), `0` fatal errors, `0` errors.
