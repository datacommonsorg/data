# Eurostat Regional Fertility Rate and Mother's Age (`EurostatData_Fertility`)

Imports regional fertility rate, mean age of women at childbirth, and median age of women at childbirth for European countries and NUTS1/NUTS2/NUTS3 regions from Eurostat (`demo_r_find3`) into Data Commons using `stat_var_processor.py`.

## About the Dataset

- **Source:** Eurostat — Regional Statistics by NUTS Classification ([table `demo_r_find3`](https://ec.europa.eu/eurostat/databrowser/view/demo_r_find3/default/table?lang=en))
- **Download URL:** `https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/demo_r_find3/?format=TSV&compressed=true`
- **Documentation:** [Eurostat regional demographic statistics metadata](https://ec.europa.eu/eurostat/cache/metadata/en/demo_r_gind3_esms.htm)
- **License:** [European Commission legal notice](https://commission.europa.eu/legal-notice_en) (public reuse)
- **Release frequency:** Annual (`P1Y`), scheduled weekly auto-refresh (`00 04 * * 2`).
- **Temporal coverage:** `2013`–`2024` (annual `YYYY`, automatically expands as Eurostat publishes new years through `2050`).
- **Geographic coverage:** `2,122` European places (`37` countries and `2,085` NUTS1/NUTS2/NUTS3 regions).

### Indicators and StatVars

| Eurostat `indic_de` | Eurostat `unit` | Data Commons `StatisticalVariable` | Observation `unit` | `measurementMethod` |
| --- | --- | --- | --- | --- |
| `AGEMOTH` | `YR` | `MeanMothersAge_BirthEvent` | `Year` | `EurostatRegionalStatistics` |
| `MEDAGEMOTH` | `YR` | `MedianMothersAge_BirthEvent` | `Year` | `EurostatRegionalStatistics` |
| `TOTFERRT` | `NR` | `FertilityRate_Person_Female` | *(unset)* | `EurostatRegionalStatistics` |

## Prerequisites

- Python environment initialized from the repository root (`./run_tests.sh -r`, activating `.env`).
- `DC_API_KEY` set in the environment when running `stat_var_processor.py` or `dc-import` locally against the Data Commons API.
- Read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when passing `--existing_statvar_mcf`.

## Working Directory

Run all import commands from this directory:

```bash
cd statvar_imports/eurostat/regional_statistics_by_nuts/fertility_rate_mother_age
```

Runtime outputs (`input_files/`, `output/`, `counters/`) are written under `artifacts/EurostatData_Fertility/` (gitignored).

## Pipeline Steps

No custom pre-processing script is used; `stat_var_processor.py` reads the extracted Eurostat TSV directly.

1. **Download (`download.py`):**
   Fetches the compressed Eurostat SDMX 2.1 TSV (`?format=TSV&compressed=true`) using `util/download_util.py` (`download_file_from_url()`), saves `demo_r_find3.tsv.gz` verbatim, extracts `demo_r_find3.tsv` verbatim via gzip decompression, verifies the TSV header to catch soft-404 pages, and publishes both files atomically to `artifacts/EurostatData_Fertility/input_files/`.

   ```bash
   python3 download.py --output_folder=artifacts/EurostatData_Fertility/input_files
   ```

2. **Transform (`stat_var_processor.py`):**
   Converts `artifacts/EurostatData_Fertility/input_files/demo_r_find3.tsv` directly into long-format SVObs CSV and TMCF using `eurostat_fertility_pvmap.csv`, `observationAbout:../../../../util/country_alpha2_pvmap.csv`, and `eurostat_fertility_statvar_processor_config.csv`:
   - `input_delimiter,tab` and `word_delimiter,","` split the composite first column (`A,AGEMOTH,YR,<geo>`) into indicator tokens while keeping `header_rows,1` and `mapped_columns,1`.
   - `Cell:1:1` applies `#Regex` (`^[^,]+,[^,]+,[^,]+,(?P<GeoCode>[A-Z]{2}|[A-Z0-9]{3,5})$`) and `#Eval` to map 3–5 character NUTS1/NUTS2/NUTS3 codes to `nuts/{GeoCode}` and set `observationAbout` to the 2-letter code for countries.
   - `observationAbout:../../../../util/country_alpha2_pvmap.csv` resolves 2-letter Eurostat country codes (including Eurostat's `EL` -> `country/GRC`, `UK` -> `country/GBR`, and `XK` -> `country/XKS`) in the `observationAbout` namespace so unit token `NR` does not collide with Nauru (`country/NRU`).
   - `number_separator,", bpedusrf"` strips Eurostat observation footnote flags (`b` break in time series, `p` provisional, `e` estimated, `ep` estimated & provisional, plus standard numeric flags `d`, `u`, `s`, `r`, `f`) while leaving `:` and `: @N` non-numeric so missing cells are skipped cleanly.
   - `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` reuses all three existing Data Commons StatVars (`MeanMothersAge_BirthEvent`, `MedianMothersAge_BirthEvent`, `FertilityRate_Person_Female`).
   - Because `unit: Year` is set for the two mother's-age StatVars and unset for `FertilityRate_Person_Female`, `genmcf` emits expected `StrSplit_EmptyToken_unit` warnings on fertility-rate rows in the unified CSV.

   ```bash
   python3 ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/EurostatData_Fertility/input_files/demo_r_find3.tsv \
     --pv_map=eurostat_fertility_pvmap.csv,observationAbout:../../../../util/country_alpha2_pvmap.csv \
     --config_file=eurostat_fertility_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/EurostatData_Fertility/output/Eurostats_NUTS3_FRate_Age \
     --output_counters=artifacts/EurostatData_Fertility/counters/Eurostats_NUTS3_FRate_Age_counters.csv
   ```

## Important Files

- `manifest.json`: Auto-refresh manifest (`EurostatData_Fertility`, weekly Tuesday 04:00 UTC).
- `download.py` / `download_test.py`: Downloader script and unit tests.
- `eurostat_fertility_pvmap.csv`: PV map for indicators, NUTS/country geo extraction (`Cell:1:1`), measurement method default, and year column headers (`2000`–`2050`).
- `eurostat_fertility_statvar_processor_config.csv`: StatVar Processor configuration.
- `provenance.mcf`: Provenance metadata node (`dc/base/EurostatData_Fertility`).
- `validation_config.json` & `golden_data/golden_summary_report.csv`: Validation rules (golden summary check and annual `MaxDate` freshness check within 3 years).
- `statvar_test_config.json` & `test_data/`: Hermetic StatVar Processor regression test config and fixtures (`eurostat_fertility_input.tsv`, `existing_stat_vars.mcf`, and expected CSV/TMCF/MCF outputs).

## Testing

From the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/eurostat/regional_statistics_by_nuts/fertility_rate_mother_age
./run_tests.sh -l
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/eurostat/regional_statistics_by_nuts/fertility_rate_mother_age
```

## Refresh Procedure

This import runs automatically via Cloud Composer / Cloud Batch on `00 04 * * 2`. To run a manual local refresh from this directory, execute the Download and Transform commands above, then validate outputs with `import-automation/executor/scripts/gen_mcf_for_import.py` and `tools/import_validation/runner.py`.
