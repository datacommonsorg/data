# NCSES_DoctorateDegreeEmployment

Science, engineering, and health doctorate holders employed in universities and
4-year colleges by broad occupation, sex, race, ethnicity, and tenure status.

## Source

This import ingests the two historical editions of the NCSES *Women,
Minorities, and Persons with Disabilities in Science and Engineering* (WMPD)
report containing this 4-way cross-tabulation (the WMPD series was discontinued
after the 2021 edition):

- **2017** (WMPD 2019, Table 9-26):
  `https://ncses.nsf.gov/pubs/nsf19304/assets/data/tables/wmpd19-sr-tab09-026.xlsx`
- **2019** (WMPD 2021, Table 9-29):
  `https://ncses.nsf.gov/pubs/nsf21321/assets/data-tables/tables/nsf21321-tab009-029.xlsx`

## Coverage

- **Place:** `country/USA`
- **Years:** `2017` (766 observations) and `2019` (772 observations), totaling
  1,538 observations across 791 StatVars.
- **Dimensions:** Broad occupation (12 categories), sex (`Female`, `Male`, all),
  race/ethnicity (7 categories + all), and tenure status (4 categories + `Total`).

## Important Files

- `download_script.py`: Downloads and validates the raw 2017 and 2019 `.xlsx`
  workbooks into `source_files/` without modifying them.
- `pv_map.csv`: Maps table labels (`Table 9-26` / `Table 9-29`), occupation
  names across both editions, sex, race/ethnicity, tenure columns, and
  suppressed symbols (`D`, `S`, `*`).
- `metadata.csv`: Configures `stat_var_processor.py` output columns and disables
  `merged_cells` header propagation.
- `manifest.json`: Cloud Batch auto-refresh manifest.
- `provenance.mcf`: Provenance node metadata for `NCSES_DoctorateDegreeEmployment`.
- `validation_config.json`: Validates 2019 data coverage and top-level `All
  occupations` completeness.
- `statvar_test_config.json` and `test_data/`: Hermetic StatVar processor
  regression fixtures covering both 2017 and 2019 Excel layouts.
- `download_script_test.py`: Unit tests for workbook download and validation.

## Running Locally

From `statvar_imports/doctoratedegreeemployment/`:

```bash
python3 download_script.py
python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data="source_files/*.xlsx" \
  --pv_map=pv_map.csv \
  --config_file=metadata.csv \
  --intermediate_dir=intermediate \
  --output_path=output/doctoratedegreeemployment \
  --output_counters=counters/doctoratedegreeemployment.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
```

## Testing

From the repository root:

```bash
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/doctoratedegreeemployment
./run_tests.sh -p statvar_imports/doctoratedegreeemployment
```
