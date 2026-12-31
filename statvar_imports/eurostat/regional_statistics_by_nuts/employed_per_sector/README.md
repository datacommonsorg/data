# Eurostat Regional Employment per Sector (`nama_10r_3empers`)

This import ingests Eurostat regional employment counts by NACE Rev. 2 economic sector (`nama_10r_3empers`) for European countries and NUTS 1/2/3 regions into Data Commons using `stat_var_processor`.

## Source and Dataset Coverage

- **Source:** Eurostat Regional National Accounts — Employment (thousand persons) by NUTS 3 region and NACE Rev. 2 branch (`nama_10r_3empers`)
- **Download URL:** `https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/nama_10r_3empers/?format=TSV&compressed=true`
- **Data browser:** https://ec.europa.eu/eurostat/databrowser/view/nama_10r_3empers/default/table?lang=en
- **Metadata:** https://ec.europa.eu/eurostat/cache/metadata/en/reg_eco10_esms.htm
- **License:** European Commission reuse notice (https://commission.europa.eu/legal-notice_en)
- **Geographic coverage:** European countries (`country/*`), Eurostat NUTS 1/2/3 regions (`nuts/*`), `nuts/EU27_2020`, and Extra-Regio regions.
- **Temporal coverage:** Annual observations (`YYYY`), full upstream history published in `nama_10r_3empers` (currently 2000–2024; Eurostat regional accounts carry a ~2-year publication lag). Earlier 1995–1999 records dropped upstream are retained separately in historical data.
- **Employment status & unit:** `wstatus=EMP` (employed persons) in `unit=THS` (thousands of persons), scaled by `1000` (`#Multiply,1000`) to person counts. Non-EMP rows (`SAL` and `SELF`) are explicitly skipped via `#IgnoreRow,True`.
- **StatVars (15 total):** `Count_Person_Employed_NACE/A`, `B-E`, `C`, `F`, `G-I`, `G-J`, `J`, `K`, `K-N`, `L`, `M-N` (from `M_N`), `O-Q`, `O-U`, `R-U`, and `dc/nm9hcklgg5zb3` (`TOTAL`), all reused via `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.

## Prerequisites and Working Directory

- Repository Python virtual environment initialized from the repository root (`./run_tests.sh -r`).
- Run all import commands below from this import directory:
  `statvar_imports/eurostat/regional_statistics_by_nuts/employed_per_sector`

## Important Files

- `manifest.json` — Automation manifest (`EurostatData_Employment_Per_Sector`, weekly schedule `30 03 * * 2`).
- `download.py` & `download_test.py` — Downloads raw `nama_10r_3empers.tsv.gz` and extracts `nama_10r_3empers.tsv` verbatim into `artifacts/EurostatData_Employment_Per_Sector/input_files/` using `util/download_util.py`. Keeps the direct Eurostat SDMX TSV URL so the TSV format stays unchanged for `stat_var_processor`.
- `../../../../util/country_alpha2_pvmap.csv` — Repo-wide shared alpha-2 country PV map (251 codes, including `EL`, `UK`, and `XK`), loaded under the `observationAbout:` namespace.
- `../eurostat_nuts1_places_pvmap.csv` — Shared Eurostat non-digit NUTS 1 PV map (70 codes), loaded under the `observationAbout:` namespace.
- `employed_per_sector_places_pvmap.csv` — Import-specific place PV map for 28 Extra-Regio `ProvisionalNode` DCIDs (`dcid:ATZZ`–`dcid:SEZZZ`) preserved for baseline parity (follow-up: canonicalize to `nuts/*` DCIDs), loaded under the `observationAbout:` namespace.
- `employed_per_sector_pvmap.csv` — Main PV map (NACE StatVars, `#Multiply,1000`, explicit `#IgnoreRow` for `SAL`/`SELF`, `Cell:1:1` `#Regex` + `#Eval` mapping digit-bearing NUTS codes to `nuts/<Geo>` and routing non-digit geo codes to the `observationAbout:` place maps, and annual year column headers).
- `employed_per_sector_statvar_processor_config.csv` — StatVar Processor config (`input_delimiter,tab`, `header_rows,1`, `mapped_columns,1`, `word_delimiter,"[,]"`, `number_separator,", bdeup:"`, `output_precision_digits,15`, and `output_columns`).
- `provenance.mcf` — Provenance metadata node (`dc/base/EurostatData_Employment_Per_Sector`).
- `validation_config.json` — Date freshness `SQL_VALIDATOR` rule verifying all 15 StatVars have `MaxDate` within 3 years of the current year.
- `statvar_test_config.json` & `test_data/` — Hermetic StatVar Processor regression fixtures covering all 15 StatVars, all place tiers, ignored rows, and observed Eurostat flags (`:`, `: @C`, `b`, `d`, `e`, `p`).

## Download and Processing Steps

All data transformation is performed directly by `stat_var_processor` with no custom pre-processing script or custom validation script outside `validation_config.json`.

1. **Download raw TSV:**

   ```bash
   ../../../../.env/bin/python download.py \
     --output_dir=artifacts/EurostatData_Employment_Per_Sector/input_files
   ```

   This writes both `nama_10r_3empers.tsv.gz` and the verbatim decompressed `nama_10r_3empers.tsv` into `artifacts/EurostatData_Employment_Per_Sector/input_files/`.

2. **Run StatVar Processor:**

   ```bash
   ../../../../.env/bin/python ../../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=artifacts/EurostatData_Employment_Per_Sector/input_files/nama_10r_3empers.tsv \
     --pv_map=observationAbout:../../../../util/country_alpha2_pvmap.csv,observationAbout:../eurostat_nuts1_places_pvmap.csv,observationAbout:employed_per_sector_places_pvmap.csv,employed_per_sector_pvmap.csv \
     --config_file=employed_per_sector_statvar_processor_config.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=artifacts/EurostatData_Employment_Per_Sector/output/Eurostats_NUTS3_Empers \
     --output_counters=artifacts/EurostatData_Employment_Per_Sector/counters/Eurostats_NUTS3_Empers_counters.csv
   ```

   Outputs (`Eurostats_NUTS3_Empers.csv`, `Eurostats_NUTS3_Empers.tmcf`, and any newly generated `*.mcf`) are written to `artifacts/EurostatData_Employment_Per_Sector/output/`.

## Notes on Processing and Validation

- **Eurostat observation flags:** Non-numeric markers (`:`, `: @C`) are ignored; inline numeric flags (`b`, `d`, `e`, `p`, plus `u` retained defensively to match the prior pipeline) are stripped via `number_separator,", bdeup:"` and values are imported directly.
- **Precision:** `output_precision_digits,15` preserves exact IEEE-754 float64 parity against the pre-migration baseline on observations with floating-point multiplication tails.
- **Validation:** In addition to the repository's global default validation rules, `validation_config.json` enforces that all 15 StatVars are present with valid non-null `MaxDate` values within 3 years of the current calendar year.
- **Historical Data (`historic/` prefix cutover):** Earlier 1995–1999 records dropped upstream live in GCS under `gs://<bucket>/statvar_imports/eurostat/regional_statistics_by_nuts/employed_per_sector/EurostatData_Employment_Per_Sector/historic/` and are copied into each new version folder by the executor. Before the first dev or prod run under `statvar_imports/`, copy the legacy `scripts/eurostat/regional_statistics_by_nuts/employed_per_sector/EurostatData_Employment_Per_Sector/historic/` folder (and latest version) to the `statvar_imports/` prefix and verify `import_stats.historic_data_size > 0` in `import_summary.json`.

## Testing

From the repository root:

```bash
export PYTHON_REQUIREMENTS_INSTALLED=true
./run_tests.sh -p statvar_imports/eurostat/regional_statistics_by_nuts/employed_per_sector
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/eurostat/regional_statistics_by_nuts/employed_per_sector
./run_tests.sh -l
```

## Refresh Procedure

This import refreshes automatically every Tuesday at 03:30 UTC (`30 03 * * 2`) via the import automation pipeline defined in `manifest.json`. For manual verification against the latest upstream data, run the download and processor commands above, then validate outputs with `tools/import_differ` and `tools/import_validation/runner.py`.
