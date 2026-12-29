<!--
Copyright 2025 Google LLC

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

     http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# SouthKorea_Education Import

Annual school education statistics for South Korea (`country/KOR` and all 17
`AdministrativeArea1` provinces/metropolitan cities), covering institutions,
students, entrants, graduates, teachers, clerical staff, and classrooms across
five school levels (Kindergarten, Elementary School, Middle School, High School,
and Junior College), broken down by school type (total, national, public,
private), gender, grade, and coeducation status.

## Source, License, and Coverage

- **Publisher:** Korean Educational Development Institute (KEDI, `orgId=334`),
  *Statistics of Education*, distributed via the
  [Korean Statistical Information Service (KOSIS)](https://kosis.kr/eng/statisticsList/statisticsListIndex.do),
  Ministry of Data and Statistics (formerly Statistics Korea / KOSTAT).
- **License:** [Public Data Act (Republic of Korea)](https://kosis.kr/eng/aboutKosis/policyPublicData.do)
  (`dcid:PublicDomain`).
- **Release frequency:** Annual (`P1Y`, typically published in October).
- **Autorefresh type:** Fully automated (`dcid:GCPCloudRunAutomaticRefresh`),
  scheduled weekly on Monday at `00:30 UTC` (`30 0 * * 1`) in `manifest.json`.
  No API key or credentials are required.

| School Level | KOSIS Table ID | Start Year | Header Rows | Output Prefix |
|---|---|---:|---:|---|
| Elementary School | [`DT_1963003_002`](https://kosis.kr/statHtml/statHtml.do?orgId=334&tblId=DT_1963003_002&vw_cd=MT_ETITLE&list_id=H1_2&language=en&conn_path=MT_ETITLE) | 2011 | 3 | `output/elementary_school` |
| High School | [`DT_1963003_004`](https://kosis.kr/statHtml/statHtml.do?orgId=334&tblId=DT_1963003_004&vw_cd=MT_ETITLE&list_id=H1_2&language=en&conn_path=MT_ETITLE) | 2013 | 5 | `output/high_school` |
| Junior College | [`DT_1963003_011`](https://kosis.kr/statHtml/statHtml.do?orgId=334&tblId=DT_1963003_011&vw_cd=MT_ETITLE&list_id=H1_2&language=en&conn_path=MT_ETITLE) | 2013 | 4 | `output/junior_college` |
| Kindergarten | [`DT_1963003_001`](https://kosis.kr/statHtml/statHtml.do?orgId=334&tblId=DT_1963003_001&vw_cd=MT_ETITLE&list_id=H1_2&language=en&conn_path=MT_ETITLE) | 2014 | 3 | `output/kindergarten` |
| Middle School | [`DT_1963003_003`](https://kosis.kr/statHtml/statHtml.do?orgId=334&tblId=DT_1963003_003&vw_cd=MT_ETITLE&list_id=H1_2&language=en&conn_path=MT_ETITLE) | 2013 | 4 | `output/middle_school` |

`download.py` preserves each table's existing Knowledge Graph start year and
dynamically discovers the latest published annual year from KOSIS (no hardcoded
end year).

## Important Files

- `download.py`: Credential-free KOSIS downloader (delegating the shared
  `requests.Session` workflow to `../kosis_download.py`) across `statHtml.do` ->
  `statHtmlContent.do` -> `treeInfo.do` (when needed for full classification
  trees) -> `downGrid.do` -> `downNormal.do`. Saves raw, unmodified UTF-8 CSV
  exports in `<= 5`-year chunks (default 4 years to stay under KOSIS's
  per-export column/cell limit on High School) as
  `source_files/<table_name>_<start_year>_<end_year>.csv`.
- `download_test.py` and `../kosis_download_test.py`: Unit tests for the
  education table specs and shared KOSIS downloader (HTML/year discovery, tree
  expansion, chunking, CSV validation, retries/backoff, redaction, atomic writes,
  and stale-chunk cleanup).
- `*_pvmap.csv` and `places_resolved.csv`: StatVar Processor PV maps and
  canonical `country/KOR` + 17 `AdministrativeArea1` place mappings.
  - Note: No separate preprocessing script is used. The `Others` /
    `Classrooms_Other` classroom breakdown column introduced by KOSIS in
    `2025`+ exports is ignored directly via `#ignore` entries in the PV maps,
    matching the other ignored classroom subcategories.
  - Note: `junior_college_pvmap.csv` intentionally retains `Co-educarion` to
    match KOSIS's upstream English label. The PV maps currently list annual
    year keys through `2030` and should be extended before `2031` data is
    published.
- `*_metadata.csv`: StatVar Processor configuration per school level (each sets
  empty `word_delimiter,` so year-stamped chunk filenames on deep paths cannot
  substring-match year keys as file-level PVs, and omits static `end_date`).
- `manifest.json`: Automated import specification (5 consolidated
  `import_inputs`, one per school level). `input3` (`kindergarten`)
  intentionally omits `node_mcf` for now (matching the prior manifest;
  `provenance.mcf` is declared on `input0`, and `demographics/manifest.json`
  `input0` similarly keeps `provenance.mcf` while omitting its generated MCFs).
  All 56 kindergarten StatVars already exist in the Knowledge Graph
  (`dc/base/Schema`). Although `tools/statvar_importer/config_flags.py`
  defaults top-level `output_nodes_with_additions` to `False`,
  `write_statvars_mcf` in `tools/statvar_importer/stat_var_processor.py` does
  not read that key when calling `drop_existing_mcf_nodes`
  (`tools/statvar_importer/mcf_filter.py`); instead it falls back to an inline
  `statvar_diff_config` dict with `'output_nodes_with_additions': True`.
  Because `statvar_diff_config` has no default or CLI flag in `config_flags.py`,
  `set_config_value` leaves a CSV `metadata.csv` value as a raw string rather
  than parsing it into a dict. `drop_existing_mcf_nodes` queries the live Data
  Commons API rather than `--existing_statvar_mcf`: although
  `test_data/existing_stat_vars.mcf` (sliced from
  `gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`) carries both
  `schoolType: PublicSchool` and `typeOfSchool: PublicSchool` on
  `Count_Student_Kindergarten_PublicSchool` and
  `Count_Student_Female_Kindergarten_PublicSchool`, the live API returns only
  `schoolType: dcid:PublicSchool`, whereas `kindergarten_pvmap.csv` sets
  `typeOfSchool: PublicSchool` (matching the other `PublicSchool` kindergarten
  StatVars). As a result, 54 of 56 StatVars are dropped and those 2 are retained
  into `output/kindergarten_stat_vars.mcf` (`input-nodes-with-additions=2`),
  which also skips the early empty return in `write_statvars_mcf` and emits
  `output/kindergarten_stat_vars_schema.mcf` redefining 2 core properties
  (`dcid:schoolGradeLevel` and `dcid:typeOfSchool`). Omitting
  `output/kindergarten*.mcf` avoids ingesting those 4 conflicting schema nodes.
  Follow-up: set `"node_mcf": "output/kindergarten*.mcf"` on `input3` once a
  separate `tools/statvar_importer` change stops `write_statvars_mcf` from
  re-emitting those 2 existing nodes (which also stops
  `kindergarten_stat_vars_schema.mcf`); until then, declare any new StatVar
  added to `kindergarten_pvmap.csv` in the schema.
- `provenance.mcf`: Provenance metadata node (`dc/base/SouthKorea_Education`).
- `validation_config.json`: Import-specific freshness and non-negative value
  validation rules (merged with `tools/import_validation/validation_config.json`).
- `statvar_test_config.json` and `test_data/`: Hermetic StatVar Processor test
  configuration (7 entries, splitting high school and middle school into two
  entries each to keep every golden CSV under 100 data rows while covering all
  four school classifications), descending year-stamped 2024–2026 sample
  fixtures covering the 2025+ `#ignore` columns, scoped
  `existing_stat_vars.mcf`, and `.csv`, `.tmcf`, and `*_stat_vars.mcf` golden
  outputs.

## Prerequisites and Working Directory

From the repository root, install dependencies and activate the virtual
environment:

```bash
./run_tests.sh -r
source .env/bin/activate
```

Run the download and processing commands below from this import directory:

```bash
cd statvar_imports/southkorea_statistics/education
```

## How to Run

### Step 1: Download raw CSVs from KOSIS

```bash
python3 download.py --output_dir=source_files --noenable_cloud_logging
```

Optional flags: `--end_year=<YYYY>` (`>= 1900`, defaults to latest published
year; must be `>= 2014` when downloading all five tables),
`--chunk_years=<1..5>` (default `4`), `--timeout_secs` (`>= 1`),
`--max_retries` (`>= 1`), `--retry_delay_secs` (`>= 0`), `--retry_backoff`
(`>= 1`), and `--enable_cloud_logging` (defaults to `True` for GCP runs; pass
`--noenable_cloud_logging` locally without GCP credentials). Run
`python3 download.py --help` to list all flags.

**Download-time validation & file handling (outside `stat_var_processor`):**
`download.py` does not modify, filter, or merge CSV contents. It validates each
response before atomically publishing all chunks for a table (rejecting empty
payloads, HTML soft-error pages, invalid UTF-8, malformed CSV quoting via
`strict=True`, unexpected header labels/depth, ragged rows, missing requested
years, and per-year column or data-row counts below each table's truncation
floor), and removes superseded
`<table_name>_<YYYY>_<YYYY>.csv` files from prior runs only after all chunks for
that table succeed (preventing overlapping years when a new year expands the
trailing chunk, e.g., `*_2025_2026.csv` -> `*_2025_2027.csv`).

### Step 2: Process with StatVar Processor

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/elementary_school_*.csv' --pv_map=elementary_school_pvmap.csv,places_resolved.csv --config_file=elementary_school_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/elementary_school --output_counters=counters/elementary_school_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/high_school_*.csv' --pv_map=high_school_pvmap.csv,places_resolved.csv --config_file=high_school_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/high_school --output_counters=counters/high_school_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/junior_college_*.csv' --pv_map=junior_college_pvmap.csv,places_resolved.csv --config_file=junior_college_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/junior_college --output_counters=counters/junior_college_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/kindergarten_*.csv' --pv_map=kindergarten_pvmap.csv,places_resolved.csv --config_file=kindergarten_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/kindergarten --output_counters=counters/kindergarten_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/middle_school_*.csv' --pv_map=middle_school_pvmap.csv,places_resolved.csv --config_file=middle_school_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/middle_school --output_counters=counters/middle_school_counters.csv
```

## Validation and Refresh Notes

`validation_config.json` adds two rules on top of the global defaults (including
`DELETED_RECORDS_PERCENT <= 0.1%`, empty import, missing refs, and lint checks):

- `check_active_statvars_freshness` (`SQL_VALIDATOR`): verifies active StatVars
  have `COALESCE(TRY_CAST(MaxDate AS INTEGER), 0) >= current year` from
  December onward and `>= current year - 1` during January–November (matching
  KEDI's annual October release of year `Y` with a buffer past late October, and
  failing closed on `NULL` or non-integer `MaxDate` values), while the 19
  discontinued/inactive series retain
  their last published year (`2013` for all-male junior colleges; `2019` for
  kindergarten re-enrollments, middle/high school total faculty, and national
  all-female high schools).
- `check_non_negative_counts` (`MIN_VALUE_CHECK`): verifies all count StatVars
  are `>= 0`.

**One-time migration note (9 -> 5 `import_inputs`):** Consolidating the legacy
9 split `import_inputs` (`input0`–`input8`) into 5 school-level inputs
(`input0`–`input4`) preserves 100% of observations at the import level (`0`
deletions), but because the automated validator diffs each `input<N>` against
the previous version's `input<N>`, the first post-merge run compares `input2`
(`junior_college`) vs. legacy `high_school_2`, `input3` (`kindergarten`) vs.
legacy `high_school_3`, and `input4` (`middle_school`) vs. legacy
`junior_college_1`, requiring a **one-time manual validation approval**.
Subsequent runs compare matching school-level inputs directly.

## Testing

From the repository root (with `.env` activated):

```bash
./run_tests.sh -p statvar_imports/southkorea_statistics/
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/southkorea_statistics/education
```
