# USDOL ETA 539: Weekly Claims and Extended Benefits Trigger Data (`USDOL_ETA539`)

## Overview

- **Source:** U.S. Department of Labor, Employment and Training Administration (ETA 539) — [Weekly Claims and Extended Benefits Trigger Data](https://oui.doleta.gov/unemploy/)
- **Source CSV:** `https://oui.doleta.gov/unemploy/csv/ar539.csv`
- **Import Name:** `USDOL_ETA539`
- **Schedule:** Weekly on Fridays (`0 16 * * 5` UTC)
- **Temporal Coverage:** Weekly (`P1W` and `P13W`), `1984-06-09` to present
- **Geographic Coverage:** 50 U.S. states, District of Columbia (`geoId/11`, `geoId/11001`, `geoId/1150000`), Puerto Rico (`geoId/72`), Virgin Islands (`geoId/78`), and `country/USA` (plus `AS`, `GU`, `MP`, `UM` mapped in places PV map).
- **StatVars (17 total):**
  - 10 raw weekly (`P1W`) claim counts (`c3`–`c7` initial claims; `c8`–`c12` continued claims)
  - 5 aggregated weekly (`P1W`) total claims (`c3+c8`, `c4+c9`, `c5+c10`, `c6+c11`, `c7+c12`)
  - 1 13-week (`P13W`) insured unemployment continued claims moving average (`c17`)
  - 1 13-week (`P13W`) insured unemployment rate (`c19`, state/territory level only)

## Processing & Aggregations

No custom preprocessing script is used; all transformations are handled by `stat_var_processor.py` across two runs sharing `eta539_pvmap.csv` and `eta539_statvar_processor_config.csv`:

1. **State & Territory Run (`eta539_pvmap.csv`, `eta539_places_pvmap.csv`):**
   - Emits all 17 StatVars per state/territory.
   - Maps `DC` to three Data Commons entities (`geoId/11`, `geoId/11001`, `geoId/1150000`) to preserve existing state, county, and city coverage using `multi_value_properties: observationAbout`.
   - Sums Initial + Continued claim pairs (`c3+c8` .. `c7+c12`) using `multi_value_properties: claimType` and `#Aggregate: sum`, automatically setting `measurementMethod` to `dcAggregate/BLSSeasonallyUnadjusted` on the aggregated series while keeping `BLSSeasonallyUnadjusted` on individual series.
2. **National (`country/USA`) Run (`eta539_pvmap.csv`, `eta539_usa_pvmap.csv`):**
   - Passes `eta539_usa_pvmap.csv` after `eta539_pvmap.csv` to set `observationAbout: country/USA` (counting `DC` once per week, avoiding triple-counting `DC` in national totals), set `measurementMethod: dcAggregate/BLSSeasonallyUnadjusted`, and ignore `c19`.
   - Sums the 16 `count` StatVars across states/territories with `measurementMethod: dcAggregate/BLSSeasonallyUnadjusted` (including early single-state dates in 1984–1985).
   - Excludes `c19` (`InsuredUnemploymentRate_Person_WithCoveredEmployment_MovingAverage1WeekWindow`), which is a rate and cannot be summed to `country/USA`.

## Files

| File | Description |
| --- | --- |
| `manifest.json` | Import specification (`USDOL_ETA539`) for automated Cloud Batch runs |
| `download.py` | Downloads `ar539.csv` atomically with retries, HTTP/HTML checks, and header/row validation |
| `download_test.py` | Unit tests for `download.py` |
| `eta539_pvmap.csv` | Main PV mappings (`DEFAULT_PV`, `rptdate`, columns `c3`–`c12`, `c17`, and `c19`) |
| `eta539_places_pvmap.csv` | Column-scoped (`st:*`) US state/territory mappings (with 3-entity `DC` override) |
| `eta539_usa_pvmap.csv` | National override (`DEFAULT_PV` for `country/USA` + `dcAggregate/BLSSeasonallyUnadjusted`, and `#ignore` on `c19`) |
| `eta539_statvar_processor_config.csv` | Shared `stat_var_processor.py` configuration (`recon_property="variableMeasured,measurementMethod"` avoids reconciling numeric/date literals) |
| `validation_config.json` | Import-specific validation rules (`MAX_DATE_CONSISTENT` and 21-day rolling weekly freshness) |
| `statvar_test_config.json` | Hermetic StatVar Processor regression tests for state/territory and national runs |
| `test_data/` | Sample input (`eta539_input.csv`), local `existing_stat_vars.mcf`, and expected processor outputs |

## Running Locally

From `statvar_imports/usa_dol/eta539/` (with repository `.env` active):

```bash
# 1. Download raw CSV
python3 download.py

# 2. Generate state/territory observations
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/ar539.csv \
  --pv_map=eta539_pvmap.csv,eta539_places_pvmap.csv \
  --config_file=eta539_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/eta539 \
  --output_counters=counters/eta539_counters.csv

# 3. Generate country/USA aggregated observations
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/ar539.csv \
  --pv_map=eta539_pvmap.csv,eta539_usa_pvmap.csv \
  --config_file=eta539_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/eta539_usa \
  --output_counters=counters/eta539_usa_counters.csv
```

## Testing & Validation

From the repository root:

```bash
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/usa_dol/eta539
./run_tests.sh -p statvar_imports/usa_dol/eta539
./run_tests.sh -l
```
