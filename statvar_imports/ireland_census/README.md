# Ireland_Census

This import ingests Ireland Demographics, Health, Vital Statistics, and Economy data from the Central Statistics Office (CSO) of Ireland at country (`country/IRL`), county, and city levels.

## Source URLs

- `https://data.cso.ie/table/FY002` (Census population by age and gender)
- `https://data.cso.ie/table/VSD30` (Suicides by area of residence)
- `https://data.cso.ie/table/VSD31` (Historical national suicides archive, 1950–2021)
- `https://data.cso.ie/table/VSA30` (Irish Life Tables — life expectancy)
- `https://data.cso.ie/table/VSA09` (Deaths and death rates)
- `https://data.cso.ie/table/VSD24` (Historical archive 2007–2019 finalized Deaths Occurring from external causes, 6 ICD-10 groups)
- `https://data.cso.ie/table/VSA101` (2020–latest finalized Deaths Occurring, external causes `V00-Y98` by county)
- `https://data.cso.ie/table/VSD54` (2022–latest provisional Deaths Registered, external causes `V01-Y89` by county)
- `https://data.cso.ie/table/VSD51` (2022–latest provisional Deaths Registered, national 6-cause external breakdown)
- `https://data.cso.ie/table/VSA03` (Total births and deaths registered)
- `https://data.cso.ie/table/FY003B` (Census population by gender)
- `https://data.cso.ie/table/FY001` (Population at each census)
- `https://data.cso.ie/table/FY031` (Census population by religion)
- `https://data.cso.ie/table/CNA22` (Historical archive 1981–2016 employment)
- `https://data.cso.ie/table/FY047A` (Census 2022 employment by administrative county)

## Prerequisites

- Python 3.12 with repository dependencies installed (see repo root `run_tests.sh -r` / `.env`).
- Outbound HTTPS access to `https://ws.cso.ie/` for CSO PxStat CSV downloads.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when running `run.sh` locally (unit and StatVar processor tests use local fixtures under `test_data/` and require no network/GCS access).

## Working Directory and Local Execution

Run download, preprocessing, and processing commands from **`statvar_imports/ireland_census/`**:

```bash
cd statvar_imports/ireland_census

# 1. Download all 15 raw CSO PxStat CSVs unmodified into input_files/
python3 download_script.py

# 2. Build merged/deduplicated CSVs in staged_inputs/
python3 preprocess.py

# 3. Generate cleaned CSV/TMCF outputs in output_files/
sh run.sh
```

Run unit and StatVar processor regression tests from the **repository root**:

```bash
python3 -m unittest discover -v -s statvar_imports/ireland_census -p '*_test.py'
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/ireland_census
```

## Preprocessing Summary

`preprocess.py` leaves all raw downloads in `input_files/` unmodified and writes three staged CSVs atomically into `staged_inputs/`:

1. `staged_inputs/suicides_with_aa1_aa2.csv`: removes State-level 2008–2021 rows from `VSD30` that overlap with `VSD31` (1950–2021).
2. `staged_inputs/population_by_employment.csv`: merges historical `CNA22` (1981–2016) with Census 2022 `FY047A` (filtered to `Population Aged 15 Years and Over` and `All ages`), normalizing CSO administrative county names (including CSO's double-spaced `Mayo  County Council` typo) to match `places_resolver.csv`.
3. `staged_inputs/deaths_from_external_causes.csv`: combines `VSD24` + `VSA101` under `measurementMethod: CSO_DeathsOccurring` and `VSD54` + `VSD51` under `measurementMethod: CSO_DeathsRegisteredProvisional`, asserting that every expected canonical cause label is present in each source before merging.

## Refresh Procedure

- **Automated cadence:** Configured in `manifest.json` (`cron_schedule: "0 05 * * 5"`, weekly Friday 05:00 UTC) and executed in Cloud Batch via `download_script.py`, `preprocess.py`, and `run.sh`.
- **First post-fix rollout note:** Because the previous production baseline for `input2` (`irl_external_cause_of_death_output`) contained only 1 spurious `Count_Death` observation (caused by prior UTF-7 `+AC0-` PVMap corruption), removing that 1 bogus row triggers `check_deleted_records_percent` (`1 / 1 = 100% > 0.1%`) on the first post-merge production run, landing in `ImportStatus.VALIDATION`. Manually approve that first run once to promote it to `STAGING`; subsequent refreshes compare against the full multi-thousand-row `input2` output and pass automatically under the default `0.1%` threshold.

## Data Caveats

- **External-cause mortality methodology separation (`input2`):**
  - Finalized **Deaths Occurring** (`VSD24` 2007–2019 `V01-Y98` and `VSA101` 2020–latest finalized `V00-Y98`) are emitted with `measurementMethod: dcs:CSO_DeathsOccurring`.
  - Provisional **Deaths Registered** (`VSD54` county totals and `VSD51` national 6-cause breakdown, 2022–latest `V01-Y89`) are emitted with `measurementMethod: dcs:CSO_DeathsRegisteredProvisional`.
  - Separating these two series avoids mixing methodologies in the same year: coroner-inquest registration lag in Ireland makes provisional Deaths Registered totals 10%–33% lower than finalized Deaths Occurring totals for the same calendar year, and keeping them distinct ensures `VSD54` totals match the sum of `VSD51` sub-causes in every year while preventing annual deletions when `VSA101` publishes a newly finalized year.
- **Administrative boundary discontinuities (`input2` and `input10`):**
  - Following Ireland's 2014 local government reform, CSO reports merged `Limerick City & County Council` and `Waterford City & County Council` in `FY047A`, `VSA101`, and `VSD54`. To match existing `FY003B` place resolution (`places_resolver_gender.csv`), these map to county DCIDs `wikidataId/Q178283` (Limerick County) and `wikidataId/Q184594` (Waterford County), introducing step increases of ~61%–130% across `2016→2022` (`input10`) and `2019→2020` (`input2`) relative to pre-merger county-only counts.
  - Cork City (`wikidataId/Q36647`) and Cork County (`wikidataId/Q162475`) remain separate, but Cork City's May 2019 boundary expansion shifts population and employment from Cork County into Cork City between Census 2016 and Census 2022.

## Metadata & Place Resolution

- **Place levels:** Country (`country/IRL`), Administrative Area 1, and Administrative Area 2 (resolved to `wikidataId/*` via `places_resolver*.csv`).
- **StatVars:** Demographics, vital statistics, and employment StatVars defined in Data Commons schema (`ireland_statvar.mcf`).
