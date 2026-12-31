# ClimateTrace Greenhouse Gas Emissions Data Processor

The ClimateTrace dataset offers comprehensive and up-to-date greenhouse gas emissions data, derived from satellite imagery and various public sources, for countries worldwide.

This project is designed to download, process, and segregate this data. It automates the collection of country-specific and gas-specific emissions data, transforms it into a standardized format, and prepares it for further analysis or ingestion into systems like Data Commons.

## Data Aggregation

The `download_and_segregate_by_gas.py` script aggregates greenhouse gas emissions data for the following types:
- **CO2** (Carbon Dioxide)
- **CH4** (Methane)
- **N2O** (Nitrous Oxide)
- **CO2e_20yr** (CO2 equivalent, 20-year global warming potential)
- **CO2e_100yr** (CO2 equivalent, 100-year global warming potential)

The current data is available at the subsector level. To maintain consistency with previous sector-level records and earlier Climate TRACE country-level and v1 API records, the pipeline performs three aggregations:
- **Sector Aggregation (`climate_pvmap_sectors.csv`)**: Uses `stat_var_processor.py` (`#aggregate,sum`) to aggregate subsector rows into sector-level Statistical Variables (`Annual_Emissions_<Gas>_<Sector>`, `135,000` observations across 45 StatVars for the 9 multi-subsector sectors; `fluorinated-gases` is mapped to `#ignore,True` here since it is its own sole subsector and is emitted once via `climate_pvmap_subsectors.csv` with empty `measurementMethod`, preserving compatibility with live production).
- **Per-Gas Legacy Subsector Rollups (`append_legacy_subsector_rollups` in `download_and_segregate_by_gas.py`)**: Sums split v7 subsectors into legacy composite `shipping` (`MaritimeShipping`) and `wastewater-treatment-and-discharge` (`WastewaterTreatmentAndDischarge`) rows in `input_files/all_countries_*.csv` with `sector=''` (preventing double-counting in sector aggregation), producing `1,050,000` subsector observations across 350 StatVars (`climate_pvmap_subsectors.csv`).
- **Consolidated Greenhouse Gas Rollups (`generate_greenhousegas_input` in `download_and_segregate_by_gas.py`)**: Pre-aggregates `co2e_100yr` country totals (`dcid:Annual_Emissions_GreenhouseGas`), sector totals (`sector_*`), subsector totals (`subsector_*`), and legacy composite subsector rollups (`LEGACY_COMPOSITE_GROUPS`) into `input_files/greenhousegas_co2e_100yr.csv`, producing `150,000` observations across 50 `Annual_Emissions_GreenhouseGas*` StatVars (`climate_pvmap_greenhousegas.csv`).

## Features

*   **Dynamic Data Acquisition**: Fetches a comprehensive list of countries from the ClimateTrace API and merges it with a local file (`check_country.csv`) to ensure all required locations are included.
*   **Parallel Data Download**: Efficiently downloads multiple country-gas data zip files concurrently.
*   **Data Segregation**: Extracts and consolidates emissions data, segregating it by greenhouse gas type (CO2, CH4, N2O, CO2e_20yr, CO2e_100yr).
*   **Data Standardization**: Maps raw statistical variable names to Data Commons identifiers (`dcid`) for consistency and interoperability.
*   **Output Generation**: Produces clean, aggregated CSV files for each gas type, ready for further processing or analysis.

## Data Sources

