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

# SouthKorea_Demographics Import

Annual population, household, housing unit, and population density statistics
for South Korea (`country/KOR`, all 17 `AdministrativeArea1`
provinces/metropolitan cities, and mapped `AdministrativeArea2`
cities/counties/districts), broken down by sex, nativity, household type, and
residence type.

## Source, License, and Coverage

- **Publisher:** Ministry of Data and Statistics (formerly Statistics Korea /
  KOSTAT, `orgId=101`), *Population and Housing Census*, distributed via the
  [Korean Statistical Information Service (KOSIS)](https://kosis.kr/eng/statisticsList/statisticsListIndex.do).
- **License:** [Public Data Act (Republic of Korea)](https://kosis.kr/eng/aboutKosis/policyPublicData.do)
  (`dcid:PublicDomain`).
- **Release frequency:** Annual (`P1Y`; year `Y-1` is typically published in
  late July or early August of year `Y`).
- **Autorefresh type:** Fully automated (`dcid:GCPCloudRunAutomaticRefresh`),
  scheduled weekly on Sunday at `08:30 UTC` (`30 8 * * 0`) in `manifest.json`.
  No API key or credentials are required.

| Dataset | KOSIS Table ID | Start Year | Export Options | Output Prefix |
|---|---|---:|---|---|
| Population, Households & Housing Units | [`DT_1IN1502`](https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1IN1502&vw_cd=MT_ETITLE&list_id=A11_2015_1&language=en&conn_path=MT_ETITLE) | 2015 | Levels 1 & 2 only, `dataOpt=cden`, `rowAxis=A,TIME`, `colAxis=ITEM` | `output/population_census` |
| Population Density | [`DT_1B08024`](https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1B08024&vw_cd=MT_ETITLE&list_id=A1_13&language=en&conn_path=MT_ETITLE) | 2015 | All 18 level-1 divisions, default `dataOpt=en` | `output/population_density` |

`download.py` preserves the existing Knowledge Graph start year (`2015`) and
dynamically discovers the latest published annual year from KOSIS (no hardcoded
end year). For `DT_1IN1502`, filtering strictly to hierarchy levels 1 and 2
prevents years ending in `0` or `5` (such as `2025`) from pulling the ~3,800
level-3 `eup/myeon/dong` rows.

## Important Files

- `download.py`: Credential-free KOSIS downloader delegating the shared
  `requests.Session` export workflow to `../kosis_download.py`. Writes raw,
  unmodified UTF-8 CSV exports in `<= 5`-year chunks (default 4 years) to
  `source_files/population_census_<start>_<end>.csv` (named `population_census`
  to avoid glob-prefix overlap with `population_density`) and
  `source_files/population_density_<start>_<end>.csv`.
- `download_test.py` and `../kosis_download_test.py`: Unit tests for the
  demographics table specs and shared KOSIS downloader.
- `population_pvmap.csv` and `population_density_pvmap.csv`: StatVar Processor
  PV maps. No separate preprocessing script is used:
  - `population_pvmap.csv` extracts the leading KOSIS administrative code into
    `kosis_<code>` via `#Regex`, extracts the 4-digit year dynamically from
    `TIME Period` (e.g., `Y2025 2025` -> `2025`, with no hardcoded year cutoff),
    maps the `dataOpt=cden` English item headers directly, and ignores
    `Total for eups`/`myeons`/`dongs` plus duplicate level-2 `29010 Sejong-si`
    (level-1 `29` is mapped).
  - `population_density_pvmap.csv` currently lists annual year keys through
    `2030` (extend before `2031` data is published) and intentionally leaves
    `unit` unset on `Count_Person_PerArea` to preserve the existing facet.
- `population_places_resolved_csv.csv`: Admin-code-keyed (`kosis_<code>`) place
  map (`126` codes -> `124` unique DCIDs), including all 17 `AdministrativeArea1`
  entities (with canonical DCIDs for Gwangju `wikidataId/Q41283`, Daejeon
  `wikidataId/Q20921`, and Jeju `wikidataId/Q41164`), all 29 disambiguated
  districts sharing the 6 duplicate names (`Jung-gu`, `Gangseo-gu`, `Seo-gu`,
  `Dong-gu`, `Nam-gu`, `Buk-gu`), non-overlapping `Gunwi-gun` codes
  (`37510` 2015–2022, `22520` 2023+ -> `wikidataId/Q50215`), and Incheon's
  renamed `Nam-gu` / `Michuhol-gu` (`23030` 2015–2017, `23090` 2018+ ->
  `wikidataId/Q50365`).
- `population_density_places_resolved_csv.csv`: Place map for `country/KOR` and
  all 17 `AdministrativeArea1` divisions.
- `population_metadata.csv` and `population_density_metadata.csv`: StatVar
  Processor configs (`population_metadata.csv` sets
  `place_resolver_local_only,True` so unmapped synthetic `kosis_<code>` keys are
  never sent to external APIs and the CSV is never rewritten in place;
  `population_density_metadata.csv` sets empty `word_delimiter,` so
  year-stamped chunk filenames on deep paths cannot substring-match `2015`–`2030`
  keys as file-level PVs).
- `manifest.json`: Automated import specification (`input0` `population_census`,
  `input1` `population_density`). `input0` uses the distinct output prefix
  `output/population_census` so `output/population_census_*.mcf` will not
  collide with `output/population_density_*.mcf` on `input1`, and intentionally
  keeps `"node_mcf": "provenance.mcf"` (omitting
  `output/population_census_*.mcf`) for now. All 15 StatVars already exist in
  the Knowledge Graph. Although `tools/statvar_importer/config_flags.py`
  defaults top-level `output_nodes_with_additions` to `False`,
  `write_statvars_mcf` in `tools/statvar_importer/stat_var_processor.py` does
  not read that key when calling `drop_existing_mcf_nodes` (which queries the
  live Data Commons API); instead it falls back to an inline
  `statvar_diff_config` dict with `'output_nodes_with_additions': True`.
  Because `statvar_diff_config` has no default or CLI flag in `config_flags.py`,
  `set_config_value` leaves a CSV `metadata.csv` value as a raw string rather
  than parsing it into a dict. Against the live API, 11 of 15 StatVars match
  cleanly and 4 have diffs: 3 are retained into
  `output/population_census_stat_vars.mcf` (`input-nodes-with-additions=3`)
  because `nativity` is modified relative to the live API's multi-valued
  entries (`Count_Person_Native` has `nativity: dcid:Native,dcid:USC_Native`
  plus `age: dcid:Years5Onwards`; `Count_Person_Male_ForeignBorn` and
  `Count_Person_Female_ForeignBorn` have
  `nativity: dcid:ForeignBorn,dcid:USC_ForeignBorn`), while
  `Count_Person_ForeignBorn` is dropped (`error-input-ignore-node-diff=1`, 12 of
  15 dropped total) because the live API only adds
  `placeOfBirth: dcid:ForeignBorn` with `nativity: dcid:ForeignBorn` unchanged.
  Keeping `output/population_census_*.mcf` out of `input0` `node_mcf` avoids
  re-ingesting those 3 existing core StatVar definitions (while `input1` uses
  `output/population_density_*.mcf`). Follow-up: switch `input0` `node_mcf` to
  `["output/population_census_*.mcf", "provenance.mcf"]` once a separate
  `tools/statvar_importer` change stops `write_statvars_mcf` from re-emitting
  those existing nodes; until then, declare any new StatVar added to
  `population_pvmap.csv` in the schema.
- `provenance.mcf`: Provenance metadata node (`dc/base/SouthKorea_Demographics`).
- `validation_config.json`: Import-specific freshness, consistency, and
  non-negative value validation rules (merged with
  `tools/import_validation/validation_config.json`).
- `statvar_test_config.json` and `test_data/`: Hermetic StatVar Processor test
  configuration, representative raw-format fixtures, scoped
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
cd statvar_imports/southkorea_statistics/demographics
```

## How to Run

### Step 1: Download raw CSVs from KOSIS

```bash
python3 download.py --output_dir=source_files --noenable_cloud_logging
```

Optional flags: `--end_year=<YYYY>` (`>= 1900`; must be `>= 2015` when
downloading both tables), `--chunk_years=<1..5>` (default
`4`), `--timeout_secs` (`>= 1`), `--max_retries` (`>= 1`),
`--retry_delay_secs` (`>= 0`), `--retry_backoff` (`>= 1`), and
`--enable_cloud_logging` (defaults to `True` for GCP runs; pass
`--noenable_cloud_logging` locally without GCP credentials). Run
`python3 download.py --help` to list all flags.

**Download-time validation & file handling (outside `stat_var_processor`):**
`download.py` does not modify, filter, or merge CSV contents. It validates each
response before atomically publishing all chunks for a table (rejecting empty
payloads, HTML soft-error pages, invalid UTF-8, malformed CSV quoting via
`strict=True`, unexpected header labels/depth, ragged rows, missing requested
years, and column/row counts below per-table truncation floors), and removes
superseded `<table_name>_<YYYY>_<YYYY>.csv` files only after all chunks for that
table succeed.

### Step 2: Process with StatVar Processor

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/population_census_*.csv' --pv_map=population_pvmap.csv --config_file=population_metadata.csv --places_resolved_csv=population_places_resolved_csv.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/population_census --output_counters=counters/population_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/population_density_*.csv' --pv_map=population_density_pvmap.csv --config_file=population_density_metadata.csv --places_resolved_csv=population_density_places_resolved_csv.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/population_density --output_counters=counters/population_density_counters.csv
```

## Validation and Refresh Notes

`validation_config.json` keeps the global defaults (including
`DELETED_RECORDS_PERCENT <= 0.1%`, empty import, missing refs, and lint checks)
and adds:

- `check_max_date_consistent` (`MAX_DATE_CONSISTENT`): all StatVars in each
  input share the same latest year.
- `check_max_date_freshness` (`SQL_VALIDATOR`): requires
  `COALESCE(TRY_CAST(MaxDate AS INTEGER), 0) >= current year - 1` from
  September onward and `>= current year - 2` during January–August (matching
  KOSIS's late-July / early-August annual release of year `Y-1`, and failing
  closed on `NULL` or non-integer `MaxDate` values).
- `check_non_negative_values` (`MIN_VALUE_CHECK`): verifies all values are
  `>= 0`.

**One-time migration note:** Correcting the 3 previously mis-mapped
`AdministrativeArea1` DCIDs (Gwangju `Q42069` -> `Q41283`, Daejeon `Q27267138`
-> `Q20921`, Jeju `Q42142` -> `Q41164`) moves `495` `2015`–`2025` observations
1-for-1 (`3.59%` of prior `input0` `13,785` obs in
`2026_12_27T00_32_53_804351_08_00`), requiring a one-time manual validation
approval on the first post-merge run.

## Testing

From the repository root (with `.env` activated):

```bash
./run_tests.sh -p statvar_imports/southkorea_statistics/
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/southkorea_statistics/demographics
```
