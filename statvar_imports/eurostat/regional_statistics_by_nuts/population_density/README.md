# Eurostat Regional Population Density (`EurostatData_PopulationDensity`)

Imports annual population density (inhabitants per square kilometer) across European countries, EFTA, and Eurostat NUTS 1/2/3 regions into Data Commons using the StatVar Processor.

## Source and Dataset Coverage

- **Dataset:** Eurostat `demo_r_d3dens` (*Population density by NUTS 3 region*)
- **Data Browser:** https://ec.europa.eu/eurostat/databrowser/view/demo_r_d3dens/default/table?lang=en
- **Metadata / ESMS Documentation:** https://ec.europa.eu/eurostat/cache/metadata/en/demo_r_gind3_esms.htm
- **Download Endpoint (SDMX 2.1 compressed TSV):** https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/demo_r_d3dens/?format=TSV&compressed=true
- **License:** European Commission reuse notice (Public Domain): https://commission.europa.eu/legal-notice_en
- **Coverage:**
  - **StatisticalVariable:** `Count_Person_PerArea` (`populationType: Person`, `measuredProperty: count`, `statType: measuredValue`, `measurementDenominator: dcs:area`)
  - **Unit:** `PersonPerSquareKilometer`
  - **Measurement Method:** `EurostatRegionalStatistics`
  - **Geographic Coverage:** ~2,086 places — European countries (`country/*`), `EFTA` (`dcid:EFTA`), EU aggregates (`nuts/EU27_2007`, `nuts/EU27_2020`, `nuts/EU28`), and NUTS 1/2/3 subregions (`nuts/*`)
  - **Temporal Coverage:** Annual (`P1Y`), `1990` to latest Eurostat release (currently `2024`; PV map covers `1990`–`2050` for auto-refresh resilience)

## Prerequisites

From the repository root (`<data_repo>`):

1. Create and populate the Python virtual environment:
   ```bash
   ./run_tests.sh -r
   ```
2. Export a Data Commons API key for StatVar Processor schema/existence checks:
   ```bash
   export DC_API_KEY=<your-api-key>
   ```
3. Ensure `gcloud` credentials have read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` for production-parity runs.

## Important Files

| File | Purpose |
| --- | --- |
| `manifest.json` | Import automation manifest (`scripts`, `import_inputs`, `source_files`, `validation_config_file`, `cron_schedule`). |
| `download.py` | Downloads compressed Eurostat TSV via `util/download_util.py`, validates gzip and TSV headers in memory (rejecting soft-404 pages), and atomically writes unchanged `demo_r_d3dens.tsv.gz` and extracted `demo_r_d3dens.tsv`. |
| `download_test.py` | Unit tests for `download.py` (atomic writes, idempotency, failure propagation, raw and gzipped HTML soft-404 rejection, corrupt/empty payloads). |
| `eurostat_population_density_pvmap.csv` | Main PV map: column 1 `#Regex` + `#Eval` for annual NUTS 1/2/3 codes and legacy baseline parity (`dcid:EFTA`, `nuts/EU27_2007`, `nuts/EU27_2020`, `nuts/EU28`), `per_km2` StatVar/unit/method mapping, and wide annual column keys (`1990`–`2050`). |
| `eurostat_places_pvmap.csv` | Reusable Eurostat places PV map (loaded in the `observationAbout:` namespace) mapping ISO2 country codes plus Eurostat `el` -> `country/GRC` and `uk` -> `country/GBR`. |
| `eurostat_population_density_statvar_processor_config.csv` | StatVar Processor config (`header_rows=1`, `mapped_columns=1`, `input_delimiter=tab`, `word_delimiter=","`, `number_separator=", bep"`, `place_resolver_local_only=True`, `output_columns`). |
| `validation_config.json` | Import validation config enforcing a fail-closed rolling 3-year `MaxDate` freshness check via `SQL_VALIDATOR`. |
| `provenance.mcf` | Provenance metadata node (`dc/base/EurostatData_PopulationDensity`) linked via `import_inputs.node_mcf`. |
| `statvar_test_config.json` | Hermetic StatVar Processor regression test configuration. |
| `test_data/` | Curated 11-place x 5-year sample input (`population_density_input.tsv`), local existing StatVars (`existing_stat_vars.mcf`), and expected `.csv`/`.tmcf` outputs. |

## Download and Processing Steps

All manual import commands run with `statvar_imports/eurostat/regional_statistics_by_nuts/population_density` as the working directory:

