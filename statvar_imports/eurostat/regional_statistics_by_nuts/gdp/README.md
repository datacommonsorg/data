# Eurostat Regional GDP (`EurostatData_GDP`)

This import ingests Eurostat regional Gross Domestic Product (GDP) and GDP per inhabitant statistics (`nama_10r_3gdp`) into Data Commons using StatVar Processor.

## Overview & Dataset Coverage

- **Import name:** `EurostatData_GDP`
- **Tracking bug:** `b/594551627`
- **Geographic scope:** 1,779 European places across country (`country/{ALPHA3}`) and NUTS levels 1, 2, and 3 (`nuts/{CODE}`)
- **Temporal coverage:** Annual (`P1Y`), `2000`–present (`2024` as of current dataset release), including 751 legacy deleted historical rows (`1,505` observations covering Switzerland `2014`–`2019`, Romania `2002`–`2011`, and `nuts/IE063` `2018`) preserved in `historical_deleted.csv`
- **Output volume:** `212,580` observations (`211,075` from the live TSV + `1,505` from `historical_deleted.csv`)

### Source & License Links

- **Dataset browser:** https://ec.europa.eu/eurostat/databrowser/view/nama_10r_3gdp/default/table?lang=en
- **ESMS metadata:** https://ec.europa.eu/eurostat/cache/metadata/en/reg_eco10_esms.htm
- **License:** https://commission.europa.eu/legal-notice_en
- **Bulk SDMX TSV download URL:** https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/nama_10r_3gdp/?format=TSV&compressed=true

### StatisticalVariables, Units & Measurement Methods

| StatVar DCID | Unit (`unit`) | Measurement Method (`measurementMethod`) | Source Unit Codes |
|---|---|---|---|
| `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `Euro` (`× 10^6`) | `EurostatRegionalStatistics` | `mio_eur`, `num_eur` |
| `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `NationalCurrency` (`× 10^6`) | `EurostatRegionalStatistics` | `mio_nac`, `num_nac` |
| `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `PurchasingPowerStandard` (`× 10^6`) | `EuroBaseYear2020` | `mio_pps_eu27_2020`, `num_pps_eu27_2020` |
| `Amount_EconomicActivity_GrossDomesticProduction_Nominal_AsAFractionOf_Count_Person` | `Euro` | `EurostatRegionalStatistics` | `eur_hab` |
| `Amount_EconomicActivity_GrossDomesticProduction_Nominal_AsAFractionOf_Count_Person` | `PurchasingPowerStandard` | `EuroBaseYear2020` | `pps_hab_eu27_2020` |

## Prerequisites & Working Directory

- Repository Python virtual environment initialized under `.env/` (`./run_tests.sh -r`).
- `DC_API_KEY` exported in your shell environment (used by `stat_var_processor.py` and `genmcf` for Knowledge Graph lookups).
- Read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` via `gcloud` / ADC when running full processor commands.
- Java runtime installed when running `genmcf` / `run_local_checks.py`.
- Run manual commands from `statvar_imports/eurostat/regional_statistics_by_nuts/gdp/` (and test runner commands from the repository root).

## Download & Processing Pipeline

1. **Stage 1 — Download (`download.py`):**
   - Uses `util.download_util.download_file_from_url()` and `util.log_util` rather than `tools/sdmx_import/sdmx_cli.py` so the Eurostat SDMX 2.1 bulk TSV endpoint (`?format=TSV&compressed=true`) is saved verbatim as `nama_10r_3gdp.tsv.gz` and extracted atomically to `nama_10r_3gdp.tsv` without SDMX-ML conversion.
   - Validates the TSV header (`freq,unit,geo` with tab delimiter) and non-empty data rows before moving files into `artifacts/EurostatData_GDP/input_files/`.

   ```bash
   ../../../../.env/bin/python download.py \
     --output_folder=artifacts/EurostatData_GDP/input_files
   ```

