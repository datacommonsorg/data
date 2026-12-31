# Wikidata Shared Utilities (`scripts/wikidata/common/`)

Shared helper modules imported by `extract/`, `places/`, and `population/`.

## Modules

| File | Description |
| --- | --- |
| `config_loader.py` | Loads and validates `place_types.json` and `extract_properties.json`, computes the deterministic SHA256 `config_hash` used for Stage 1 snapshot cache invalidation, and exposes `get_allowed_and_rejected_props()`. |
| `gcs_cache.py` | Unified GCS (`gs://`) and local filesystem caching layer: centralized GCS base path resolution (`resolve_gcs_base_path` honoring `WIKIDATA_GCS_BASE_PATH`), refresh-date resolution (`resolve_refresh_date`), versioned directory discovery (`find_latest_valid_dump`, `find_latest_committed_snapshot`, `find_latest_reconciled_meta`, `find_valid_snapshot`), atomic JSON/CSV writers (`write_json_atomic`, `write_csv_atomic`), parallel directory uploads (`upload_dir_files` via `transfer_manager`), `tenacity`-backed SPARQL JSON querying (`query_sparql_json`), and counter CSV export (`export_counters_csv` via `util/file_util.file_write_csv_dict()`). |
| `wikidata_json.py` | Deterministic parsers for Wikidata JSON entities: `parse_qid_int`, `normalize_unit`, `normalize_quantity_int`, `format_wikidata_time` (precision-strict `YYYY` / `YYYY-MM` / `YYYY-MM-DD`), `dcid_precedence_key`, and lossless claim/qualifier extraction (`extract_entity_record`). |
| `common_test.py` | Unit tests covering config loading/hashing, GCS/local cache resolution, counter CSV export, and Wikidata JSON/date/quantity parsing. |

## Running Tests

```bash
PYTHONPATH=. python3 -m unittest -v scripts/wikidata/common/common_test.py
```