The primary data source for this project is the [ClimateTrace API](https://www.climatetrace.org/). It also uses a local `check_country.csv` file to augment the list of countries.

## Setup and Usage

To use this project, simply run the main script. It will automatically generate the required download links in memory and proceed with the download and segregation process.

```bash
# Ensure your virtual environment is activated and has pandas installed
/path/to/your/venv/bin/python download_and_segregate_by_gas.py
```

The script will create separate CSV files for each gas type (`all_countries_*.csv`, including legacy composite subsector rollups for `shipping` and `wastewater-treatment-and-discharge`) as well as `greenhousegas_co2e_100yr.csv` (consolidated country, sector, and subsector `co2e_100yr` totals) in the `input_files/` directory.

### Processing Data

After downloading, you can process the generated CSV files using the `stat_var_processor.py` tool.

**For sectors:**

```bash
../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/all*.csv \
  --pv_map=climate_pvmap_sectors.csv \
  --config_file=common_metadata.csv \
  --output_path=output/output_sectors \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_counters=counters/sectors_counters.csv
```

**For subsectors:**

```bash
../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/all*.csv \
  --pv_map=climate_pvmap_subsectors.csv \
  --config_file=common_metadata.csv \
  --output_path=output/output_subsectors \
  --statvar_dcid_remap_csv=statvar_remap.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_counters=counters/subsectors_counters.csv
```

**For greenhouse gas emissions (CO2e 100-year country, sector, and subsector totals):**

```bash
../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/greenhousegas_co2e_100yr.csv \
  --pv_map=climate_pvmap_greenhousegas.csv \
  --config_file=common_metadata.csv \
  --output_path=output/output_greenhousegas \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_counters=counters/greenhousegas_counters.csv
```

## Project Structure

*   `download_and_segregate_by_gas.py`: A single, integrated script that generates a country list, downloads zip files (failing fast on empty ZIPs, excessive 404 skips, or insufficient downloaded country counts), segregates data by gas type, and generates consolidated greenhouse gas and legacy composite subsector rollups.
*   `download_and_segregate_by_gas_test.py`: Unit tests for the download, segregation, and legacy rollup pipeline.
*   `check_country.csv`: A user-maintained list of country ISO codes to ensure they are included in the download, even if not present in the API list.
*   `climate_pvmap_sectors.csv`: Property-value map for aggregating subsector data into sector-level Statistical Variables.
*   `climate_pvmap_subsectors.csv`: Property-value map for subsector-level Statistical Variables across all 5 gas types.
*   `climate_pvmap_greenhousegas.csv`: Property-value map for consolidated `Annual_Emissions_GreenhouseGas*` country, sector, and subsector Statistical Variables.
*   `common_metadata.csv`: Defines common metadata parameters for data processing.
*   `common_output.tmcf`: Shared TMCF template for the generated CSV outputs.
*   `statvar_remap.csv`: Contains the mapping from internal statistical variable names to Data Commons IDs.
*   `manifest.json`: Import automation manifest defining the preprocessing, `stat_var_processor.py`, and validation configuration steps.
*   `validation_config.json`: Import validation rules enforcing uniform `MaxDate` (`MAX_DATE_CONSISTENT`), 1-year lag freshness (`SQL_VALIDATOR`), and minimum country coverage (`NUM_PLACES_COUNT`, minimum 240 places) across all StatVars.
*   `raw_files/`: Directory storing unmodified raw HTTP responses (`admins_level0.json` and per-gas `<iso>.zip` / `<iso>_http_<status>.body` files) uploaded to GCS `source_files/` for debugging and attribution.
*   `input_files/`: Directory containing the segregated CSV files (e.g., `all_countries_co2.csv`, `greenhousegas_co2e_100yr.csv`) after running the main script.
*   `counters/`: Directory containing operational counters generated by `stat_var_processor.py`.
*   `output/`: Directory containing further processed and standardized output files (e.g., CSV, TMCF, MCF files).

## Known Data Notes

*   **Partial-year current-year (YTD) emissions (e.g., 2026 dip across countries including `country/ASM`)**: Climate TRACE publishes cumulative year-to-date (YTD) totals for the current incomplete calendar year in the `annual` rows (e.g., 6 months Jan–Jun 2026 in v5.10.0, causing an expected ~50% dip vs. 2025, such as `53,989.40` tonnes in 2025 vs. `26,648.22` tonnes in 2026 for `country/ASM` road vehicles). Per source reporting, all annual rows including current-year YTD data are imported as-is and noted in `provenance.mcf`. (A smaller ~10% dip in 2020 reflects COVID-19 travel reductions.)
*   **`FluorinatedGases` deduplication**: Because `fluorinated-gases` is its own sole subsector, `climate_pvmap_sectors.csv` ignores `fluorinated-gases` (`#ignore,True`) so `Annual_Emissions_<Gas>_FluorinatedGases` is emitted only once via `climate_pvmap_subsectors.csv` (with empty `measurementMethod`, matching live production `prod_ghg_emissions.mcf` with 0 deletions and eliminating `15,000` duplicate observations across the 5 gases: `1,335,000` total observations across `445` StatVars, `3,000` observations per StatVar).
