# Wikidata Unified Place & Population Refresh (`scripts/wikidata/`)

This directory implements the unified, dump-based Wikidata refresh pipeline for Data Commons. It replaces legacy google3/Hume-dependent refreshes with a self-contained, cache-aware multi-stage pipeline that runs on Cloud Batch or locally.

## Architecture & Stage Flow

```text
Stage 0  (extract/download_dump.py)       --> raw_dumps/<YYYYMMDD>/wikidata-<YYYYMMDD>-all.json.bz2
Stage 0b (extract/export_dc_baseline.py)  --> baselines/{existing_places.csv, non_wikidata_pop_baseline.csv}
Stage 1  (extract/extract_places.py)      --> snapshots/<YYYYMMDD>/places_snapshot_*.jsonl.gz + seen_qids.txt + audits
Stage 1b (extract/fetch_redirects.py)     --> snapshots/<YYYYMMDD>/redirects.csv
   │
   ├── Stage 2A (places/)
   │     ├── places/reconcile_places.py   --> places/<YYYYMMDD>/{reconciled_places.jsonl.gz, qid_to_dcid.csv, audits}
   │     └── places/emit_place_mcfs.py    --> output/{WikidataGeos, WikidataI18nNames, WikidataOtherIdGeos}/*.mcf
   │
   └── Stage 2B (population/)
         ├── population/process_population.py  --> pop_work/raw_population.csv + dropped_rows_audit.csv
         └── population/validate_anomalies.py  --> output/wikidata_population.csv + provenance_dynamic.mcf + audits
```

## Sub-folders

| Directory | Purpose | README |
| --- | --- | --- |
| `common/` | Shared config loading/hashing, GCS/local caching, SPARQL retry helper, counter CSV export, and Wikidata JSON parsers | [common/README.md](common/README.md) |
| `extract/` | Stages 0, 0b, 1, 1b (`WikidataExtract` import): raw dump caching, prod baseline export, parallel place/stat extraction, redirect lookup, and property list compiler | [extract/README.md](extract/README.md) |
| `places/` | Stage 2A (`WikidataPlaces` import): QID→DCID reconciliation, hierarchy cycle/root checks, and sharded place/i18n/external-ID MCF emission | [places/README.md](places/README.md) |
| `population/` | Stage 2B (`WikidataPopulation` import): P1082 filtering/deduplication, offline outlier/hierarchy/cross-source validation, optional undefined-place filtering, and dynamic provenance | [population/README.md](population/README.md) |

## GCS Directory Layout

All intermediate artifacts live under a shared `--gcs_base_path` (default prod: `gs://datcom-prod-imports/scripts/wikidata`; test: `gs://datcom-import-test/scripts/wikidata`; or any local directory for offline runs):

- `raw_dumps/<YYYYMMDD>/`: immutable `wikidata-<YYYYMMDD>-all.json.bz2` + `metadata.json` (`COMMITTED` marker).
- `baselines/`: `existing_places.csv`, `non_wikidata_pop_baseline.csv`, `baseline_counters.csv`.
- `snapshots/<YYYYMMDD>/`: sharded `places_snapshot_00..15.jsonl.gz`, `seen_qids.txt`, `resolved_subtypes.json`, `redirects.csv`, `missing_types_audit.csv`, `property_audit.csv`, `counters.csv`, `redirects_counters.csv`, `snapshot_meta.json`.
- `places/<YYYYMMDD>/`: `reconciled_places.jsonl.gz`, `qid_to_dcid.csv`, `collision_report.csv`, `hierarchy_audit.csv`, `counters.csv`, `reconcile_meta.json`.

## End-to-End Local Run Example

Run from the repository root (`data/`), with `PYTHONPATH=.` and a Python environment containing `absl-py`, `requests`, `tenacity`, `google-cloud-storage`, `google-cloud-bigquery`, and `psutil`:

