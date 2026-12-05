# Wikidata Population

This import loads population counts for places from
[Wikidata](https://www.wikidata.org/) into Data Commons. Data Commons uses it as
a low-priority fallback source for `Count_Person`, mainly for small places such
as villages and neighborhoods that have no official statistics in Data Commons.

It asks the Wikidata Query Service directly, and only about places Data
Commons already has.

## How it works

1. **Place list (`input_files/places.csv`).** Every Data Commons place that has
   a `wikidataId`, with columns `dcid` and `qid`. Created with
   [`export_places.sql`](export_places.sql). If a place has more than one
   Wikidata ID, only one is used: the ID in its own `wikidataId/...` dcid if it
   has one, otherwise the lowest-numbered ID.
2. **Fetch ([`fetch_population.py`](fetch_population.py)).** Asks the
   [Wikidata Query Service](https://query-next.wikidata.org/) for every
   population (P1082) statement with a point-in-time (P585) qualifier, 1,000
   places per request, one request at a time. It uses the new query service
   (WDQS v2) by default. `--endpoint=https://query.wikidata.org/sparql`
   switches back to the old one, which shuts down on 30 June 2027, but only
   while it still answers POST requests directly instead of redirecting them. A
   Wikidata ID that was merged into another item gets that item's values, still
   under the original ID, so they go to the same places. If that item is also a
   Data Commons place, both places get the same values (duplicate places,
   tracked in b/428570619). Throttling, server errors, dropped connections and
   broken responses are retried with exponential backoff and jitter, and every
   request is logged with its status.
   Writes `input_files/wikidata_population_raw.csv`.
3. **Preprocess ([`preprocess_population.py`](preprocess_population.py)).**
   Applies the rules below and writes
   `input_files/wikidata_population_preprocessed.csv`, a plain CSV with columns
   `dcid`, `date` and `population`.
4. **Convert (StatVar Processor).**
   [`stat_var_processor.py`](../../../tools/statvar_importer/stat_var_processor.py)
   turns the preprocessed CSV into Data Commons format using
   [`wikidata_population_pvmap.csv`](wikidata_population_pvmap.csv) and
   [`wikidata_population_statvar_processor_config.csv`](wikidata_population_statvar_processor_config.csv).
   Each row becomes a `Count_Person` observation with measurement method
   `WikidataPopulation`. Writes `output/wikidata_population.csv` and
   `output/wikidata_population.tmcf`.
5. **Check ([`check_output_rows.py`](check_output_rows.py)).** Fails the run if
   the StatVar Processor wrote fewer rows than it was given. The processor
   exits successfully even when it drops rows.

Because the place list already pairs each Wikidata ID with its Data Commons ID,
no place resolution is needed.

### Preprocessing rules

- **Values:** only whole, non-negative numbers are kept.
- **Dates:** only valid dates with day, month or year precision are kept.
  Coarser dates, such as decades, are dropped. A full date on 1 January becomes
  just the year, and a full date on 31 December becomes the following year.
- **Years before 1000:** dropped. The StatVar Processor writes them without
  leading zeros (for example `950`), which the import tool rejects as an
  invalid date, failing the whole import.
- **Dates after the run date:** dropped. A population count can't come from the
  future, so these are data entry errors in Wikidata.
- **Several values for the same place and date:** deprecated statements are
  ignored, a preferred-rank statement wins, and any remaining tie goes to the
  lowest statement ID. The choice is the same on every run. This has to happen
  before the StatVar Processor, which drops conflicting values instead of
  choosing one.

## Running it

Set up the repository environment as described in the
[top-level README](../../../README.md), then from this directory:

```shell
# 1. Export the place list (needs read access to the BigQuery mirror).
mkdir -p input_files
bq query --project_id=datcom-store --use_legacy_sql=false \
  --format=csv --max_rows=10000000 < export_places.sql \
  > input_files/places.csv

# 2. Fetch from Wikidata (about 3,000 requests; a few hours).
python3 fetch_population.py \
  --places_csv=input_files/places.csv \
  --output_csv=input_files/wikidata_population_raw.csv

# 3. Preprocess.
python3 preprocess_population.py \
  --input_csv=input_files/wikidata_population_raw.csv \
  --output_csv=input_files/wikidata_population_preprocessed.csv

# 4. Convert to Data Commons format.
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=input_files/wikidata_population_preprocessed.csv \
  --pv_map=wikidata_population_pvmap.csv \
  --config_file=wikidata_population_statvar_processor_config.csv \
  --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
  --output_path=output/wikidata_population \
  --output_counters=counters/wikidata_population_counters.csv

# 5. Check that no rows were dropped.
python3 check_output_rows.py \
  --input_csv=input_files/wikidata_population_preprocessed.csv \
  --output_csv=output/wikidata_population.csv
```

## Status: phase 1

The place list is exported by hand for now. Because of that, the manifest has
no `cron_schedule`, pauses the import workflow (`disable_import_workflow`), and
skips production ingestion (`skip_prod_ingestion`) until the first full output
has been reviewed against the data currently in Data Commons.

Phase 2 will automate the place list, add a monthly `cron_schedule`, and remove
both overrides. The paused workflow then has to be unpaused once in Airflow.

## Test data

- `fetch_population_response.json`: a response recorded from the new Wikidata
  Query Service (v2) for four places, used by the fetch tests. Wikidata merged
  one of them, Q828717, into Q31820343.
- `preprocess_population_input.csv` and `preprocess_population_expected.csv`:
  input and expected output for the preprocessing tests.
- `wikidata_population_input.csv` with `wikidata_population_output.csv` and
  `.tmcf`: a small StatVar Processor input and its expected output. Regenerate
  them whenever the PV map or config changes:

```shell
python3 ../../../tools/statvar_importer/stat_var_processor.py \
  --input_data=test_data/wikidata_population_input.csv \
  --pv_map=wikidata_population_pvmap.csv \
  --config_file=wikidata_population_statvar_processor_config.csv \
  --output_path=test_data/wikidata_population_output \
  --output_counters=/tmp/wikidata_population_test_counters.csv
```
