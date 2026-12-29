# Stage 2B: Wikidata Population (`scripts/wikidata/population/`)

Manifest import: `WikidataPopulation` (scheduled weekly Monday 00:00 UTC in `manifest.json`). Extracts, normalizes, deduplicates, and validates `P1082` (`Count_Person`) population time series from the Stage 1 snapshot and emits TMCF-ready CSV output plus dynamic provenance.

## Files

| File | Description |
| --- | --- |
| `process_population.py` | **Stage 2B (Part 1)**: Reads Stage 1 snapshot, `qid_to_dcid.csv` (or `existing_places.csv` fallback), and `redirects.csv`; filters deprecated/non-value/non-unit-1/negative/non-integer/future/pre-1000/low-precision `P1082` statements; applies legacy year-boundary date rounding (`YYYY-01-01 -> YYYY`, `YYYY-12-31 -> YYYY+1`); deduplicates `(dcid, observationDate)` preferring preferred rank, census (`P459`), and lexicographically smallest `statement_id`; writes `pop_work/raw_population.csv`, `pop_work/dropped_rows_audit.csv`, and `pop_work/counters.csv`. |
| `validate_anomalies.py` | **Stage 2B (Part 2)**: Runs `tools/statvar_importer/filter_data_outliers.py` (zero-safe & `YYYY-MM`-safe), offline parent-child hierarchy checks (`child <= parent * 1.05`), and cross-source baseline checks against `non_wikidata_pop_baseline.csv`; optionally drops observations for places not yet defined in prod KG (`--skip_undefined_places=true`, auditing them in `skipped_undefined_places.csv`); writes `output/wikidata_population.csv`, `output/provenance_dynamic.mcf`, `anomalies_audit.csv`, and `validation_counters.csv`. |
| `wikidata_population.tmcf` | Template MCF mapping `output/wikidata_population.csv` rows to `Count_Person` `StatVarObservation` nodes. |
| `provenance_static.mcf` | Static `Source` and `Provenance` MCF nodes for `dc/base/WikidataPopulation`. |
| `validation_config.json` | Import validation rules evaluated by `tools/import_validation/runner.py`. |
| `golden_data/` | Golden reference CSVs used for regression testing. |
| `manifest.json` | Cloud Batch import manifest for `WikidataPopulation`. |
| `population_test.py` | Unit tests for P1082 filtering, date rounding, deduplication, outlier/hierarchy/cross-source validation, `--skip_undefined_places`, and dynamic provenance. |

## Commands

Run from repository root (`data/`) with `PYTHONPATH=.`:

### Stage 2B (Part 1) — Process Population Observations
```bash
PYTHONPATH=. python3 scripts/wikidata/population/process_population.py \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --output_dir=pop_work
```
For local/offline inputs:
```bash
PYTHONPATH=. python3 scripts/wikidata/population/process_population.py \
  --snapshot_dir=snapshot_out \
  --qid_to_dcid_csv=reconcile_out/qid_to_dcid.csv \
  --redirects_csv=snapshot_out/redirects.csv \
  --output_dir=pop_work
```
Key optional flags: `--run_date=YYYY-MM-DD` (override future-date cutoff).

### Stage 2B (Part 2) — Validate Anomalies & Emit Final CSV
```bash
PYTHONPATH=. python3 scripts/wikidata/population/validate_anomalies.py \
  --raw_population_csv=pop_work/raw_population.csv \
  --gcs_base_path=gs://datcom-import-test/scripts/wikidata \
  --output_dir=. \
  --skip_undefined_places=true
```
For local/offline inputs:
```bash
PYTHONPATH=. python3 scripts/wikidata/population/validate_anomalies.py \
  --raw_population_csv=pop_work/raw_population.csv \
  --reconciled_places_jsonl_gz=reconcile_out/reconciled_places.jsonl.gz \
  --existing_places_csv=baselines/existing_places.csv \
  --baseline_pop_csv=baselines/non_wikidata_pop_baseline.csv \
  --output_dir=. \
  --skip_undefined_places=true
```
Key optional flags: `--max_yearly_change_ratio=5.0`, `--parent_tolerance=1.05`, `--drop_parent_child_anomalies=false`, `--skip_undefined_places=true|false`, `--dump_metadata_json=/path/to/metadata.json`.

### Generate MCF (`genmcf`) & Run Import Validation
```bash
# Generate resolved MCF & report.json
java -Xmx8g -jar /path/to/import-tool.jar genmcf -e=false -n=4 \
  -o=genmcf_out \
  scripts/wikidata/population/wikidata_population.tmcf \
  output/wikidata_population.csv \
  scripts/wikidata/population/provenance_static.mcf \
  output/provenance_dynamic.mcf

# Run import_validation rules against report.json, summary_report.csv, and differ output
# (Note: relative ../../../../ golden paths in validation_config.json resolve from
# <import_version>/input0/validation/merged_validation_config.json under Cloud Batch.)
PYTHONPATH=. python3 tools/import_validation/runner.py \
  --validation_config=scripts/wikidata/population/validation_config.json \
  --lint_report=genmcf_out/report.json \
  --stats_summary=genmcf_out/summary_report.csv \
  --differ_output=/path/to/differ_out \
  --validation_output=validation_output.json
```

### Run Unit Tests
```bash
PYTHONPATH=. python3 -m unittest -v scripts/wikidata/population/population_test.py
```
