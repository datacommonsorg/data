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

# SouthKorea_Health Import

Annual vital statistics (live births, deaths, marriages, and divorces) and
notifiable infectious disease case counts by age and sex for South Korea. Vital
statistics cover `country/KOR`, all 17 `AdministrativeArea1`
provinces/metropolitan cities, mapped `AdministrativeArea2`
cities/counties/districts, and retained level-3 `eup/myeon/dong` divisions under
Seoul, Busan, Daegu, and Incheon; infectious disease counts cover `country/KOR`.

## Source, License, and Coverage

- **Publishers:**
  - Ministry of Data and Statistics (formerly Statistics Korea / KOSTAT,
    `orgId=101`), *Vital Statistics*.
  - Korea Disease Control and Prevention Agency (KDCA, `orgId=177`),
    *Notifiable Infectious Disease Statistics*.
  - Both distributed via the
    [Korean Statistical Information Service (KOSIS)](https://kosis.kr/eng/statisticsList/statisticsListIndex.do).
- **License:** [Public Data Act (Republic of Korea)](https://kosis.kr/eng/aboutKosis/policyPublicData.do)
  (`dcid:PublicDomain`).
- **Release frequency:** Annual (`P1Y`; year `Y-1` is typically published in
  July for `DT_117052_A003` and September for `DT_1B8000K`).
- **Autorefresh type:** Fully automated (`dcid:GCPCloudRunAutomaticRefresh`),
  scheduled weekly on Wednesday at `09:00 UTC` (`0 9 * * 3`) in `manifest.json`.
  No API key or credentials are required.

| Dataset | KOSIS Table ID | `orgId` / View | Years | Export Options | Output Prefix |
|---|---|---|---|---|---|
| Vital Statistics | [`DT_1B8000K`](https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1B8000K&vw_cd=MT_ETITLE&list_id=A2_6&language=en&conn_path=MT_ETITLE) | `101` / `MT_ETITLE` | 2004+ | L1+L2 nationwide + L3 prefixes `11`/`21`/`22`/`23`, `C=0` (Total), `dataOpt=cden`, `rowAxis=A,C,TIME`, `colAxis=ITEM`, batches of `400` | `output/health` |
| Infectious Diseases (legacy archive) | [`DT_117N_A00406`](https://kosis.kr/statHtml/statHtml.do?orgId=177&tblId=DT_117N_A00406&vw_cd=MT_ETITLE&list_id=F_24&language=en&conn_path=MT_ETITLE) | `177` / `MT_ETITLE` | 2010–2019 (`fixed_end_year=2019`) | Legacy Groups 1–4, English view, `rowAxis=15117ac0006,TIME`, `colAxis=1511713101268215C,A001` | `output/diseasereport` |
| Infectious Diseases (KDCA successor) | [`DT_117052_A003`](https://kosis.kr/statHtml/statHtml.do?orgId=177&tblId=DT_117052_A003&vw_cd=MT_ZTITLE&list_id=F_24&conn_path=MT_ZTITLE) | `177` / `MT_ZTITLE` | 2020+ | Classes 1–3, Korean-only view (`language=ko`), `rowAxis=A,TIME`, `colAxis=B,C` | `output/diseasereport` |

`download.py` preserves existing Knowledge Graph start years (`2004` for vital
statistics, `2010` for infectious diseases), caps archived `DT_117N_A00406` at
`2019`, and dynamically discovers the latest published annual year for
`DT_1B8000K` and `DT_117052_A003` (no hardcoded end year).

## Important Files

- `download.py`: Credential-free KOSIS downloader delegating the shared
  `requests.Session` export workflow to `../kosis_download.py`. Writes raw,
  unmodified UTF-8 CSV exports in `<= 5`-year chunks (default 5 years) to:
  - `source_files/health_<start>_<end>_p<NN>.csv` (batched at `400` divisions
    per request to stay below KOSIS per-export cell and request-size limits)
  - `source_files/diseasereport_legacy_<start>_<end>.csv`
  - `source_files/diseasereport_kdca_<start>_<end>.csv`
- `download_test.py` and `../kosis_download_test.py`: Unit tests for the health
  table specs and shared KOSIS downloader.
- `health_pvmap.csv` and `diseasereport_pvmap.csv`: StatVar Processor PV maps.
  No separate preprocessing script is used:
  - `health_pvmap.csv` extracts the leading KOSIS administrative code into
    `kosis_<code>` via `#Regex`, extracts the 4-digit year dynamically from
    `TIME Period` (`^Y(?P<observationDate>[0-9]{4}) (?P=observationDate)$`, with
    no hardcoded future-year cutoff), and maps `T10`–`T50` (ignoring
    `T30 Natural increase`, and keeping `T40 Marriages(cases)` /
    `T50 Divorces(cases)` mapped to `Count_Person_Married` /
    `Count_Person_Divorced` to preserve existing facets).
  - `diseasereport_pvmap.csv` maps both English (`DT_117N_A00406`) and Korean
    (`DT_117052_A003`) headers, age bands, sex labels, and diseases in one pass
    into existing Knowledge Graph StatVars (`0` new StatVars), extracting the
    4-digit year dynamically from `Period` and `시점` via `#Regex`
    (`^(?P<observationDate>[0-9]{4})$`, with no hardcoded future-year cutoff).
    Korean total labels `계` and `총계` set `measuredProperty,count` rather than
    repeating `populationType,MedicalConditionIncident`. It ignores
    `Sub Summary`, `소계`, the `미상` (unknown age) bucket, `12` post-2020
    KDCA diseases, and the `2020+` Korean VRSA and SFTS rows (`14` `#ignore`
    disease entries total, deferred pending schema additions; see below). It
    applies `#Filter,"Allow=medicalCondition != 'HepatitisB'"` on the English
    `Male` column (where `Hepatitis B (HBsAg positive maternity)` is the sole
    row setting `medicalCondition=HepatitisB`, and `medicalCondition` is
    required on every emitted observation) to drop the `45` all-zero
    biologically invalid `Male` cells (`2011`–`2015`) without relying on a
    missing `gender` variable on `Total`-sex cells.
- `health_places_resolved_csv.csv`: Admin-code-keyed (`kosis_<code>`) place map
  (`962` codes -> `897` unique DCIDs):
  - `country/KOR` and all 17 `AdministrativeArea1` entities (including canonical
    Gwangju `wikidataId/Q41283`, Daejeon `wikidataId/Q20921`, Jeju
    `wikidataId/Q41164`, and Sejong `wikidataId/Q20929`).
  - All 29 disambiguated districts sharing the 6 duplicate names (`Jung-gu`,
    `Gangseo-gu`, `Seo-gu`, `Dong-gu`, `Nam-gu`, `Buk-gu`), plus non-overlapping
    `Gunwi-gun` (`37310` pre-2023, `22520` 2023+ -> `wikidataId/Q50215`) and
    Incheon's renamed `Nam-gu` / `Michuhol-gu` (`23030` pre-2018, `23090` 2018+
    -> `wikidataId/Q50365`).
  - Retained level-3 `eup/myeon/dong` divisions under prefixes `11` (Seoul),
    `21` (Busan), `22` (Daegu), and `23` (Incheon), including 2024–2025
    successor codes (`11160751` Gayang 1-dong, `11160761` Banghwa 3-dong),
    middle-dot labels (`11010630` Jongno 5·(o·yuk)-ga-dong -> `Q79979`,
    `22060590` Suseong 2·3(i·sam)-ga-dong -> `Q25711921`), and KG-verified
    disambiguation for the 11 overlapping-year same-name `-dong`s:
    - `Bon-dong`: `11200580` (Seoul Dongjak, 2004–2007) -> `wikidataId/Q4940915`;
      `22070710` (Daegu Dalseo, 2004+) -> `wikidataId/Q16181887`.
    - `Daesin-dong`: `22010620` (Daegu Jung, 2004+) -> `wikidataId/Q12591604`
      (replacing wrong-city Gimcheon `wikidataId/Q16167023`); `11130570` (Seoul)
      left unmapped.
    - `Dowon-dong` (`22070680` -> `Q16180794`), `Sindang-dong` (`22070610` ->
      `Q16182148`), `Sinsa-dong` (`11210680` -> `Q12604309`),
      `Seongnae 1/2/3-dong` (`11250650`/`60`/`70` -> `Q26216882`/`5`/`9`), and
      `Hongje 2(i)-dong` (`11130650` -> `Q26197335`) mapped to their matching
      parent city/district, with the colliding sibling code left unmapped.
    - `Jungang-dong` (prior `Q16182779` is in Gwangju) and `Songjeong-dong`
      (prior `Q16179124` is in Gangneung), both with `0` prior observations,
      left unmapped.
- `health_metadata.csv` and `diseasereport_metadata.csv`: StatVar Processor
  configs (`health_metadata.csv` sets `mapped_columns,3` and
  `place_resolver_local_only,True` so unmapped synthetic `kosis_<code>` keys are
  never sent to external APIs and the CSV is never rewritten in place;
  `diseasereport_metadata.csv` sets `header_rows,2`, `mapped_rows,2`,
  `mapped_columns,3`, empty `word_delimiter,` (so filenames on deep paths cannot
  substring-match PV map keys as file-level PVs), and
  `required_statvar_properties,"measuredProperty,populationType,medicalCondition"`
  so any newly added unmapped KDCA disease row cannot silently emit a
  disease-less `Count_MedicalConditionIncident` StatVar).
- `manifest.json`: Automated import specification (`input0` `health`, `input1`
  `diseasereport`).
- `provenance.mcf`: Provenance metadata node (`dc/base/SouthKorea_Health`).
- `validation_config.json`: Import-specific freshness and non-negative value
  validation rules (merged with `tools/import_validation/validation_config.json`).
- `statvar_test_config.json` and `test_data/`: Hermetic StatVar Processor test
  configuration, representative raw-format fixtures (including scoped
  `existing_stat_vars.mcf` covering both vital-statistics and disease-report
  StatVars so DCIDs such as `Count_Death` resolve identically to production),
  and `.csv`, `.tmcf`, and `*_stat_vars.mcf` golden outputs.

## Deferred Schema and Place-Mapping Follow-Ups

- **12 post-2020 KDCA diseases (12 `#ignore` entries in
  `diseasereport_pvmap.csv` covering 13 distinct class-and-disease rows in
  `DT_117052_A003` across 2020–2025, since `엠폭스` appears in both Class 2 and
  Class 3):** `에볼라바이러스병`, `마버그열`,
  `라싸열`, `크리미안콩고출혈열`, `남아메리카출혈열`, `리프트밸리열`,
  `니파바이러스 감염증`, `E형간염`, `코로나바이러스감염증-19`, `엠폭스`,
  `매독(3기)`, and `매독(조기잠복)` are deferred pending separate schema
  enum/StatVar additions.
- **VRSA and SFTS enum alignment (`2020+` rows `#ignore`d):** The `2020+`
  Korean rows `반코마이신내성황색포도알균(VRSA) 감염증` and
  `중증열성혈소판감소증후군` are marked `#ignore` in `diseasereport_pvmap.csv`
  so new VRSA and SFTS counts are not published under
  `VancomycinIntermediateStaphylococcusAureus` (VISA) or `Thrombocytopenia`.
  Legacy `2010`–`2019` English rows (`VRSA infection` and
  `Severe Fever with Thrombocytopenia Syndrome`) keep their pre-existing
  mappings to avoid deleting historical observations or deprecating existing
  StatVars; mapping VRSA to `VancomycinResistantStaphylococcusAureus` and SFTS
  to a dedicated SFTS enum (and StatVars) is deferred to a separate schema
  change.
- **3 pre-existing different-name same-DCID level-3 conflicts** (left unchanged;
  cause `96` dropped `error-mismatched-svobs` rows and drop the 4 existing
  StatVars from `output/health_stat_vars.mcf`, which is safely skipped by the
  `output/health_*.mcf` wildcard): `wikidataId/Q16170621` (`21110550`
  Geumsa-dong / `21110710` Geumseong-dong), `wikidataId/Q26213029` (`11190510`
  Yeongdeungpo 1-dong / `11190610` Yangpyeong 1-dong), and `wikidataId/Q2647706`
  (`11230780` Cheongdam-dong / `21120570` Cheonga-dong).
- **2020–2023 syphilis gap (`81` `StatsCheck_Data_Holes` warnings):** Primary,
  secondary, and congenital syphilis (`3 × 27` StatVars) are absent from
  `DT_117052_A003` during `2020`–`2023` (sentinel surveillance) and resume in
  `2024`–`2025` as mandatory Class 3 diseases.

## Prerequisites and Working Directory

From the repository root, install dependencies and activate the virtual
environment:

```bash
./run_tests.sh -r
source .env/bin/activate
```

Run the download and processing commands below from this import directory:

```bash
cd statvar_imports/southkorea_statistics/health
```

## How to Run

### Step 1: Download raw CSVs from KOSIS

```bash
python3 download.py --output_dir=source_files --noenable_cloud_logging
```

Optional flags: `--end_year=<YYYY>` (`>= 1900`; must also be `>= 2020` when
downloading all three tables because `DT_117052_A003` starts in `2020`),
`--chunk_years=<1..5>` (default `5`), `--timeout_secs` (`>= 1`),
`--max_retries` (`>= 1`), `--retry_delay_secs` (`>= 0`), `--retry_backoff`
(`>= 1`), and `--enable_cloud_logging` (defaults to `True` for GCP runs; pass
`--noenable_cloud_logging` locally without GCP credentials). Run
`python3 download.py --help` to list all flags.

**Download-time validation & file handling (outside `stat_var_processor`):**
`download.py` does not modify, filter, or merge CSV contents. It validates each
response before atomically publishing all chunks for a table (rejecting empty
payloads, HTML soft-error pages, invalid UTF-8, malformed CSV quoting via
`strict=True`, unexpected header labels/depth, ragged rows, missing requested
years, and column/row counts below per-table truncation floors, including a
combined-batch floor of `1,200` rows/year on `DT_1B8000K`), and removes
superseded `<table_name>_<YYYY>_<YYYY>[_p<NN>].csv` files only after all chunks
for that table succeed.

### Step 2: Process with StatVar Processor

```bash
python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/health_*.csv' --pv_map=health_pvmap.csv --config_file=health_metadata.csv --places_resolved_csv=health_places_resolved_csv.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/health --output_counters=counters/health_counters.csv

python3 ../../../tools/statvar_importer/stat_var_processor.py --input_data='source_files/diseasereport_*.csv' --pv_map=diseasereport_pvmap.csv --config_file=diseasereport_metadata.csv --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf --output_path=output/diseasereport --output_counters=counters/diseasereport_counters.csv
```

## Validation and Refresh Notes

`validation_config.json` keeps the global defaults (including
`DELETED_RECORDS_PERCENT <= 0.1%`, empty import, missing refs, and lint checks)
and adds:

- `check_active_statvars_freshness` (`SQL_VALIDATOR`): requires active vital
  statistics and all `56` active KDCA disease series (`1,512` StatVars) to
  have `COALESCE(TRY_CAST(MaxDate AS INTEGER), 0) >= current year - 1` from
  November onward and `>= current year - 2` during January–October (matching
  the July KDCA and late-September vital-statistics releases of year `Y-1` with
  a buffer past late September, and failing closed on `NULL` or non-integer
  `MaxDate` values), while legacy-only
  `DT_117N_A00406` diseases and the two deferred `2020+` series retain their
  last published legacy year (`2010` for Babesiosis, Cryptosporidiosis,
  Leishmaniasis, Schistosomiasis; `2015` for Hepatitis B maternity and
  perinatal; `2019` for AIDS, Tuberculosis, Viral Hemorrhagic Fever, legacy
  `VancomycinIntermediateStaphylococcusAureus`, and legacy `Thrombocytopenia`).
  A blanket `MAX_DATE_CONSISTENT` rule is intentionally omitted because of those
  archived and deferred series.
- `check_non_negative_counts` (`MIN_VALUE_CHECK`): verifies all counts are
  `>= 0`.

**One-time migration note:** Against production version
`2026_12_23T01_03_44_696225_08_00`, the first post-merge run requires a one-time
manual validation approval on both inputs (with zero valid data loss):

- `input0` (`health`): `133` deletions (`0.21%` of `64,646` obs) — exact 1-for-1
  migrations off wrong-city DCIDs (`67` `Daesin-dong` `Q16167023` -> `Q12591604`
  and `66` `2008`–`2024` `Bon-dong` `Q4940915` -> `Q16181887`).
- `input1` (`diseasereport`): `79` deletions (`1.42%` of `5,573` obs) — all
  `value = 0` (`54` disease-less age-only rows from legacy hyphen-stripping,
  `20` `Count_PregnantWoman_*Male_ConditionHepatitisB` rows, and `5`
  `Count_MedicalConditionIncident_Male_ConditionHepatitisB` rows from the
  maternity `Male` filter).

## Testing

From the repository root (with `.env` activated):

```bash
./run_tests.sh -p statvar_imports/southkorea_statistics/
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/southkorea_statistics/health
```
