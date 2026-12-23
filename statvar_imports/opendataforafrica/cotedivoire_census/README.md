# Côte d'Ivoire Census Data Commons Import (`Cotedivoire_Census`)

## 1. Overview & Dataset Information

- **Source**: [Côte d'Ivoire Open Data for Africa](https://cotedivoire.opendataforafrica.org/)
- **Publisher**: National Institute of Statistics / National Agency of Statistics (ANStat), Côte d'Ivoire
- **License**: Creative Commons Attribution 4.0 ([Terms of Use](https://cotedivoire.opendataforafrica.org/legal/termsofuse), `dcid:CreativeCommonsAttributionLicense`)
- **Import Type**: `Semi-Automated` (`GCPCloudRunSemiAutomaticRefresh` — Cloudflare anti-bot challenges on `cotedivoire.opendataforafrica.org` return `HTTP 403` to headless GCP VMs, requiring manual browser export and CSV staging to GCS followed by automated Cloud Batch `stat_var_processor.py` execution, validation, and `autogit` import-group CNS promotion)
- **Processing Architecture**: Zero-preprocessing pipeline — `download.sh` copies staged `*.csv` files from GCS directly into `input_files/` and caches `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` once in `cache/stat_vars.mcf`, and `tools/statvar_importer/stat_var_processor.py` performs all schema mapping, overlap filtering (`#Filter`), quarterly/monthly date parsing (`#Regex`/`#Eval`), and 5-year age aggregation (`#Aggregate,sum` with `DataCommonsAggregate`) natively via per-table PVMaps.
- **Schedule**: Weekly (Every Monday at 05:30 UTC — `30 05 * * 1`)
- **Coverage**: Demographics, Census (RGPH 2014 & RGPH 2021), Economy, External Trade, Public Debt, Industrial Production, Commercial Turnover, Labor Force, Education, Health, and Vital Statistics at country, autonomous district, region, department, and sub-prefecture levels (1988–2026)
- **Entity Resolution**:
  - National level: `country/CIV`
  - Sub-national levels: Autonomous districts, regions, departments, and sub-prefectures pre-resolved to Wikidata DCIDs (`wikidataId/Q*`) via `places_resolved.csv` (for `{Data}` tables) and explicit place mappings in `jgwlmgg_pvmap.csv`, `ojtbus_pvmap.csv`, and `pqrbsrb_places_pvmap.csv` (`IdBasedKgResolution`).

## 2. Directory Layout & Artifacts

| File / Directory | Purpose |
| :--- | :--- |
| `manifest.json` | Import manifest declaring `download.sh`, 31 `stat_var_processor.py` runs (16 baseline + 15 successor tables), inputs, source artifacts, and validation |
| `validation_config.json` | Scoped SQL non-empty and per-table `MaxDate` freshness validation rules complementing base pipeline checks |
| `download.sh` | Download-only shell script fetching staged `*.csv` files from `gs://unresolved_mcf/opendataforafrica/cotedivoire_census/input_files/*.csv` into `input_files/` and caching `stat_vars.mcf` in `cache/stat_vars.mcf` |
| `*_pvmap.csv` | Per-table Property-Value schema mappings for `stat_var_processor.py` (31 tables) |
| `pqrbsrb_places_pvmap.csv` | Separate place PVMap mapping `pqrbsrb` `ID_REGION` codes (`CI` + 27 KG-resolved `CI-D-*` regions + 6 `#IgnoreRow` regions) |
| `turnover_sectors_pvmap.csv` | Shared commercial turnover sector PVMap (`ICA1`–`ICA15`) reused by `qdanpdb` and `ryfzzgf` |
| `rgph_ignored_places_pvmap.csv` | Shared PVMap (`#IgnoreRow,True`) filtering unmapped and duplicate-Wikidata `KN.A*` locality codes in `hxghsjf` and `hznvdtd` before place resolution |
| `*_metadata.csv` | Per-table processor configuration files (unified 8-column `output_columns`; `generate_statvar_mcf` and `generate_schema_mcf` use `config_flags.py` defaults) |
| `places_resolved.csv` | Unified place resolver mapping `291` disjoint place keys (`252` RGPH `KN.A*` codes + `26` French region names + `13` `R1..D12` education region/department codes) to `wikidataId/Q*` |
| `provenance.mcf` | Provenance metadata node listing all 31 upstream dataset URLs under `sourceDataUrl` |
| `statvar_test_config.json` | Hermetic regression test configuration executed by `statvar_imports/statvar_imports_test.py` covering all 31 tables |
| `test_data/` | Representative `< 100`-row input, expected CSV, and expected TMCF fixtures (`<table>_input.csv`, `<table>_output.csv`, `<table>_output.tmcf`) for all 31 tables plus compact `existing_stat_vars.mcf` |

## 3. Dataset Mapping Index (31 Tables)

### 3.1 Baseline Tables (16 Legacy Tables Preserved for 0% Deletions)

1. `CIEI2010R`: Economic Indicators (Nominal GDP, Nominal Per-Capita GDP, Real GDP Growth Rate, Exports, Imports, Expenditure Share of GDP, Total & Outstanding Debt; `country/CIV`, 2003–2013)
2. `akfhutb`: Detailed Health Sector Indicators — hospitals, clinics, pharmacies, maternity centers, hospital beds, doctors, nurses, midwives, lab technicians, pharmacists, BCG vaccination, malaria incidence, and skilled birth attendance (`country/CIV`, 2000–2021)
3. `bdwcmfd`: Demographic & Vital Statistics — mean age at childbearing, life expectancy by sex, infant/under-5/crude mortality rates, and population growth rate (`country/CIV`, 2015–2020)
4. `hxghsjf`: General Population and Housing Census (RGPH 2014) — population by sex, sex ratio, households, and household size across `252` localities (`ID_REGION` via `places_resolved.csv` + `rgph_ignored_places_pvmap.csv`, 2014)
5. `hznvdtd`: General Population and Housing Census (RGPH 2021) — population by sex, sex ratio, households, and household size across `252` localities (`ID_REGION` via `places_resolved.csv` + `rgph_ignored_places_pvmap.csv`, 2021)
6. `jgwlmgg`: R3 Labor Force Statistics by Gender (`Count_Person_InLaborForce*`) across 7 departments (`ID_DEPARTEMENT` mapped directly to `dcid:wikidataId/Q*`, 2017–2021)
7. `jynwpug`: Harmonised Industrial Production Index (IHPI, Base 2015) across 31 industrial sectors (`country/CIV`, monthly `P1M`, 2018-12–2026-10+)
8. `kcnetge`: Public General Secondary Teachers by Category (1st Cycle, 2nd Cycle, Contractual) and Gender across 4 departments (`ID_DÉPARTEMENT` via `places_resolved.csv`, 2020–2021)
9. `ojtbus`: Population in Labor Force by Gender across 2 departments (`ID_DEPARTEMENT` mapped directly to `dcid:wikidataId/Q*`, 2017–2021)
10. `qdanpdb`: Quarterly Turnover Index in Commerce and Services (Base 2008) across 15 commercial sectors (`country/CIV`, quarterly `P3M`, 2015-Q1–2021-Q4)
11. `rimffwf`: Private General Secondary Teachers by Category (Permanent, Civil Servant Vacancy, Non-Civil Servant Vacancy) and Gender across 4 departments (`ID_DÉPARTEMENT` via `places_resolved.csv`, 2020–2021)
12. `saxmnv`: General Secondary Education Classrooms, Students, and Teachers by Cycle (Lower/Upper Secondary) across 4 departments (`ID_DÉPARTEMENT` via `places_resolved.csv`, 2020–2021)
13. `wayfqyd`: School Establishments, Classrooms, Students, and Teachers by Public/Private/Total Status and Gender across 13 regions/departments (`ID_DÉPARTEMENT` via `places_resolved.csv`, 2021)
14. `wwamxhe`: Regional Population by Sex across 26 regions/autonomous districts (`NOM_REGION` via `places_resolved.csv`, 2013–2024)
15. `yukugyf`: National Population by 5-Year Age Groups (`0-4` through `80+`; `country/CIV`, 1988–2021)
16. `yxrzxug`: National Population by Sex (`country/CIV`, 1995–2023)

### 3.2 Active Successor Tables (15 Tables Refreshing Frozen Legacy Series)

17. `akruxeb`: External Trade — Monthly Exports & Imports (`TXG_FOB_XDC`, `TMG_CIF_XDC`; `country/CIV`, `P1M`, `unit: XOF`, `#Multiply: 10^9`, 2010-01–2026-11). Supersedes `CIEI2010R` exports/imports; `imoxplc` is omitted because it duplicates the same monthly series at lower rounding precision.
18. `bykjjxd`: National Demographic, Vital Statistics, and Per-Capita GDP Indicators (`country/CIV`, `P1Y`) — extends `yxrzxug` population by sex (`2024–2025`), extends `bdwcmfd` growth rate, life expectancy by sex, and infant mortality (`2021–2025`), emits canonical under-5 mortality `Count_MortalityEvent_5OrLessYears_AsAFractionOf_Count_BirthEvent_LiveBirth` (`2015–2025`), and refreshes nominal GDP per capita (`unit: XOF`, `#Multiply: 10^3`, `2015–2023`).
19. `esjzblg`: Health Personnel by Health Region — National Total (`R36`) doctors, pharmacists, nurses, midwives, and laboratory technicians (`country/CIV`, `P1Y`, `> 2021` -> `2024`).
20. `fmxufuc`: Annual National Accounts — Real GDP Growth Rate (`I19`; `country/CIV`, `P1Y`, `unit: Percent`, `2020–2024`).
21. `gndwthf`: Vaccination Coverage by Health Region — National Total (`R34`) BCG coverage (`E1`; `country/CIV`, `P1Y`, `unit: Percent`, `scalingFactor: 100`, `> 2021` -> `2024`).
22. `iktftmg`: Health Sector Indicators — Total Hospital Beds (`I27`; `country/CIV`, `P1Y`, `> 2020` -> `2021`).
23. `jnisizd`: Quarterly National Accounts — Nominal GDP (`COUR25`, `TYPE1`; `country/CIV`, `P3M`, `unit: XOF`, `#Multiply: 10^6`, `2015-03–2026-03`).
24. `kltuzfe`: Secondary Education Teachers Total (`EDUC6`; `country/CIV`, `P1Y`, `2011–2025`).
25. `maanzcd`: National Population by Single-Year Age Aggregated to 5-Year Age Groups (`5-9` through `80+`; `country/CIV`, `P1Y`, `#Aggregate,sum` -> `measurementMethod: DataCommonsAggregate`, `> 2021` -> `2022–2023`; ages `0-4` excluded because `meyojzc` emits official unaggregated `0-4` counts for `2022–2024`).
26. `meyojzc`: National Demographic Indicators — Crude Mortality Rate (`I16`, `> 2020` -> `2021–2024`), Mean Mother's Age at Childbearing (`I20`, `> 2020` -> `2021–2024`), and Population Ages 0–4 (`I7`, `> 2021` -> `2022–2024` on the unaggregated facet).
27. `nixyxhe`: Quarterly Public Debt Outstanding (`I1`; `country/CIV`, `P3M`, `unit: XOF`, `#Multiply: 10^9`, `2019-03–2023-06`).
28. `peadbvc`: Secondary Education Teachers by Gender (`EDU7` Male, `EDU8` Female; `country/CIV`, `P1Y`, `2011–2025`).
29. `pqrbsrb`: Secondary Schools, Classrooms, and Students by Gender across National (`CI`) and 27 KG-resolved Regions including Poro (`wikidataId/Q22080932`) (`I1–I5`, `ID_SEXE:T`; `P1Y`, `> 2021` -> `2022–2025`; 6 remaining regions `#IgnoreRow`-ed under `TODO(b/592107924)`).
30. `ryfzzgf`: Monthly Turnover Index in Commerce and Services (Base 2015) across all 15 commercial sectors (`ICA1–ICA15`; `country/CIV`, `P1M`, `measurementMethod: BaseYear2015`, `2022-01–2026-09`).
31. `xuykfrc`: Health Infrastructure by Health Region — National Total (`R34`) health establishments, general hospitals, regional hospitals, and university hospitals (`E1, E3, E4, E5`; `country/CIV`, `P1Y`, `> 2021` -> `2024`).

## 4. Semi-Automated Refresh Procedure

### 4.1 Manual Browser Export & GCS CSV Staging
Because `cotedivoire.opendataforafrica.org` blocks automated server requests via Cloudflare (`HTTP 403`):
1. Open any updated dataset URL (`https://cotedivoire.opendataforafrica.org/<table_id>`) in an authenticated desktop browser and export it as CSV (or export SDMX XML and convert locally to normalized UTF-8 CSV named `<table_id>.csv`).
2. Keep all 31 active/baseline `.csv` files together under the GCS staging prefix and mirror the public cache prefix:
   ```bash
   gcloud storage rsync --delete-unmatched-destination-objects \
     local_csvs/ gs://unresolved_mcf/opendataforafrica/cotedivoire_census/input_files/
   gcloud storage rsync --delete-unmatched-destination-objects \
     local_csvs/ gs://datacommons_public/unresolved_mcf/opendataforafrica/cotedivoire_census/input_files/
   ```
3. When staging newer exports (such as monthly `jynwpug`, `ryfzzgf`, `akruxeb`, or quarterly `jnisizd`), bump the corresponding `MaxDate` freshness floors in `validation_config.json` so staleness continues to be caught on future refreshes.

### 4.2 Automated Pipeline Execution
On each scheduled run (`30 05 * * 1`), `manifest.json` executes:
1. **`download.sh`**: Copies all staged `*.csv` files from `gs://unresolved_mcf/opendataforafrica/cotedivoire_census/input_files/*.csv` directly into `input_files/` and fetches `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` once into `cache/stat_vars.mcf`.
2. **`stat_var_processor.py`**: Processes each of the 31 tables into `output/<table>.csv`, `output/<table>.tmcf`, and any new schema nodes `output/<table>*.mcf`, writing counters to `counters/<table>_counters.csv`.
3. **Validation**: Runs global validation rules (`DELETED_RECORDS_PERCENT <= 0.1`, `EMPTY_IMPORT_CHECK`, `MISSING_REFS_COUNT`, `LINT_ERROR_COUNT`) merged with `validation_config.json`.

## 5. Running Locally & Testing

All commands below assume working directory is the repository root (`data/`):

```bash
# 1. Run hermetic StatVar Processor regression tests for all 31 tables
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/opendataforafrica/cotedivoire_census

# 2. Run Python lint and formatting checks
./run_tests.sh -l

# 3. Example single-table StatVar Processor run (maanzcd)
.env/bin/python tools/statvar_importer/stat_var_processor.py \
  --input_data=statvar_imports/opendataforafrica/cotedivoire_census/input_files/maanzcd.csv \
  --pv_map=statvar_imports/opendataforafrica/cotedivoire_census/maanzcd_pvmap.csv \
  --config_file=statvar_imports/opendataforafrica/cotedivoire_census/maanzcd_metadata.csv \
  --output_path=statvar_imports/opendataforafrica/cotedivoire_census/output/maanzcd \
  --output_counters=statvar_imports/opendataforafrica/cotedivoire_census/counters/maanzcd_counters.csv \
  --existing_statvar_mcf=statvar_imports/opendataforafrica/cotedivoire_census/cache/stat_vars.mcf
```

## 6. Known Pre-Existing KG Issues (Deferred for Phase 2)

To preserve 1:1 StatVar parity (`0%` deletions against the existing Knowledge Graph baseline), the following pre-existing live-KG mappings remain intentionally unchanged and are tracked under dedicated Phase 2 follow-up bug `b/592107924` (`TODO(b/592107924)` in the PVMaps) for a coordinated follow-up PR and CL:

1. **`CIEI2010R_pvmap.csv`**: Legacy 2003–2013 monetary indicators (`KN.B1`, `KN.B8`, `KN.B9`, `KN.B25`, `KN.B26`) use `#Multiply,1000000` (`10^6`) instead of `1000000000` (`10^9`), and `KN.B1`, `KN.B2`, `KN.B8`, `KN.B9`, `KN.B25`, `KN.B26` use `unit,XAF` instead of `unit,XOF`. All new successor monetary tables (`akruxeb`, `bykjjxd`, `jnisizd`, `nixyxhe`) emit `unit,XOF` with true scaling.
2. **`bdwcmfd_pvmap.csv`**: Legacy 2015–2020 under-5 mortality (`Taux de Mortalité des populations de moins de 5 ans`) maps to `age,Years5Onwards` (`Count_MortalityEvent_5OrMoreYears_AsAFractionOf_Count_BirthEvent_LiveBirth`); `bykjjxd_pvmap.csv` emits the canonical `age,YearsUpto5` series (`Count_MortalityEvent_5OrLessYears_AsAFractionOf_Count_BirthEvent_LiveBirth`, 2015–2025).
3. **`kcnetge_pvmap.csv`**: Lower-secondary teachers (`CEN6`, *Professeur de Collège (1er Cycle)*) map to `facultyType,UniversityAndCollegeTeacher`.
4. **`wwamxhe_pvmap.csv` & `pqrbsrb_places_pvmap.csv` (optional coverage follow-up)**: 6 regions (`SAN-PEDRO`, `GOH`, `BERE`, `LA ME`, `NAWA`, `MORONOU`) remain `#IgnoreRow`-ed in `pqrbsrb_places_pvmap.csv` (and 7 including `PORO` in `wwamxhe_pvmap.csv` for Phase 1 parity) pending KG Wikidata resolution under `b/592107924`.
