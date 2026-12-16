# Uganda Census Data Commons Import

## 1. Overview & Dataset Information

- **Source**: [Uganda Bureau of Statistics (UBOS) NPHC 2024 Portal](https://statistics.ubos.org/nphc/)
- **Publisher**: Uganda Bureau of Statistics (UBOS)
- **Import Type**: `Automated` (`UBOS NPHC 2024 direct portal download`)
- **Release Frequency**: Annual (`P1Y`)
- **Cron Schedule**: `0 5 * * 1` (Monday 05:00 UTC)
- **Coverage**: Demographics, Households, Special Age Groups, Unemployment Rate (`15+`), Literacy (`10+`), Pre-Primary/Primary/Secondary Enrollment, Fertility Rate, Life Expectancy, and Census Population Trends (1969 – 2024)
- **Entity Resolution**:
  - National level: `country/UGA` (`45,905,417` total population in NPHC 2024)
  - Regional level: Central (`wikidataId/Q429685`), Eastern (`wikidataId/Q2559220`), Northern (`wikidataId/Q2559686`), Western (`wikidataId/Q2559188`)
  - District / City level: All 146 NPHC 2024 districts and cities resolved via `places_resolved.csv` (`wikidataId/...` DCIDs and `country/UGA_TeregoDistrict`)
  - Special areas: Apaa (`country/UGA_Apaa`) and Conflict Areas (`country/UGA_ConflictAreas`) via `nphc_2024_places.mcf`

## 2. Directory Layout & Artifacts

| File / Directory | Purpose |
| :--- | :--- |
| `manifest.json` | Import manifest declaring scripts, inputs, and validation configuration |
| `validation_config.json` | Import validation rules for NPHC 2024 freshness (`>= 2024`), place coverage (`>= 152` core / `>= 148` tables), and national population reconciliation |
| `download.sh` | Shell script to stage `nphc_2024_places.mcf` and run `download_ubos_nphc.py` |
| `download_ubos_nphc.py` | Python downloader fetching NPHC 2024 Excel tables, regional projections API, and national profile JSON directly from `statistics.ubos.org` |
| `download_ubos_nphc_test.py` | Hermetic unit tests for `download_ubos_nphc.py` and CSV output verification |
| `nphc_2024_places.mcf` | Provisional place node definitions (`country/UGA_Apaa`, `country/UGA_TeregoDistrict`, `country/UGA_ConflictAreas`) |
| `places_resolved.csv` | Place resolver mapping from UBOS district/city/region names to Data Commons DCIDs |
| `nphc_2024_pvmap.csv` | Property-Value schema mappings for `stat_var_processor.py` |
| `nphc_2024_metadata.csv` | Processor configuration file |
| `input_files/` | Downloaded raw UBOS files (`raw/`) and normalized `ubos_nphc_2024.csv` (`.gitignore` excluded) |
| `counters/` | Runtime counters output directory (`.gitignore` excluded) |
| `test_data/` | Small hermetic unit test input/output fixtures |
| `output/` | Generated CSV observations, TMCF, and place MCF files (`.gitignore` excluded) |

## 3. Data Sources & Preservation of Historical Data

- **Live NPHC 2024 Sources (`download_ubos_nphc.py`)**:
  1. `https://statistics.ubos.org/nphc/resources/NPHC-2024-Subcounty-Profiles-Excel-Tables.xlsx` (`Table1`, `Table2`, `Table3`, `Table11`) — district, Apaa, and national 2024 counts.
  2. `https://statistics.ubos.org/nphc/api/get_projections.php` (`?meta=1` and `?scope=<subregion>&year=2025&series=1`) — aggregates official `census_2024`, `census_male`, `census_female` totals by region.
  3. `https://statistics.ubos.org/pesdash/json/UGANDAS%20PROFILE.json` — national historical census series (1969, 1980, 1991, 2002, 2014), growth rates (1969–2024), literacy, school learners, fertility rate, and life expectancy (2024).
- **Historical Sub-National / Health / Education Series (`1969–2016`)**:
  - Previously ingested legacy resolved MCFs from `2026_11_13T01_04_54_734629_08_00/input{0..3}/genmcf/*.mcf` are preserved under `gs://datcom-prod-imports/statvar_imports/opendataforafrica/uganda_census/Uganda_Census/historic/` so `ImportExecutor._ingest_historic_data` retains them alongside live UBOS NPHC 2024 runs.

## 4. Running Locally & Testing

Run `download.sh` and `stat_var_processor.py` from the repository root:

```bash
bash statvar_imports/opendataforafrica/uganda_census/download.sh

.env/bin/python tools/statvar_importer/stat_var_processor.py \
  --input_data=statvar_imports/opendataforafrica/uganda_census/input_files/ubos_nphc_2024.csv \
  --pv_map=statvar_imports/opendataforafrica/uganda_census/nphc_2024_pvmap.csv \
  --config_file=statvar_imports/opendataforafrica/uganda_census/nphc_2024_metadata.csv \
  --places_resolved_csv=statvar_imports/opendataforafrica/uganda_census/places_resolved.csv \
  --output_path=statvar_imports/opendataforafrica/uganda_census/output/nphc_2024 \
  --output_counters=statvar_imports/opendataforafrica/uganda_census/counters/nphc_2024_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

Run lint and unit tests:

```bash
./run_tests.sh -l
./run_tests.sh -p statvar_imports/opendataforafrica/uganda_census
```
