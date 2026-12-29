# Stage 0 / 0b / 1 / 1b: Wikidata Extract (`scripts/wikidata/extract/`)

Manifest import: `WikidataExtract` (scheduled weekly Sunday 00:00 UTC in `manifest.json`). Downloads and verifies the latest immutable Wikidata JSON `.bz2` dump, exports Data Commons BigQuery baselines, stream-extracts all matching places and dated statements into a sharded snapshot, and resolves redirected QIDs.

## Files

| File | Description |
| --- | --- |
| `download_dump.py` | **Stage 0**: Discovers newest dated `wikidata-YYYYMMDD-all.json.bz2` on Wikimedia, verifies published `wikidata-YYYYMMDD-sha1sums.txt` (fails closed if missing), streams single- or multi-worker (`--num_workers`) with mirror verification, ETag/Range resume, and SHA1 verification into `raw_dumps/<YYYYMMDD>/`. Skips download if a fresh (`--dump_max_age_days=6`) or ETag-matching cached dump exists. Writes `download_counters.csv`. |
| `export_dc_baseline.py` | **Stage 0b**: Exports `existing_places.csv` (DCID, QID, `typeOf`, `name`, `containedInPlace`) and `non_wikidata_pop_baseline.csv` (latest non-Wikidata `Count_Person` per place) from prod Spanner-mirrored BigQuery (`datcom-store.spanner_dc_graph_prod_DEFAULT`), or copies local overrides. Writes `baselines/baseline_counters.csv`. |
| `extract_places.py` | **Stage 1**: Fetches `P279*` subclass closure from `query-next.wikidata.org`, streams the `.bz2` dump (using `lbzip2`/`pbzip2` when available for both local and `gs://` paths, else Python `bz2`) across `ProcessPoolExecutor` workers, matches existing DC QIDs or allowed place subtypes, keeps all configured properties and dated qualifiers losslessly, emits sharded `places_snapshot_00..15.jsonl.gz`, `seen_qids.txt`, `missing_types_audit.csv`, 4-signal stratified `property_audit.csv`, and `counters.csv`. |
| `fetch_redirects.py` | **Stage 1b**: Queries Wikidata `wbgetentities` API (batches of 50 with bounded exponential backoff, `Retry-After` handling, and incremental `.tmp` checkpoint resume) for existing DC QIDs not seen in `seen_qids.txt`, writing `redirects.csv` and `redirects_counters.csv`. |
| `compile_property_list.py` | Maintenance utility that compiles `extract_properties.json` from core place/geo properties, canonical external IDs, `curated_ids.csv`, and optional live Wikidata SPARQL discovery (`--query_sparql`). |
| `place_types.json` | Allowlisted Wikidata base place types (`base_types`) and excluded types (`excluded_types`, e.g., fictional/historical). |
| `extract_properties.json` | Compiled allowlist/denylist of Wikidata properties (`core_properties`, `external_id_properties`, `stat_properties`, `rejected_properties`). |
| `manifest.json` | Cloud Batch import manifest for `WikidataExtract` (runs Stages 0 → 0b → 1 → 1b and saves counter CSVs in `source_files`). |
| `extract_test.py` | Unit tests for download/SHA1/mirrors, baseline export, parallel extraction, stratified audits, redirect fetching, and property compilation. |

## Commands

Run from repository root (`data/`) with `PYTHONPATH=.`:

### Stage 0 — Download Raw Dump
```bash
PYTHONPATH=. python3 scripts/wikidata/extract/download_dump.py \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --dump_max_age_days=6 \
  --num_workers=4 \
  --part_size_mb=256 \
  --counters_csv=download_counters.csv
```
Key optional flags: `--force_download=true`, `--parts_staging_dir=/path/to/disk`, `--max_bytes=<N>` (for partial-dump benchmarks).

### Stage 0b — Export Prod Baselines
```bash
PYTHONPATH=. python3 scripts/wikidata/extract/export_dc_baseline.py \
  --output_dir=baselines \
  --bq_project=datcom-store \
  --bq_dataset=spanner_dc_graph_prod_DEFAULT \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata
```
Key optional flags: `--existing_places_csv=/local/path`, `--baseline_pop_csv=/local/path` (bypass BigQuery).

### Stage 1 — Extract Places & Multi-Date Statements
```bash
PYTHONPATH=. python3 scripts/wikidata/extract/extract_places.py \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --existing_places_csv=baselines/existing_places.csv \
  --place_types_json=scripts/wikidata/extract/place_types.json \
  --extract_properties_json=scripts/wikidata/extract/extract_properties.json \
  --output_local_dir=snapshot_out \
  --num_shards=16 \
  --num_workers=8
```
Key optional flags: `--dump_path=/local/wikidata-YYYYMMDD-all.json.bz2`, `--dump_version=YYYYMMDD`, `--resolved_subtypes_json=/local/resolved_subtypes.json`, `--force_extract=true`, `--allow_truncated_bz2=true`.

### Stage 1b — Fetch Missing QID Redirects
```bash
PYTHONPATH=. python3 scripts/wikidata/extract/fetch_redirects.py \
  --existing_places_csv=baselines/existing_places.csv \
  --seen_qids_path=snapshot_out/seen_qids.txt \
  --output_csv=snapshot_out/redirects.csv \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata
```
Key optional flags: `--sleep_sec=0.5`, `--force_refresh=true`.

### Regenerate `extract_properties.json` (Maintenance)
```bash
PYTHONPATH=. python3 scripts/wikidata/extract/compile_property_list.py \
  --curated_ids_csv=/path/to/curated_ids.csv \
  --output_json=scripts/wikidata/extract/extract_properties.json \
  --candidates_csv=/tmp/candidate_properties.csv \
  --query_sparql=true
```

### Run Unit Tests
```bash
PYTHONPATH=. python3 -m unittest -v scripts/wikidata/extract/extract_test.py
```