```bash
export PYTHONPATH=.
BASE=/tmp/wikidata_run

# Stage 0: Download & verify latest immutable Wikidata dump (reuses cache if <6 days old)
python3 scripts/wikidata/extract/download_dump.py \
  --gcs_base_path="${BASE}" \
  --dump_max_age_days=6 \
  --num_workers=4 \
  --counters_csv="${BASE}/download_counters.csv"

# Stage 0b: Export prod existing places & non-Wikidata population baseline from BigQuery
python3 scripts/wikidata/extract/export_dc_baseline.py \
  --output_dir="${BASE}/baselines" \
  --gcs_base_path="${BASE}"

# Stage 1: Stream-extract all matching places & dated statements into sharded JSONL.gz
python3 scripts/wikidata/extract/extract_places.py \
  --gcs_base_path="${BASE}" \
  --existing_places_csv="${BASE}/baselines/existing_places.csv" \
  --place_types_json=scripts/wikidata/extract/place_types.json \
  --extract_properties_json=scripts/wikidata/extract/extract_properties.json \
  --output_local_dir="${BASE}/snapshot_out" \
  --num_workers=8

# Stage 1b: Resolve missing existing QIDs via Wikidata wbgetentities API
python3 scripts/wikidata/extract/fetch_redirects.py \
  --existing_places_csv="${BASE}/baselines/existing_places.csv" \
  --seen_qids_path="${BASE}/snapshot_out/seen_qids.txt" \
  --output_csv="${BASE}/snapshot_out/redirects.csv" \
  --gcs_base_path="${BASE}"

# Stage 2A (Part 1): Reconcile QID->DCID mappings & verify place hierarchy
python3 scripts/wikidata/places/reconcile_places.py \
  --snapshot_dir="${BASE}/snapshot_out" \
  --existing_places_csv="${BASE}/baselines/existing_places.csv" \
  --redirects_csv="${BASE}/snapshot_out/redirects.csv" \
  --place_types_json=scripts/wikidata/extract/place_types.json \
  --output_dir="${BASE}/reconcile_out"

# Stage 2A (Part 2): Emit sharded WikidataGeos, WikidataI18nNames, WikidataOtherIdGeos MCFs
python3 scripts/wikidata/places/emit_place_mcfs.py \
  --reconciled_places_jsonl_gz="${BASE}/reconcile_out/reconciled_places.jsonl.gz" \
  --extract_properties_json=scripts/wikidata/extract/extract_properties.json \
  --output_dir="${BASE}/places_out"

# Stage 2B (Part 1): Filter, normalize, and deduplicate P1082 population observations
python3 scripts/wikidata/population/process_population.py \
  --snapshot_dir="${BASE}/snapshot_out" \
  --qid_to_dcid_csv="${BASE}/reconcile_out/qid_to_dcid.csv" \
  --redirects_csv="${BASE}/snapshot_out/redirects.csv" \
  --output_dir="${BASE}/pop_work"

# Stage 2B (Part 2): Run offline outlier, parent-child, cross-source & undefined-place checks
python3 scripts/wikidata/population/validate_anomalies.py \
  --raw_population_csv="${BASE}/pop_work/raw_population.csv" \
  --reconciled_places_jsonl_gz="${BASE}/reconcile_out/reconciled_places.jsonl.gz" \
  --existing_places_csv="${BASE}/baselines/existing_places.csv" \
  --baseline_pop_csv="${BASE}/baselines/non_wikidata_pop_baseline.csv" \
  --output_dir="${BASE}/pop_out" \
  --skip_undefined_places=true
```

## Counters & Audit Artifacts

Every pipeline script uses `util/counters.py` (`Counters`) with `total` and `processed` counters so `processing_rate`, `process_elapsed_time`, and `process_remaining_time` are recorded and exported atomically via `gcs_cache.export_counters_csv()` (`file_util.file_write_csv_dict()`). All counter and audit CSVs are declared in each stage's `manifest.json` `source_files` so Cloud Batch preserves them in GCS.

## Running Unit Tests

```bash
PYTHONPATH=. python3 -m unittest discover -v -s scripts/wikidata -p '*_test.py'
```
