# Taiwan GDP (DGBAS)

Taiwan's GDP for `country/TWN`, from the national accounts of the
Directorate-General of Budget, Accounting and Statistics (DGBAS, 行政院主計總處),
published on [data.gov.tw](https://data.gov.tw).

| Series | StatVar | unit | Frequency | From |
| --- | --- | --- | --- | --- |
| GDP | `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `TWD` | annual | 1951 |
| GDP | `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `TWD` | quarterly | 1981 |
| GDP | `Amount_EconomicActivity_GrossDomesticProduction_Nominal` | `USDollar` | annual | 1951 |
| GDP per capita | `Amount_EconomicActivity_GrossDomesticProduction_Nominal_PerCapita` | `TWD`, `USDollar` | annual | 1951 |
| Economic growth rate (real, % over the previous year) | `GrowthRate_Amount_EconomicActivity_GrossDomesticProduction` | none | annual | 1952 |

- **StatVars and units:** all exist in Data Commons; the import defines no new
  nodes.
- **Values:** whole currency units (source millions × 1,000,000).
- **Dates:** annual `YYYY` with `P1Y`; quarterly as the quarter's last month
  (`2026Q2` → `2026-06`) with `P3M`. Quarterly values are not seasonally
  adjusted.
- **Not included:** real (chained-volume) GDP amounts, GNI (Data Commons has no
  nominal or real GNI StatVar), seasonally adjusted GDP, expenditure components,
  deflators and other growth rates.

## Sources

License: [Open Government Data License, version 1.0](https://data.gov.tw/license).

| Dataset | Content | Items kept (`TYPE` = `原始值`) |
| --- | --- | --- |
| [6801](https://data.gov.tw/dataset/6801) `na8102a6q.xml` | National accounts, quarterly | `當期價格(新臺幣百萬元)、8.GDP` |
| [44218](https://data.gov.tw/dataset/44218) `na8101a1a.xml` | Headline indicators, annual | `國內生產毛額GDP` (`百萬元`, `百萬美元`), `平均每人GDP` (`元`, `美元`), `經濟成長率(%)` |

Items are matched by exact label, ignoring spaces and full-width punctuation.

## Run

From the repository root, set up the environment once with
`./run_tests.sh -r && source .env/bin/activate`. Then, from this directory:

```bash
python3 download_gdp.py  # --use_existing_source to reprocess saved files
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/dgbas_gdp_input.csv \
  --pv_map=dgbas_gdp_pvmap.csv \
  --config_file=dgbas_gdp_metadata.csv \
  --output_path=output/dgbas_gdp_output \
  --output_counters=counters/dgbas_gdp_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

- `error-node-merge-conflict=3` is expected: the existing GDP StatVars have
  extra properties. No `output/dgbas_gdp_output_stat_vars.mcf` is written; if
  one appears, a series no longer matches an existing StatVar.
- `manifest.json` runs the import monthly on the 5th and re-pulls the full
  history, so DGBAS revisions replace earlier values.

## Validation

`validation_config.json` adds three rules: the summary must match
`golden_data/golden_summary_report.csv`, quarterly StatVars must have data from
the last 9 months, and annual-only StatVars from the last two years. After an
intended change to the series, regenerate the golden with
`tools/import_validation/validator_goldens.py`.

## Tests

From the repository root: `./run_tests.sh -p statvar_imports/taiwan_dgbas`.

To regenerate the expected files in `test_data/` after an intended change, run
from this directory:

```bash
python3 download_gdp.py --use_existing_source --source_dir=test_data \
  --input_csv=test_data/dgbas_gdp_input.csv
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/dgbas_gdp_input.csv --pv_map=dgbas_gdp_pvmap.csv \
  --config_file=dgbas_gdp_metadata.csv \
  --output_path=test_data/dgbas_gdp_output \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```
