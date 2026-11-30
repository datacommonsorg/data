# Dartmouth Atlas Medicare (`Dartmouth_Atlas_Medicare`)

Automated Data Commons import (`b/579416962`) for Medicare enrollee counts,
price-adjusted reimbursements per enrollee, Medicare Part A/B enrollees, and
diabetic enrollee counts from the
[Dartmouth Atlas of Health Care](https://data.dartmouthatlas.org/).

## 1. Overview & Coverage

- **Import Name**: `Dartmouth_Atlas_Medicare`
- **Source Portal**: <https://data.dartmouthatlas.org/>
- **Provenance DCID**: `dc/base/Dartmouth_Atlas_Medicare`
- **Processing Method**: `dcid:StatVarProcessor`
- **Release Frequency / Refresh Schedule**: Weekly check (`0 5 * * 1`, `P1Y`
  annual observations)
- **Active StatVars (`10` total — 100% parity with live KG)**:
  - `Count_MedicareEnrollee` (`1999–2019+`)
  - `dc/rn90czcrqcv06` (*Mean Price Of Medicare Enrollee*, Total
    `priceAgeSexRace`, `2003–2019+`)
  - `Count_MedicareEnrollee_MedicareA`,
    `Count_MedicareEnrollee_MedicareA_Black`,
    `Count_MedicareEnrollee_MedicareA_NonBlack` (`2007–2014` historical)
  - `Count_MedicareEnrollee_MedicareB`,
    `Count_MedicareEnrollee_MedicareB_Black`,
    `Count_MedicareEnrollee_MedicareB_NonBlack` (`2007–2019+`)
  - `Count_MedicareEnrollee_ConditionDiabetic_Black`,
    `Count_MedicareEnrollee_ConditionDiabetic_NonBlack` (`2007–2019+`)
- **Geographic Levels**: Country (`country/USA`), States (`geoId/XX`), Counties
  (`geoId/XXXXX`, including retired Alaska/SD county FIPS preserved in
  historical data), and `2,964` 7-digit HSA Cities/Towns/Villages/Neighborhoods
  (`1999–2017+` `Count_MedicareEnrollee`).
- **Temporal Granularity**: Annual (`observationPeriod: P1Y`).

## 2. Datasets & Architecture

This import uses a three-stage `stat_var_processor.py` pipeline combining raw
Dartmouth Atlas longitudinal ZIP archives and HSA mortality workbooks
(`2003–2019+`) with a consolidated historical baseline (`1999–2016`) staged in
GCS:

1. **Stage 1 — Raw Download & Staging (`download.py`)**:
   - Scrapes the official `/medicare-reimbursements/`, `/primary-care/`, and
     `/mortality/` portal pages (falling back to `SOURCE_ARCHIVES` with a
     warning on HTML/network errors) to automatically discover newly published
     longitudinal archives or `2020+` annual tables, logging HTTP status codes
     and redirect URLs on every request.
   - Downloads raw archives unchanged into `input_files/raw/`:
     - `downloads/research_files/county_stdprices_2003_2010.csv.zip`
     - `downloads/research_files/county_stdprices_ffs.csv.zip`
     - `downloads/research_files/state_stdprices_2003_2010.csv.zip`
     - `downloads/research_files/state_stdprices_ffs.csv.zip`
     - `downloads/research_files/county_hedis_6575ffs.csv.zip`
     - `downloads/research_files/state_hedis_6575ffs.csv.zip`
     - `downloads/tables/hsa_mortality_dead6599ffs_2016.xlsx` and `2017.xlsx`
       (*Note*: State mortality tables report all-Medicare vs. FFS, and HRR
       mortality tables report multi-county referral regions ~2x–10x larger than
       the 7-digit HSA city series stored in `1999–2015`, so both are excluded.)
   - Unpacks `.csv.zip` files (skipping `__MACOSX/` entries, stripping BOM,
     lowercasing headers) and converts `.xlsx` data sheets (skipping note sheets
     and banner/footer lines, normalizing Excel float-encoded year/place IDs)
     into chronological raw CSVs under `input_files/staged/<group>/`
     (`county_stdprices`, `state_stdprices`, `county_hedis`, `state_hedis`,
     `hsa_mortality`), enforcing per-archive schema-presence checks to catch
     upstream drift.
2. **Stage 2 — Schema, Place & Value Transformation (`stat_var_processor.py`)**:
   - Runs five modular `stat_var_processor.py` passes directly over the raw
     staged source columns, using reusable PVMaps (`dartmouth_common_pvmap.csv`,
     `dartmouth_stdprices_pvmap.csv`, `dartmouth_hedis_pvmap.csv`,
     `dartmouth_hsa_pvmap.csv`, `dartmouth_race_pvmap.csv`,
     `dartmouth_county_places_pvmap.csv`, `dartmouth_state_places_pvmap.csv`,
     `dartmouth_state_header_pvmap.csv`, `dartmouth_hsa_places_pvmap.csv`),
     shared config (`dartmouth_atlas_medicare_metadata.csv`), and
     `dartmouth_statvar_remap.csv`:
     - Event & race filtering (`stdprice_total`, `ptbjune_amcare2`, `diab_hgb`
       excluding `diab_hgb` + `Overall`).
     - Place resolution: CMS/SSA state codes (`01`–`53`) -> Census FIPS
       (`geoId/01`–`geoId/56`), national codes (`99`/`99999`) -> `country/USA`,
       5-digit US state+territory county FIPS validation (dropping non-FIPS
       dummy codes such as `31728`, `31745`, `33929`, `99003`, `999999`), and
       `2,962` HSA codes -> `2,964` 7-digit DCIDs (including multi-DCID fanout
       via `multi_value_properties: observationAbout`).
     - Value normalization & suppression filtering (commas, `$` currency signs,
       `NaN`/`suppressed`/`.`, and negative suppression codes `-88888`/`-99999`
       per `b/152544134`).
     - Chronological duplicate resolution (`aggregate_duplicate_svobs=last`) and
       SVP-generated `.tmcf` (`output_files/dartmouth_county_stdprices.tmcf`).
3. **Stage 3 — Historical Baseline Merge & Deduplication (`reconcile_historical.py`)**:
   - Copies the consolidated `1999–2016` historical CSV from GCS
     (`gs://unresolved_mcf/dartmouth_atlas_medicare/historical/dartmouth_atlas_medicare_historical_1999_2016.csv`,
     built once via `consolidate_historical.py` from the 6 active resolved CNS
     `stat_pop/` tables in `cl/954587569`, `b/527799466`) into `output_files/`.
   - Prunes truncated `< $1,000` sub-service `dc/rn90czcrqcv06` slices (where
     comma-quoted `>= $1,000` Total values were dropped during `cl/954587569`,
     including the `5` counties in `2010` omitted from upstream
     `county_stdprices_2003_2010.csv.zip`: `geoId/02105`, `02198`, `02275`,
     `08014`, `51678`) and `2003–2009` 20%-sample 5-digit county
     `Count_MedicareEnrollee` rows superseded by live unified 100% counts (while
     preserving retired Alaska/SD county FIPS such as `geoId/02201`, `02270`,
     `46113` and `1999–2015` 7-digit HSA series).
   - Deduplicates cross-file overlaps across the 5 SVP CSVs (`state_*` takes
     precedence over `county_*` for `country/USA`) and against retained
     historical keys so every `(observationDate, observationAbout,
     variableMeasured)` key appears once across `output_files/*.csv`.

## 3. Directory Layout

- `download.py`: Discovers and downloads raw Dartmouth Atlas ZIP/XLSX archives
  (with HTTP status and redirect logging), unpacks/converts raw tables into
  `input_files/staged/<group>/`, and verifies expected source schema presence.
- `reconcile_historical.py`: Copies and prunes the `1999–2016` historical
  baseline CSV from GCS and deduplicates the five SVP output CSVs in place.
- `consolidate_historical.py`: One-time consolidation script reading the 6
  active CNS `stat_pop/` resolved MCF tables into
  `dartmouth_atlas_medicare_historical_1999_2016.csv` and baseline `.mcf`.
- `dartmouth_common_pvmap.csv`, `dartmouth_stdprices_pvmap.csv`,
  `dartmouth_hedis_pvmap.csv`, `dartmouth_hsa_pvmap.csv`,
  `dartmouth_race_pvmap.csv`: Modular schema and value PVMaps for
  `stat_var_processor.py`.
- `dartmouth_county_places_pvmap.csv`, `dartmouth_state_places_pvmap.csv`,
  `dartmouth_state_header_pvmap.csv`, `dartmouth_hsa_places_pvmap.csv`:
  Separate place-mapping PVMaps covering counties, CMS/SSA states,
  `country/USA`, and all `2,964` 7-digit HSA places.
- `dartmouth_atlas_medicare_metadata.csv`: Shared `stat_var_processor.py`
  configuration (`header_rows=1`, `mapped_rows=1`,
  `multi_value_properties` with `observationAbout`,
  `aggregate_duplicate_svobs=last`, `output_columns`).
- `dartmouth_statvar_remap.csv`: Maps generated StatVar DCIDs (`key,dcid`) to
  existing KG DCIDs (`dc/rn90czcrqcv06` and `DAD_Black`/`DAD_NonBlack` remaps).
- `manifest.json`: Import automation specification (`scripts`, SVP-generated
  `output_files/dartmouth_county_stdprices.tmcf` + all 6 output CSVs in
  `import_inputs`, `source_files`, `validation_config_file`).
- `validation_config.json`: SQL and range validation rules across all 10
  StatVars (including `MinPrice >= 750` on `dc/rn90czcrqcv06`).
- `download_test.py` & `test_data/`: Hermetic unit tests (for `download.py`,
  `reconcile_historical.py`, `consolidate_historical.py`, and config/fixture
  invariants) and raw-source `stat_var_processor.py` sample fixture pairs
  covering all 4 place types (`country/USA`, states, counties, 7-digit HSAs).

## 4. One-Time Historical Staging (Prerequisites)

Run once from `statvar_imports/dartmouth_atlas_medicare/` on a gLinux machine
with valid `gcert` credentials:

```bash
# 1. Consolidate the 6 active CNS tables (1999-2016)
python3 consolidate_historical.py \
  --cns_dir=/cns/jv-d/home/datcom/v3_resolved_mcf/dartmouth_atlas/stat_pop \
  --output_dir=historical

# 2. Upload consolidated historical CSV to GCS for automated runs
gcloud storage cp \
  historical/dartmouth_atlas_medicare_historical_1999_2016.csv \
  gs://unresolved_mcf/dartmouth_atlas_medicare/historical/

# 3. (Optional) Stage deduplicated baseline MCF in datcom-import-test for differ
gcloud storage cp \
  historical/dartmouth_atlas_medicare_historical_1999_2016.mcf \
  gs://datcom-import-test/statvar_imports/dartmouth_atlas_medicare/Dartmouth_Atlas_Medicare/2026_07_21_prod_baseline/input0/genmcf/
printf "%s" "2026_07_21_prod_baseline" | gcloud storage cp - \
  gs://datcom-import-test/statvar_imports/dartmouth_atlas_medicare/Dartmouth_Atlas_Medicare/latest_version.txt
```

## 5. Running Locally & Testing

From the repository root (`data/`):

```bash
# 1. Run unit tests
./run_tests.sh -p statvar_imports/dartmouth_atlas_medicare

# 2. Stage raw upstream archives
cd statvar_imports/dartmouth_atlas_medicare
python3 download.py --output_dir=input_files

# 3. Run the five stat_var_processor.py passes (see manifest.json for exact flags)
python3 ../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/staged/county_stdprices/*.csv \
  --pv_map=dartmouth_common_pvmap.csv,dartmouth_stdprices_pvmap.csv,dartmouth_county_places_pvmap.csv \
  --config_file=dartmouth_atlas_medicare_metadata.csv \
  --statvar_dcid_remap_csv=dartmouth_statvar_remap.csv \
  --output_path=output_files/dartmouth_county_stdprices \
  --output_counters=counters/dartmouth_county_stdprices_counters.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf
# ... repeat for state_stdprices, county_hedis, state_hedis, hsa_mortality ...

# 4. Copy/prune historical baseline and deduplicate SVP outputs
python3 reconcile_historical.py --output_dir=output_files
```

*(For local runs without GCS access to `gs://unresolved_mcf`, pass
`--historical_gcs_dir=historical` to `reconcile_historical.py` and omit
`--existing_statvar_mcf` from `stat_var_processor.py`.)*

## 6. Post-PR Piper Cutover Checklist

After PR merge and the first successful production run under
`gs://datcom-prod-imports/statvar_imports/dartmouth_atlas_medicare/Dartmouth_Atlas_Medicare/`
(confirming `latest_version.txt` and `import_metadata_mcf.mcf` exist in prod
GCS), sync and submit the google3 CL (`cl/1027945141`) updating:

- `//depot/google3/datacommons/import/mcf/manifest/us_stats/Dartmouth_Atlas_Medicare.textproto`
  (`end_date_in_kg: "2019"`, `provenance_url` / `data_download_url: "https://data.dartmouthatlas.org/"`,
  `import_groups` / `automated_mcf_generation_by: "auto1w"`,
  `mapping_path: "/cns/jv-d/home/datcom/v3_mcf/dartmouth_atlas_medicare/latest/dartmouth_county_stdprices.tmcf"`,
  `csv_path: "/cns/jv-d/home/datcom/v3_mcf/dartmouth_atlas_medicare/latest/*.csv"`,
  and `/bigstore/datcom-prod-imports/...` paths)
- `//depot/google3/datacommons/import/mcf/resolved_mcf/import/Dartmouth_Atlas_Medicare.mcf`
  (remove `lastDataRefreshDate`, keep `processingMethod: dcid:StatVarProcessor`,
  and set `url` / `sourceDataUrl` / `license: "https://data.dartmouthatlas.org/"`,
  `automaticRefreshType: dcid:GCPCloudRunAutomaticRefresh`,
  `automaticRefreshSchedule: "0 5 * * 1"`, and `sourceReleaseFrequency: "P1Y"`)
- `//depot/google3/datacommons/import/mcf/encode_mcfs.textproto`
  (`provenance_url: "https://data.dartmouthatlas.org/"` and
  `mcf_url: "/cns/jv-d/home/datcom/v3_resolved_mcf/dartmouth_atlas_medicare/latest/nodes.mcf@2"`)
- `//depot/google3/datacommons/import/mcf/manifest/import_groups_test.cc`
  (sync to HEAD before submit so no unrelated manifest counts are reverted)
