# USA_DOL_Wages Import

Imports U.S. federal, state, and territory hourly minimum wage rates (`MinimumWage_Person`, unit `USDollarPerHour`) from the U.S. Department of Labor, Wage and Hour Division (WHD).

## Coverage & Sources

- **Historical table (`1968`–`2024`):** https://www.dol.gov/agencies/whd/state/minimum-wage/history (*Changes in Basic Minimum Wages in Non-Farm Employment Under State Law: Selected Years 1968 to 2024*, last revised January 2025)
- **Live current-year state rates (`2026+`):** https://www.dol.gov/agencies/whd/minimum-wage/state (*State Minimum Wage Laws*)
- **Place types:** Country (`country/USA`), U.S. States & District of Columbia (`geoId/01`–`geoId/56`), and U.S. Territories (`geoId/66` Guam, `geoId/69` Northern Mariana Islands, `geoId/72` Puerto Rico, `geoId/78` U.S. Virgin Islands)
- **StatVars:** `MinimumWage_Person` (Economy)
- **Years:** `1968`–`2024`, `2026+`
- **Place resolution:** Mapped directly to `geoId/*` and `country/USA` in `us_dol_wages_pvmap.csv`
- **License:** U.S. Federal Government Public Domain (https://www.dol.gov/general/aboutdol/copyright)

## `2025` Data Gap Justification

`2025` is intentionally **not backfilled**:

- DOL's historical compilation page (`/agencies/whd/state/minimum-wage/history`) was last revised in January 2025 and stops at `2024`.
- DOL's actively maintained current-rate pages (`/agencies/whd/minimum-wage/state` and `/agencies/whd/mw-consolidated`) publish only the currently effective year (`2026+`).
- Skipping a manual `2025` backfill keeps the pipeline simple, strictly primary-source driven, and free of third-party or manually reconstructed historical overrides.
- The 1-year gap between `2024` and `2026` is non-blocking (`StatsCheck_Data_Holes` is warning-only, and earlier years `1968`–`1998` already contain multi-year gaps). If DOL later updates `/history` to include `2025`, `preprocess.py` automatically prefers `/history` and ingests `2025` with zero code changes.

## Additional Processing Beyond `stat_var_processor`

`preprocess.py` handles HTML extraction and normalization that `stat_var_processor.py` cannot perform natively:

1. **HTML table merging & live prose scraping:** Joins the 6 wide HTML tables in `source_files/history.html` and merges them with the per-state `<h2>` sections in `source_files/state_minimum_wage.html`.
2. **Numeric cell cleaning:** Strips leading `$` prefixes (e.g., `$17.50` → `17.50`) and trailing footnote markers (`(a)`–`(j)`, `(i2)`, `[c]`, e.g., `10.85(g)` → `10.85`) only when the cleaned token is a single valid decimal/integer; ranges (`5.25-6.15`) and sentinels (`...`, `NA`) are preserved unchanged.
3. **Multi-rate state selection (consistent with `/history` conventions):**
   - **Oregon:** Uses the `(standard state rate)` figure (`$15.55` in `2026`, continuing `$14.70` in `2024`).
   - **New York:** Uses the `(remainder of the state)` figure (`$16.00` in `2026`, continuing `$15.00` in `2024`).
   - **New Jersey, Ohio, Montana, Oklahoma, and all single-rate states:** Uses the primary `Basic Minimum Rate (per hour)` figure (e.g., NJ `$15.92`, OH `$11.00`, MT `$10.85`, OK `$7.25`, GA `$5.15`, WY `$5.15`).
   - **No state minimum wage law (`AL`, `LA`, `MS`, `SC`, `TN`) & `American Samoa`:** Emits `...` (dropped by `stat_var_processor`).
4. **Automatic annual rollover retention (`previous_final_data.csv` + `post_2024_snapshots.csv`):** Because `/agencies/whd/minimum-wage/state` overwrites the current year in place each January (e.g., `2026` → `2027` → `2028`), `usa_dol_wages_download_script.py` best-effort downloads the prior accepted `final_data.csv` from `gs://datcom-prod-imports/statvar_imports/usa_dol/minimum_wage/USA_DOL_Wages/latest_version.txt` to `source_files/previous_final_data.csv`, and `preprocess.py` carries forward all post-history years (`> max_history_year`) automatically across rollovers with zero manual commits. `post_2024_snapshots.csv` remains checked in as the `2026` seed and deterministic offline fallback. Year precedence is: `/history` > live `/minimum-wage/state` > prior GCS `final_data.csv` > `post_2024_snapshots.csv`.

## Important Files

- `usa_dol_wages_download_script.py` — Downloads raw unmodified HTML pages to `source_files/history.html` and `source_files/state_minimum_wage.html`, plus best-effort prior accepted `source_files/previous_final_data.csv` from GCS.
- `preprocess.py` — Parses raw HTML, cleans numeric cells, carries forward prior post-history years from `source_files/previous_final_data.csv` and `post_2024_snapshots.csv`, merges live current-year rates, and writes `input_files/final_data.csv`.
- `post_2024_snapshots.csv` — Checked-in `2026` seed snapshot and deterministic offline fallback for rollover retention.
- `us_dol_wages_pvmap.csv` — StatVar Processor PV map (`MinimumWage_Person`, `USDollarPerHour`, dynamic `{Number}` years, and place DCIDs).
- `us_dol_wages_metadata.csv` — StatVar Processor config file.
- `validation_config.json` — Annual freshness validation rule (`check_annual_freshness`).
- `provenance.mcf` — Provenance node metadata (`dc/base/USA_DOL_Wages`).
- `statvar_test_config.json` & `test_data/` — StatVar Processor regression test config and unit-test HTML fixtures.

## How to Run Locally

From `statvar_imports/usa_dol/minimum_wage/` (with the repo `.env` active):

```bash
python3 usa_dol_wages_download_script.py
python3 preprocess.py
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --input_data=input_files/final_data.csv \
  --pv_map=us_dol_wages_pvmap.csv \
  --config_file=us_dol_wages_metadata.csv \
  --output_path=output/us_dol_wages \
  --output_counters=counters/us_dol_wages_counters.csv
```

## Testing

From the repository root (with `.env` active):

```bash
# Unit tests for download & preprocess scripts
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -p statvar_imports/usa_dol/minimum_wage

# StatVar Processor regression test
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/usa_dol/minimum_wage

# Lint & formatting checks
PYTHON_REQUIREMENTS_INSTALLED=true ./run_tests.sh -l
```

## Refresh Procedure

Automated weekly on Fridays at `09:30 UTC` (`cron_schedule: "30 09 * * 5"`). When DOL rolls `/agencies/whd/minimum-wage/state` to a new calendar year before updating `/history`, `usa_dol_wages_download_script.py` and `preprocess.py` automatically carry forward all prior post-history years from the previous accepted GCS version (`latest_version.txt` → `source_files/input_files/final_data.csv`) so no historical observations are deleted. If DOL later updates `/history` to cover earlier years, `/history` automatically takes precedence.
