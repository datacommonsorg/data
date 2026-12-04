# SouthAfrica_Budget

Automated StatVar Processor import for South African metropolitan municipal revenue and expenditure budgets compiled by DSFSI (Data Science for Social Impact, University of Pretoria) from South African National Treasury MTREF Schedule A1 (Table A3) documents.

- **Source**: [dsfsi/data-commons-data](https://github.com/dsfsi/data-commons-data/tree/master/data/budget%20data/csv) (upstream: [National Treasury Vulekamali / Municipal Money](https://vulekamali.gov.za/))
- **Archive Endpoint**: `https://github.com/dsfsi/data-commons-data/archive/refs/heads/master.zip`
- **Place Type**: 8 South African Metropolitan Municipalities (`Buffalo City`, `Cape Town`, `Ekurhuleni`, `eThekwini`, `Johannesburg`, `Mangaung`, `Nelson Mandela Bay`, `Tshwane`), mapped to Wikidata IDs in `southafrica_budget_pvmap.csv`
- **Time Coverage**: 2018–2023 (automatically discovers future `<Year>.csv` files added to `dsfsi/data-commons-data`)
- **Units & Facets**: South African Rand (`ZAR`, raw values in `r'000` multiplied by `1000`), `observationPeriod: P1Y`
- **Import Type**: Automated StatVar Processor import (`cron_schedule: "0 5 * * 0"`, Sundays 05:00 UTC)

## Prerequisites

- Repository virtual environment (`.env/`, created from the repository root via `./run_tests.sh -r`).
- Outbound HTTPS access to `https://github.com/dsfsi/data-commons-data/archive/refs/heads/master.zip`.
- GCS read access to `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` when reconciling against existing Data Commons StatVars.

## Important Files

- `manifest.json`: Import automation specification (`SouthAfrica_Budget`), script execution order, `import_inputs` (`cleaned_csv`, `template_mcf`, `node_mcf: "output/*_stat_vars.mcf"` — wildcard skips cleanly when 0 new StatVars are emitted while excluding `*_stat_vars_schema.mcf`), `source_files` retention globs (`raw_files/*/*.csv`, `input_files/*/*.csv`, `counters/*`, PVMap, metadata), `validation_config_file`, and weekly `cron_schedule`.
- `download.py`: Downloads the `dsfsi/data-commons-data` repository archive in a single HTTP GET request via `util/download_util.py` (logging redacted URLs and the archive SHA-256 digest), preserves verbatim source CSVs under `raw_files/<City>/<Year>.csv`, and writes structurally normalized CSVs under `input_files/<City>/<Year>.csv`.
- `download_test.py`: Hermetic unit tests for archive download error handling, URL redaction, ZIP path safety, `.xlsx` skipping, structural layout detection, banner/scale validation, row disambiguation, per-file atomic writes, stale-file cleanup, and fixture parity.
- `southafrica_budget_pvmap.csv`: Property-value mappings for all 8 metros, classic and 2023+ exchange/non-exchange revenue rows, expenditure rows, capital transfer rows, 94 municipal economic sector columns, and `Total`.
- `southafrica_budget_metadata.csv`: Non-default `stat_var_processor.py` configuration (`header_rows`, `output_columns`, `generate_statvar_name`, `spell_allow_words`) plus descriptive dataset metadata (`url`, `description`, `release_frequency`).
- `validation_config.json`: Single-row aggregate `SQL_VALIDATOR` rule verifying total StatVar count (`>= 4711`), 2023+ StatVar count (`>= 3051`), retained legacy `Count_EconomicActivity*` StatVars (`>= 59`), retained Buffalo City 2018 singular `_LicenceAndPermit` StatVars (`>= 11`), zero null/pre-2018 dates, 4 core 8-metro anchor StatVars (`2018–2023+`), and 4 exchange/non-exchange 5-metro anchor StatVars (`2023+`) (merged in auto-refresh with global defaults from `tools/import_validation/validation_config.json`).
- `test_data/`: Compact raw CSV samples (`raw_buffalo_2018.csv`, `raw_capetown_2023.csv`, `raw_tshwane_2023.csv`), corresponding preprocessed inputs (`*_input.csv`), and expected `stat_var_processor.py` outputs (`*_output.csv`, `*_output.tmcf`).

## Pipeline Steps

### 1. Run Unit Tests and Lint

From the repository root:

```bash
./run_tests.sh -p statvar_imports/southafrica_budget
./run_tests.sh -l
```

### 2. Download and Preprocess (`download.py`)

From `statvar_imports/southafrica_budget/`:

```bash
../../.env/bin/python download.py
```

Outputs produced:
- `raw_files/<City>/<Year>.csv`: Verbatim source CSVs extracted from the repository archive.
- `input_files/<City>/<Year>.csv`: Preprocessed CSVs with `Year` appended and unambiguous row keys.

### 3. StatVar Processing

From `statvar_imports/southafrica_budget/`:

```bash
../../.env/bin/python ../../tools/statvar_importer/stat_var_processor.py \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --input_data="input_files/*/*.csv" \
  --pv_map=southafrica_budget_pvmap.csv \
  --config_file=southafrica_budget_metadata.csv \
  --output_path=output/southafrica_budget \
  --output_counters=counters/southafrica_budget_counters.csv
```

Outputs produced:
- `output/southafrica_budget.csv`: Cleaned observations CSV.
- `output/southafrica_budget.tmcf`: Template MCF with `unit: ZAR` and `observationPeriod: P1Y`.
- `output/southafrica_budget_stat_vars.mcf`: Node MCF for any newly created `StatisticalVariable` nodes not already in `stat_vars.mcf` (picked up by `node_mcf: "output/*_stat_vars.mcf"`).
- `output/southafrica_budget_stat_vars_schema.mcf`: Auto-generated schema inference MCF (intentionally excluded by `node_mcf: "output/*_stat_vars.mcf"` to avoid emitting unintended `rangeIncludes` edges on global properties).
- `counters/southafrica_budget_counters.csv`: Processing counters for operational diagnostics.

### 4. Validation & Refresh Procedure

After generating `summary_report.csv`, `report.json`, and differ outputs via `dc-import genmcf` (or from a Cloud Batch staging run), run the import-specific validation rule locally from the repository root (note: passing only `statvar_imports/southafrica_budget/validation_config.json` executes this rule alone; auto-refresh automatically merges it with the global default rules in `tools/import_validation/validation_config.json`):

```bash
.env/bin/python -m tools.import_validation.runner \
  --validation_config=statvar_imports/southafrica_budget/validation_config.json \
  --stats_summary=<path/to/summary_report.csv> \
  --lint_report=<path/to/report.json> \
  --differ_output=<path/to/differ_dir> \
  --validation_output=<path/to/validation_output.csv>
```

On the initial cutover from the legacy manual CNS artifact (`2024-08-29`), expect a one-time diff approval due to `observationPeriod: P1Y`, Cape Town 2023 unified to `wikidataId/Q5465`, and `+189` recovered observations (all `4,688` legacy StatVar DCIDs and `23,881` baseline observations are retained with zero dropped DCIDs). Subsequent unchanged runs should have 0% deletions.

## Data Preprocessing & Schema Notes

Beyond PVMap schema mapping, `download.py` performs the following deterministic preprocessing:

1. **Single-Request Archive Download, Path Safety & Non-CSV Filtering**: Downloads `master.zip` via `util/download_util.py` (avoiding unauthenticated GitHub REST API rate limits), anchors extraction to `<archive_root>/data/budget data/csv/<City>/<Year>.csv`, rejects backslash/hidden/traversing paths and duplicate `(city, year)` entries, skips non-CSV files (e.g., stray `Buffalo City/2019.xlsx`), validates ASCII 4-digit year filenames, parses all CSVs in memory before writing, and writes each individual output file atomically via `tempfile.mkstemp` + `os.replace`.
2. **Structural Exchange/Non-Exchange Layout Detection**: Five metros switched to the mSCOA exchange/non-exchange revenue layout in 2023 while Johannesburg 2023 retained the classic layout. `download.py` detects the layout structurally (via `expenditure` header, exchange/non-exchange row markers, or `PropertyRates` appearing mid-table—never by `year >= 2023`) and prefixes revenue keys before `PropertyRates` with `exchangerevenue_` and from `PropertyRates` onward with `nonexchangerevenue_`. Raises `ValueError` if an exchange-layout revenue section omits `PropertyRates` or places a non-exchange-only row before `PropertyRates`.
3. **Operating `TransfersAndSubsidies` Disambiguation**: Classic-layout files contain `TransfersAndSubsidies` in both revenue and expenditure sections; `download.py` prefixes them as `revenuebysource_TransfersAndSubsidies` and `expenditurebytype_TransfersAndSubsidies`.
4. **Section Banner Removal & Scale Validation**: Drops non-data banner rows (`rthousand`, `revenuebysource`, `expenditurebytype`, `expenditure`), verifying that `rthousand` carries `r'000` scale markers and raising `ValueError` on unexpected column-1 labels, non-empty column-2 keys on banners, or non-zero values on section banners. Four upstream CSVs (`Cape Town/2021`, `Ekhurhuleni/2020`, `Ekhurhuleni/2021`, and `Ethekwini/2019` — note `Ekhurhuleni` is the literal directory spelling in `dsfsi/data-commons-data`) contain stray `0` values on the `expenditurebytype` banner row; dropping banner rows prevents spurious zeros from colliding with `TotalExpenditureTest` and recovers 58 previously dropped observations.
5. **Tshwane 2023 `totalexpenditure` & Department Recovery**: Moves Tshwane 2023's misplaced column-0 `totalexpenditure` data row into column 1 as `totalexpenditure` (mapped with `measuredProperty: count` to preserve all 16 live production `Count_EconomicActivity*` StatVars for backward compatibility). Mapping `CommunityAndSocialDevelopmentServicesDepartment` to `CommunityOrSocialDevelopmentDepartment` recovers 131 Tshwane 2019–2022 observations previously dropped due to a singular typo (emitting 23 new `StatisticalVariable` definitions via `node_mcf` until added to `SouthAfrica_Budget_StatVars.mcf`).
6. **Backward-Compatible Legacy DCID Retention & Schema Alignment**: Preserves all 70 legacy production StatVar DCIDs (`43` `Count_EconomicActivity_*_ZAExchangeRevenueOtherServiceCharge` via `measuredProperty: count`, `16` Tshwane 2023 `Count_EconomicActivity*` via `totalexpenditure`, and `11` Buffalo City 2018 singular `Revenue_EconomicActivity_*_LicenceAndPermit` via `legacy_buffalo2018_LicenceAndPermit`; note that `dcid:LicenceAndPermit` and the 34 newly emitted StatVars should also be declared in `datacommonsorg/schema` so `genmcf` reports 0 missing references on `revenueSource`). Unifies Cape Town across all years to `wikidataId/Q5465`, enables `generate_statvar_name,True` so newly emitted StatVars include `name` properties, and preserves non-numeric source placeholders (`""`, `"#value!"`) untouched for `stat_var_processor.py` to drop.
7. **Intentional Legacy KG Compatibility Mappings**: To preserve exact continuity with existing production StatVars already defined in `datacommonsorg/schema` (`stat_vars/SouthAfrica_Budget_StatVars.mcf`) and avoid dropping live StatVars, `southafrica_budget_pvmap.csv` intentionally retains the legacy property tuples on:
   - `exchangerevenue_ServiceChargesOther` (`measuredProperty: count`, `revenueSource: ZA_ExchangeRevenue_OtherServiceCharge` → 43 existing `Count_EconomicActivity_*_ZAExchangeRevenueOtherServiceCharge` StatVars)
   - `totalexpenditure` (`measuredProperty: count` → 16 existing Tshwane 2023 `Count_EconomicActivity*` StatVars)
   - `legacy_buffalo2018_LicenceAndPermit` (`revenueSource: LicenceAndPermit`, `measuredProperty: revenue` → 11 legacy Buffalo City 2018 singular `Revenue_EconomicActivity_*_LicenceAndPermit` StatVars; all other years/metros use plural `LicencesAndPermit`)
   - `exchangerevenue_ExchangeInterest` (`revenueSource: ExchangeRevenue_ExchangeInterest`, `expenditureType: ExchangeInterest` → `Revenue_EconomicActivity_*_ExchangeInterest_ExchangeRevenueExchangeInterest`)
   - `nonexchangerevenue_TransfersAndSubsidies` (`revenueSource: NonExchangeRevenue_TransferAndSubsidy`, `expenditureType: TransferAndSubsidy` → `Revenue_EconomicActivity_*_TransferAndSubsidy_NonExchangeRevenueTransferAndSubsidy`)
   - `nonexchangerevenue_NonExchangeInterest` and `nonexchangerevenue_ExchangeInterest` (`revenueSource: NonExchangeRevenue_ExchangeInterest`, `expenditureType: ExchangeInterest` → `Revenue_EconomicActivity_*_ExchangeInterest_NonExchangeRevenueExchangeInterest`; `Mangaung/2023.csv` labels this row `ExchangeInterest` inside the non-exchange block, and no upstream CSV contains both rows in the non-exchange block)
   - `nonexchangerevenue_OtherGains` (`revenueSource: OtherGain__ZA_NonExchangeRevenue` → `Revenue_EconomicActivity_*_ZANonExchangeRevenueOrOtherGain`)
   - `SurplusOrDeficitAfterCapitalTransfersAndContributions` (`measuredProperty: amount`, `activitySource: TransfersAndSubsidyCapital` → `Amount_EconomicActivity_TransfersAndSubsidyCapital*`).
