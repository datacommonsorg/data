# Eurostat Regional Education Enrollment (`EurostatData_Education_Enrollment`)

This directory contains the automated Data Commons import for Eurostat regional participation rate in education and training by sex, age group, and NUTS classification (`trng_lfse_04`), migrated to StatVar Processor.

## About the Dataset

- **Source:** Eurostat — Participation rate in education and training by sex, age and NUTS 2 region (`trng_lfse_04`)
- **Dataset page:** <https://ec.europa.eu/eurostat/databrowser/view/trng_lfse_04/default/table?lang=en>
- **Download URL:** <https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/trng_lfse_04/?format=TSV&compressed=true>
- **Documentation:** <https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Statistical_themes>
- **License:** <https://commission.europa.eu/legal-notice_en>
- **Geographic coverage:** European countries (`country/*`) and NUTS1 / NUTS2 regions (`nuts/*`), plus Eurostat regional aggregates present in the source table (`nuts/EA21`, `nuts/EU27_2020`).
- **Temporal coverage:** Annual observations (`2000`–present).
- **Schedule:** Weekly automated refresh via `manifest.json` (`cron_schedule`: `00 03 * * 2`).

### StatVars Covered

All observations are percentages (`unit: Percent`, `scalingFactor: 100`, `measurementMethod: EurostatRegionalStatistics`) for two age groups (`Years18To64`, `Years25To64`) and three gender breakdowns (`Total`, `Female`, `Male`):

- `Count_Person_18To64Years_EnrolledInEducationOrTraining_AsAFractionOfCount_Person_18To64Years`
- `Count_Person_18To64Years_EnrolledInEducationOrTraining_Female_AsAFractionOfCount_Person_18To64Years_Female`
- `Count_Person_18To64Years_EnrolledInEducationOrTraining_Male_AsAFractionOfCount_Person_18To64Years_Male`
- `Count_Person_25To64Years_EnrolledInEducationOrTraining_AsAFractionOfCount_Person_25To64Years`
- `Count_Person_25To64Years_EnrolledInEducationOrTraining_Female_AsAFractionOfCount_Person_25To64Years_Female`
- `Count_Person_25To64Years_EnrolledInEducationOrTraining_Male_AsAFractionOfCount_Person_25To64Years_Male`

## Processing Pipeline

No custom preprocessing or custom Python validation scripts are used; all transformation is handled declaratively by `stat_var_processor.py` and `validation_config.json`.

1. **Stage 1 — Download (`download.py`):**
   - Fetches the compressed SDMX 2.1 TSV (`trng_lfse_04.tsv.gz`) from Eurostat using `util/download_util.py` (retaining the TSV SDMX endpoint rather than `sdmx_cli.py` to preserve exact source layout and value flags).
   - Validates gzip integrity, UTF-8 encoding, TSV header (`freq,unit,sex,age,geo\TIME_PERIOD`), non-empty data rows, and rejects HTML error/soft-404 pages.
   - Atomically writes both `trng_lfse_04.tsv.gz` and the extracted `trng_lfse_04.tsv` unchanged into `artifacts/EurostatData_Education_Enrollment/input_files/`.
2. **Stage 3 — StatVar Processor (`tools/statvar_importer/stat_var_processor.py`):**
   - Reads the wide TSV directly with `input_delimiter=tab`, `word_delimiter="[ ,]"`, `header_rows=1`, `mapped_columns=1`, and `number_separator=", bpedusrf"` (stripping Eurostat annotation flags `b`, `e`, `u`, etc. while dropping missing `:` cells).
   - Maps column 1 (`Cell:1:1`) NUTS1/NUTS2/digit codes to `nuts/<GeoCode>`, and resolves 2-letter country codes via the shared `util/country_alpha2_pvmap.csv` loaded in the `observationAbout` namespace (`observationAbout:../../../../util/country_alpha2_pvmap.csv`).
   - Maps the 6 target `(unit, sex, age)` compound keys (`"pc {t|f|m} y{18|25}-64"`) and ignores non-percentage (`ths`) and non-target age (`y15-24`) rows via `#IgnoreRow`.
   - Reuses existing `25To64Years` StatVars from `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf` and remaps the 3 `18To64Years` StatVar DCIDs via `statvar_remap.csv` to match canonical schema DCIDs.
3. **Validation (`validation_config.json`):**
   - Merges repository defaults with `GOLDENS_CHECK` rules (`golden_data/golden_summary_report.csv`, `golden_data/golden_observations.csv`) and `check_max_date_freshness` (`SQL_VALIDATOR` requiring all 6 StatVars and `MaxDate >= year(current_date) - 2`).
   - Historical rows frozen in GCS under `<prefix>/historic/` are preserved and ingested automatically by the executor on every refresh. Because moving the manifest directory changes the GCS prefix from `scripts/...` to `statvar_imports/...`, ensure `historic/` (along with baseline version artifacts and `latest_version.txt`) is copied to the new prefix before the first scheduled run under the migrated path.

## Prerequisites & Working Directory

- Run manifest scripts from `statvar_imports/eurostat/regional_statistics_by_nuts/education_enrollment/`.
- Export `DC_API_KEY` in your environment for full `stat_var_processor.py` and `genmcf` Knowledge Graph resolution.
- Ensure Java is installed for `dc-import genmcf`.

## Important Files

- `manifest.json` — Automation manifest for `EurostatData_Education_Enrollment`.
- `download.py` / `download_test.py` — Stage 1 downloader and mocked unit tests.
- `eurostat_education_enrollment_pvmap.csv` — PV map for Eurostat keys, NUTS GeoCodes, and year columns.
- `eurostat_education_enrollment_statvar_processor_config.csv` — StatVar Processor settings.
- `statvar_remap.csv` — Remaps generated `18To64Years` DCIDs to canonical schema DCIDs.
- `provenance.mcf` — Provenance node (`dcid:dc/base/EurostatData_Education_Enrollment`).
- `validation_config.json` & `golden_data/` — Validation rules and golden reference sets.
- `statvar_test_config.json` & `test_data/` — Hermetic StatVar Processor regression test fixtures.

## Testing

Run all commands from the repository root:

```bash
# 1. Unit tests for download.py
./run_tests.sh -p statvar_imports/eurostat/regional_statistics_by_nuts/education_enrollment

# 2. Hermetic StatVar Processor regression test
.env/bin/python statvar_imports/statvar_imports_test.py \
  --test_root=statvar_imports/eurostat/regional_statistics_by_nuts/education_enrollment

# 3. Repository linters (ruff, yapf, absl_flags_lint)
./run_tests.sh -l
```