1. **Download (Stage 1):**
   ```bash
   ../../../../.env/bin/python download.py \
     --output_dir=artifacts/EurostatData_PopulationDensity/input_files
   ```
   - Uses `util/download_util.py:request_url(..., output='bytes', use_cache=False)` against the Eurostat SDMX 2.1 bulk TSV endpoint (kept as bulk TSV rather than `sdmx_cli.py`/`sdmx1` because Eurostat serves a directly consumable TSV table matching the existing baseline).
   - Validates gzip magic bytes and the decompressed `freq,unit,geo` TSV header before atomically publishing both unchanged `demo_r_d3dens.tsv.gz` and extracted `demo_r_d3dens.tsv`.

2. **StatVar Processor (Stage 3 — no pre-processing script):**
   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/EurostatData_PopulationDensity/input_files/demo_r_d3dens.tsv \
     --pv_map=eurostat_population_density_pvmap.csv,observationAbout:eurostat_places_pvmap.csv \
     --config_file=eurostat_population_density_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/EurostatData_PopulationDensity/output/PopulationDensity_Eurostat_NUTS3 \
     --output_counters=artifacts/EurostatData_PopulationDensity/counters/PopulationDensity_Eurostat_NUTS3_counters.csv
   ```
   - **No custom pre-processing or custom validation scripts** are used beyond `stat_var_processor.py` and `validation_config.json`.
   - **Footnotes & missing values:** `number_separator,", bep"` strips Eurostat footnote flags (`b`, `e`, `p`, and combinations `be`, `bp`, `ep`, `bep`) so estimated/provisional/break-in-series values are imported consistently with the historical baseline, while missing markers (`:`, `: b`) are dropped cleanly. Any unseen/confidential flags (such as `c` or `u`) are intentionally not stripped.
   - **Place resolution:** Column 1 `#Regex` + `#Eval` constrains annual (`A`) rows, prefixes valid digit-bearing NUTS 1/2/3 codes (excluding `EA`, `EU`, `EF`, and `EEA` prefixes), all-alpha NUTS 1 codes, and Extra-Regio `*Z` codes with `nuts/`, retains legacy baseline parity for `dcid:EFTA`, `nuts/EU27_2007`, `nuts/EU27_2020`, and `nuts/EU28`, and leaves 2-letter country codes and unmapped aggregates/sentinels unprefixed so `stat_var_processor.py` resolves valid countries via `observationAbout:eurostat_places_pvmap.csv` (keeping 2-letter country codes out of the `GLOBAL` namespace so input paths and multi-dimension tables cannot collide). Because `place_resolver_local_only=True` is set in `eurostat_population_density_statvar_processor_config.csv`, external place-resolution API calls are disabled; any unmapped future code or sentinel drops the affected observations and increments `error-unresolved-place` in the output counters CSV (which fails hermetic runs in `stat_var_test_runner.py`).

## Validation

In addition to the global default rules in `tools/import_validation/validation_config.json`, `validation_config.json` enforces `check_max_date_freshness`:
- Uses an aggregate `SQL_VALIDATOR` query verifying `Count_Person_PerArea` is present (`sv_count = 1`) and `COALESCE(max_year >= year(current_date) - 3, FALSE)`.
- Accommodates Eurostat's ~18–24 month regional publication lag across calendar year boundaries and fails closed on empty stats, missing `Count_Person_PerArea`, or `NULL`/malformed `MaxDate` values.

## Testing and Lint

Run from the repository root (`<data_repo>`):

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true

# Download script unit tests
./run_tests.sh -p statvar_imports/eurostat/regional_statistics_by_nuts/population_density

# Hermetic StatVar Processor regression test
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/eurostat/regional_statistics_by_nuts/population_density

# Repository lint and formatting checks
./run_tests.sh -l
```

## Refresh Procedure

- **Automated schedule:** Runs weekly on Tuesdays at 05:30 UTC (`cron_schedule: "30 05 * * 2"` in `manifest.json`) on default Cloud Batch resources (`n2-standard-8`, no `resource_limits` override needed).
- **Dev Cloud Batch run** (from `<data_repo>`):
  ```bash
  import-automation/executor/run_import.sh \
    -p datcom-infosys-dev \
    -d executor-$USER \
    -i EurostatData_PopulationDensity \
    statvar_imports/eurostat/regional_statistics_by_nuts/population_density/manifest.json \
    -batch
  ```
- **Updating test fixtures:** If Eurostat changes column layout or PV mappings are updated, regenerate expected fixtures under `test_data/` following `tools/statvar_importer/docs/import_tests.md` and re-run `statvar_imports/statvar_imports_test.py`.
