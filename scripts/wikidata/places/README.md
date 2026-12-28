# Stage 2A: Wikidata Places (`scripts/wikidata/places/`)

Manifest import: `WikidataPlaces`. Reconciles the Stage 1 snapshot against existing Data Commons places, enforces unique `QID -> DCID` mapping, breaks containment cycles, checks Earth/country/continent root reachability, and emits sharded place, i18n name, and external-ID MCF files.

## Files

| File | Description |
| --- | --- |
| `reconcile_places.py` | **Stage 2A (Part 1)**: Loads Stage 1 snapshot, `existing_places.csv`, and `redirects.csv`; resolves `QID -> DCID` collisions using canonical ID precedence (`country/`, `geoId/`, `nuts/`, `wikidataId/`); merges multi-QID DCIDs deterministically; resolves `containedInPlace` (`P131 -> P17 -> P30 -> existing -> Earth`), `administrativeCapital` (`P36`), and `supersededBy` (`P1366`); breaks containment cycles via iterative DFS; writes `reconciled_places.jsonl.gz`, `qid_to_dcid.csv`, `collision_report.csv`, `hierarchy_audit.csv`, and `counters.csv`. |
| `emit_place_mcfs.py` | **Stage 2A (Part 2)**: Streams `reconciled_places.jsonl.gz` and emits sharded MCFs (via `util/file_sharder.py` at `Node` boundaries) into `output/WikidataGeos/`, `output/WikidataI18nNames/`, and `output/WikidataOtherIdGeos/`, plus `output/provenance_dynamic.mcf` and `output/emit_counters.csv`. Preserves existing specific `typeOf` (falling back to matched base types, then `Place`) and enforces a single `name` (routing extras to `alternateName`). |
| `provenance_static.mcf` | Static `Source` and `Provenance` MCF nodes for `dc/base/WikidataPlaces`. |
| `manifest.json` | Cloud Batch import manifest for `WikidataPlaces`. |
| `places_test.py` | Unit tests for QID collision resolution, redirect merging, cycle breaking, Earth/country root anchors, `typeOf`/single-`name` rules, and MCF sharding. |

## Commands

Run from repository root (`data/`) with `PYTHONPATH=.`:

### Stage 2A (Part 1) — Reconcile Places
```bash
PYTHONPATH=. python3 scripts/wikidata/places/reconcile_places.py \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --output_dir=reconcile_out
```
For local/offline inputs, pass explicit paths instead of `--gcs_base_path`:
```bash
PYTHONPATH=. python3 scripts/wikidata/places/reconcile_places.py \
  --snapshot_dir=snapshot_out \
  --existing_places_csv=baselines/existing_places.csv \
  --redirects_csv=snapshot_out/redirects.csv \
  --place_types_json=scripts/wikidata/extract/place_types.json \
  --output_dir=reconcile_out
```

### Stage 2A (Part 2) — Emit Sharded Place MCFs
```bash
PYTHONPATH=. python3 scripts/wikidata/places/emit_place_mcfs.py \
  --reconciled_places_jsonl_gz=reconcile_out/reconciled_places.jsonl.gz \
  --extract_properties_json=scripts/wikidata/extract/extract_properties.json \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --output_dir=output \
  --mcf_records_per_shard=100000
```
Key optional flags: `--mcf_shard_count=<N>` (explicit shard count overriding `--mcf_records_per_shard`), `--dump_metadata_json=/path/to/metadata.json`.

### Lint Emitted MCF Shards with `import-tool.jar`
```bash
java -Xmx8g -jar /path/to/import-tool.jar lint -e=false \
  scripts/wikidata/places/provenance_static.mcf \
  output/provenance_dynamic.mcf \
  output/WikidataGeos/wikidata_geos-*.mcf \
  output/WikidataI18nNames/wikidata_i18n_names-*.mcf \
  output/WikidataOtherIdGeos/wikidata_other_id_geos-*.mcf
```

### Run Unit Tests
```bash
PYTHONPATH=. python3 -m unittest -v scripts/wikidata/places/places_test.py
```