2. **Stage 3a — Process live TSV (`eurostat_gdp`):**
   - Runs `stat_var_processor.py` directly on `artifacts/EurostatData_GDP/input_files/nama_10r_3gdp.tsv` with `eurostat_gdp_pvmap.csv,eurostat_places_pvmap.csv,observationAbout:../../../../util/country_alpha2_pvmap.csv` and `eurostat_gdp_statvar_processor_config.csv`.
   - **Scale & precision:** Multiplies million-denominated units (`mio_eur`, `mio_nac`, `mio_pps_eu27_2020`) by `1000000` and sets `output_precision_digits,12` to preserve exact IEEE-754 float64 baseline precision (`output_columns` fixes the CSV schema ending in `#input`).
   - **Place resolution:** `Cell:1:1` `#Regex` extracts 2-letter country codes into `observationAbout` (resolved via `observationAbout:../../../../util/country_alpha2_pvmap.csv` so unit codes cannot collide) and digit-containing 3–5 character NUTS codes into `nuts/{NutsGeo}` (`(?=[A-Z0-9]*[0-9])(?!EU28$)[A-Z0-9]{3,5}`). `eurostat_places_pvmap.csv` keeps the 70 letter-only NUTS1 codes (`nuts/{CODE}`) plus `#ignore` rows for `eu27_2020`, `eu28`, and 36 extra-regio (`*Z` / `*ZZ` / `*ZZZ`) codes.
   - **Unit exclusions & footnote flags:** Strips Eurostat status flags via `number_separator,", bpedusrf"` and `#ignore`s excluded unit codes (`eur_hab_eu`, `eur_hab_eu27_2020`, `mio_pps`, `pps_eu27_2020_hab`, `pps_hab`, `pps_hab_eu`).

   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/EurostatData_GDP/input_files/nama_10r_3gdp.tsv \
     --pv_map=eurostat_gdp_pvmap.csv,eurostat_places_pvmap.csv,observationAbout:../../../../util/country_alpha2_pvmap.csv \
     --config_file=eurostat_gdp_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/EurostatData_GDP/output/eurostat_gdp \
     --output_counters=artifacts/EurostatData_GDP/counters/eurostat_gdp_counters.csv
   ```

3. **Stage 3b — Process preserved historical rows (`eurostat_gdp_historical`):**
   - Runs `stat_var_processor.py` on checked-in `historical_deleted.csv` with `eurostat_gdp_historical_pvmap.csv` and `eurostat_gdp_historical_statvar_processor_config.csv` (matching the exact `output_columns` schema).
   - Both processor commands share `import_inputs[0]` in `manifest.json` via `eurostat_gdp.tmcf` and the wildcard `"cleaned_csv": "artifacts/EurostatData_GDP/output/eurostat_gdp*.csv"`.

   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=historical_deleted.csv \
     --pv_map=eurostat_gdp_historical_pvmap.csv \
     --config_file=eurostat_gdp_historical_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/EurostatData_GDP/output/eurostat_gdp_historical \
     --output_counters=artifacts/EurostatData_GDP/counters/eurostat_gdp_historical_counters.csv
   ```

4. **Validation (`validation_config.json`):**
   - Merges with the repository base validation config and adds `check_max_date_freshness` (`SQL_VALIDATOR` requiring `COALESCE(TRY_CAST(MaxDate AS INTEGER), 0) >= YEAR(CURRENT_DATE) - 3` for all StatVars in `summary_report.csv`).

## Important Files

| Path | Purpose |
|---|---|
| `manifest.json` | Import specification, sequential commands, `import_inputs`, `source_files`, `cron_schedule`, `validation_config_file` |
| `download.py`, `download_test.py` | Stage 1 Eurostat TSV downloader and mocked unit tests |
| `eurostat_gdp_pvmap.csv` | StatVar, unit scaling, excluded unit, country/NUTS `Cell:1:1` geo extraction, and year mappings for `nama_10r_3gdp.tsv` |
| `eurostat_places_pvmap.csv` | Letter-only NUTS1 geo mappings (`nuts/{CODE}`) and `#ignore` rows for aggregates and extra-regio codes (country codes use `observationAbout:../../../../util/country_alpha2_pvmap.csv`) |
| `eurostat_gdp_statvar_processor_config.csv` | Processor config for live TSV (`header_rows=1`, `mapped_columns=1`, `number_separator=", bpedusrf"`, `output_precision_digits=12`) |
| `eurostat_gdp_historical_pvmap.csv`, `eurostat_gdp_historical_statvar_processor_config.csv` | PV map and config for `historical_deleted.csv` |
| `historical_deleted.csv` | 751 legacy deleted historical rows (`1,505` observations) preserved verbatim for parity |
| `provenance.mcf` | Provenance node `dc/base/EurostatData_GDP` (`processingMethod: dcid:StatVarProcessor`) |
| `validation_config.json` | Import-specific `check_max_date_freshness` rule |
| `statvar_test_config.json`, `test_data/` | Hermetic StatVar Processor regression tests for live TSV and historical CSV |
| `artifacts/EurostatData_GDP/` | Gitignored runtime `input_files/`, `output/`, `counters/`, and validation outputs |

## Testing & Linting

Run from the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/eurostat/regional_statistics_by_nuts/gdp
./run_tests.sh -l
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/eurostat/regional_statistics_by_nuts/gdp
```

## Refresh Procedure

- Scheduled automatically on `cron_schedule: "30 04 * * 2"` (weekly Tuesdays at 04:30 UTC).
- Year mappings in `eurostat_gdp_pvmap.csv` are pre-populated through `2050`, and Eurostat status flags (`b`, `p`, `e`, `d`, `u`, `s`, `r`, `f`) are stripped automatically so annual releases refresh without manual edits.
- Any new unit codes or unmapped geography prefixes will surface in processor counters and validation checks during the run.

## Known Legacy Caveats Preserved for Parity

- `pps_hab_eu27_2020` (Eurostat purchasing power standard per inhabitant index in percentage of the EU27 average) is mapped with `unit: PurchasingPowerStandard` to maintain parity with the pre-migration baseline; correcting the unit requires a separate coordinated schema/data change.
- `output_precision_digits,12` is set to match legacy Python `float * 1_000_000` IEEE-754 representation (`0` observation diffs vs. baseline).
- `historical_deleted.csv` remains checked in alongside the import until migrated separately into versionless historical GCS storage.
