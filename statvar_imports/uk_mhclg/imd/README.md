# UK MHCLG English Indices of Deprivation (`UnitedKingdomMHCLG_IMD2019`)

Imports the **English Indices of Deprivation (IMD) File 7** dataset published by
the UK Ministry of Housing, Communities and Local Government (MHCLG) into Data
Commons using the StatVar Processor.

## Source & License

- **Landing page:**
  [English indices of deprivation 2019](https://www.gov.uk/government/statistics/english-indices-of-deprivation-2019)
- **Programmatic discovery API:**
  `https://www.gov.uk/api/content/government/statistics/english-indices-of-deprivation-2019`
- **Direct raw dataset:** File 7 (`All IoD2019 Scores, Ranks, Deciles and Population Denominators`, CSV) hosted on `assets.publishing.service.gov.uk` (discovered dynamically from the GOV.UK Content API).
- **License:** [UK Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/) (compatible with CC-BY-4.0).
- **Authentication / API keys:** None required for source download.

## Dataset Coverage

- **Geography:** All **32,844** Census 2011 Lower Layer Super Output Areas
  (LSOAs) in England (`gss/E01000001`..`gss/E01033768`).
- **Temporal coverage:** Observation year `2019` (fixed-vintage release).
- **StatisticalVariables (48 total = 16 domains/sub-domains × 3 stat types):**
  - Overall Index of Multiple Deprivation (IMD)
  - 7 domains: Income, Employment, Education Skills and Training, Health
    Deprivation and Disability, Crime, Barriers to Housing and Services, Living
    Environment
  - 2 supplementary indices: IDACI (`age: YearsUpto15`) and IDAOPI
    (`age: Years60Onwards`)
  - 6 sub-domains: Children and Young People, Adult Skills, Geographical
    Barriers, Wider Barriers (`HousingDeprivation`), Indoors Living Environment,
    Outdoors Living Environment
  - 3 `statType`s per domain: `measuredValue` (Score), `rankingValue` (Rank,
    `1` = most deprived), and `decileValue` (Decile, `1` = most deprived 10%).
  - **Total observations:** `48 × 32,844 = 1,576,512` (restores the 6
    `IndoorLivingEnvironment` and `OutdoorLivingEnvironment` StatVars —
    `197,064` observations — that were omitted by a copy-paste defect in the
    legacy manual TMCF).
  - The 5 mid-2015 population denominator columns in File 7 are intentionally
    unmapped to match existing production scope.

## Prerequisites & Working Directory

1. Create and activate the repository Python environment from the repo root:
   ```bash
   ./run_tests.sh -r
   source .env/bin/activate
   ```
2. Run all import commands below from this import directory:
   `statvar_imports/uk_mhclg/imd/`.

## Download & Processing Steps

1. **Download raw source files** (no transformation is performed by `download.py`;
   it saves both the raw GOV.UK Content API JSON and the raw File 7 CSV
   atomically under `input_files/`):
   ```bash
   python3 download.py --release_year=2019 --output_dir=input_files
   ```
2. **Run the StatVar Processor** (`stat_var_processor.py` performs the complete
   tabular-to-SVObs transformation; no custom CSV reshaping or custom
   post-processing is used):
   ```bash
   python3 ../../../tools/statvar_importer/stat_var_processor.py \
     --input_data=input_files/iod2019_file7.csv \
     --pv_map=uk_imd_pvmap.csv \
     --config_file=uk_imd_statvar_processor_config.csv \
     --statvar_dcid_remap_csv=uk_imd_statvar_remap.csv \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=output/uk_imd_2019 \
     --output_counters=counters/uk_imd_2019_counters.csv
   ```
   - All 48 StatVars already exist in `datacommonsorg/schema`
     (`stat_vars/uk_imd_stat_vars.mcf`) and
     `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`, so no new
     `_stat_vars.mcf` is emitted on normal runs.
   - `uk_imd_statvar_remap.csv` maps auto-generated DCIDs to the existing
     production DCIDs so local/offline runs without GCS access produce identical
     `variableMeasured` values.
3. **Lint / GenMCF & Validation (optional local check):**
   ```bash
   ../../../import-automation/executor/scripts/run_import_tool.sh \
     -o /tmp/uk_imd_genmcf genmcf output/uk_imd_2019.tmcf output/uk_imd_2019.csv
   python3 -m tools.import_validation.runner \
     --validation_config=validation_config.json \
     --stats_summary=/tmp/uk_imd_genmcf/summary_report.csv \
     --lint_report=/tmp/uk_imd_genmcf/report.json \
     --validation_output=/tmp/uk_imd_validation.csv
   ```

## Important Files

| File | Purpose |
| :--- | :--- |
| `download.py` | Queries GOV.UK Content API, resolves the current File 7 CSV URL, validates headers/soft-404s, and saves raw JSON + CSV atomically. |
| `download_test.py` | Hermetic unit tests for `download.py` (no `stat_var_processor` calls). |
| `uk_imd_pvmap.csv` | Lowercase prefix PV map covering all 48 deprivation columns, `gss/{Data}` place mapping, and exact filename `observationDate` keys (resilient to IoD2025 header shifts). |
| `uk_imd_statvar_remap.csv` | 48-row DCID remap from auto-generated StatVar DCIDs to existing production DCIDs. |
| `uk_imd_statvar_processor_config.csv` | StatVar Processor metadata and non-default layout config. |
| `manifest.json` | Cloud Batch auto-refresh manifest (`UnitedKingdomMHCLG_IMD2019`). |
| `validation_config.json` | Import-specific validation rules (48 StatVars, 32,844 LSOAs, year `2019`, rank/decile bounds). |
| `test_data/` | Representative raw API JSON, 10-row raw File 7 CSV sample, and expected SVP CSV/TMCF outputs. |

## Testing & Regenerating Fixtures

- **Unit tests (from repo root):**
  ```bash
  ./run_tests.sh -p statvar_imports/uk_mhclg/
  ```
- **Verify or regenerate StatVar Processor `test_data/` fixtures (from this directory):**
  ```bash
  python3 ../../../tools/statvar_importer/stat_var_processor.py \
    --input_data=test_data/iod2019_file7.csv \
    --pv_map=uk_imd_pvmap.csv \
    --config_file=uk_imd_statvar_processor_config.csv \
    --statvar_dcid_remap_csv=uk_imd_statvar_remap.csv \
    --output_path=/tmp/uk_imd_check/uk_imd_2019_output \
    --output_counters=/tmp/uk_imd_check/counters.csv
  for ext in .csv .tmcf; do
    diff <(sort /tmp/uk_imd_check/uk_imd_2019_output$ext) \
      <(sort test_data/uk_imd_2019_output$ext) && echo "Same: uk_imd_2019_output$ext"
  done
  ```

## Refresh Procedure & Future `IoD2025` Notes

- `UnitedKingdomMHCLG_IMD2019` runs on a quarterly schedule (`0 6 1 1,4,7,10 *`)
  to pick up any GOV.UK errata revisions automatically.
- **Note on `IoD2025`:** MHCLG published English Indices of Deprivation 2025
  using **33,755 Census 2021 England LSOAs** (and 55 underlying indicators).
  `download.py --release_year=2025` and `uk_imd_pvmap.csv` already support the
  `IoD2025` CSV format (including its truncated column-37 header), but onboarding
  `IoD2025` is gated on first loading ONS 2021 LSOA boundaries into
  `GeoCoordinatesData_UK` (preserving 2011 LSOAs) and finalizing schema naming
  for multi-vintage IMD data.
