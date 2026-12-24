# New_Zealand_Census

## Overview

Imports national demographic summary figures and subnational population
estimates for New Zealand from Stats NZ Tatauranga Aotearoa (`www.stats.govt.nz`)
using `stat_var_processor.py`.

- **Source:** Stats NZ —
  [Population](https://www.stats.govt.nz/topics/population/) and
  [Information releases](https://www.stats.govt.nz/information-releases/)
- **License:** Creative Commons Attribution 4.0 International
  ([Stats NZ copyright](https://www.stats.govt.nz/about-us/copyright/))
- **Provenance:** `dc/base/New_Zealand_Census`
- **Coverage:**
  - **National (`country/NZL`):** 20 demographic and vital StatVars (estimated
    resident population as at 31 December, annual growth rate, male/female
    population, median age, sex ratio, live births, deaths, infant deaths,
    natural increase, life expectancy at birth by sex, fertility rate, median
    age of mothers, marriages/civil unions, and divorces), `1991` to latest
    published year (currently `2025`; life expectancy through `2024`).
  - **Subnational (82 resolved regions, districts, cities, and Auckland local
    board areas):** Estimated resident population at 30 June (`Count_Person`,
    `2018` to latest published year, currently `2026`) and annual population
    change (`IncrementalCount_Person`, `2021` to latest published year,
    currently `2026`).
- **Refresh schedule:** Automated weekly via Cloud Batch (`0 06 * * 2`).

## Prerequisites & Working Directory

Run commands from the import directory:

```bash
cd statvar_imports/statistics_new_zealand/new_zealand_census
```

Requires the repository Python environment (`./run_tests.sh -r` from repo root)
and access to `www.stats.govt.nz` (and GCS for `--existing_statvar_mcf`).

## Pipeline Steps

1. **Download (`download_script.py`):**
   - Dynamically discovers and downloads the latest National summary workbook
     (`Summary-figures-for-the-NZ-population-*.xlsx`) from
     `https://www.stats.govt.nz/topics/population/` (SilverStripe SSR JSON
     `DocumentLink`).
   - Downloads the 2021 legacy subnational ZIP (`2018–2021` baseline) and
     extracts `snpe-at30june21-population-table.csv` untouched.
   - Dynamically probes annual subnational release pages
     (`/information-releases/subnational-population-estimates-at-30-june-{YYYY}/`
     and `-provisional/` fallback) from `2022` through `current_year + 1`,
     saving all raw `.xlsx` workbooks untouched under `input_files/`.

2. **Preprocess (`preprocess.py`):**
   Separate from download and schema mapping; performs transformations that
   `stat_var_processor.py` cannot express directly:
   - **National:** Prefixes section headers to disambiguate identical row labels
     (`Males`/`Females` under both `Population` and `Life expectancy`), strips
     dynamic Stats NZ footnote numbers (e.g., `Infant deaths(4)`), cleans
     Excel floating-point artifacts, drops `..` missing cells, and unpivots all
     dynamic `YYYY` columns into `staged_inputs/nz_national_summary.csv`.
   - **Subnational:** Parses `Table 1` (regions) and `Table 2` (territorial
     authorities in Col A and indented Auckland local boards in Col B) across
     all `2022+` multi-sheet workbooks (each covering only a rolling 3-year
     window), strips `" P"` provisional suffixes, excludes national/island
     aggregates (`New Zealand`, `North/South Island regions`), normalizes place
     names via NFKD to reconcile macron drift (`Whangārei` vs. `Whangarei`),
     and stitches `2021` + `2022+` chronologically (newer release wins on
     overlapping years) into `staged_inputs/nz_subnational_population.csv`.

3. **Process (`stat_var_processor.py`):**
   ```bash
   python3 download_script.py
   python3 preprocess.py

   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=staged_inputs/nz_national_summary.csv \
     --pv_map=national_pvmap.csv \
     --config_file=national_metadata.csv \
     --statvar_dcid_remap_csv=nzl_demographics_statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=output_files/nzl_national_output \
     --output_counters=counters/national_counters.txt

   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=staged_inputs/nz_subnational_population.csv \
     --pv_map=subnational_pvmap.csv \
     --config_file=subnational_metadata.csv \
     --places_resolved_csv=subnational_places_resolved_csv.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=output_files/nzl_subnational_output \
     --output_counters=counters/subnational_counters.txt
   ```

## Important Files

- `config.py` — Stats NZ URLs, slug templates, regex patterns, and HTTP retry constants.
- `download_script.py` — Pure download & ZIP extraction script into `input_files/`.
- `preprocess.py` — Transforms raw files into `staged_inputs/*.csv`.
- `national_pvmap.csv` / `national_metadata.csv` — Year-dynamic National PVMap and config.
- `subnational_pvmap.csv` / `subnational_metadata.csv` — Year-dynamic Subnational PVMap and config.
- `subnational_places_resolved_csv.csv` — Reviewed place-name to Wikidata DCID mapping (82 places).
- `nzl_demographics_statvar_remap.csv` — Remaps generated StatVar DCIDs (`Count_Death`, `MedianMothersAge_BirthEvent`).
- `validation_config.json` — Automated freshness validation rules (`SQL_VALIDATOR`).
- `provenance.mcf` — Provenance node linked in `manifest.json`.
- `manifest.json` — Import automation specification.
- `statvar_test_config.json` & `test_data/` — Hermetic `stat_var_processor` test suite fixtures.

## Testing

From the repository root:

```bash
./run_tests.sh -p statvar_imports/statistics_new_zealand/new_zealand_census
.env/bin/python statvar_imports/statvar_imports_test.py --test_root=statvar_imports/statistics_new_zealand/new_zealand_census
```

## Refresh & Known Upstream Behavior

- Refreshes run automatically with no manual URL or year edits required.
- When Stats NZ rebases intercensal estimates after a census (e.g., the 2023
  Census rebase), historical 2018–2023 values revise legitimately, and Stats NZ
  removes superseded intercensal abridged life-expectancy rows (`..`) once
  complete period life tables are published.
