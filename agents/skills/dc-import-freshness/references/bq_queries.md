# BigQuery Queries for Freshness Checks

Each query is a complete command. Replace the values in `{braces}`, then run it
as written. They only read data. Run them with your own Google Cloud login. Do
not use or impersonate a service account, so that production stays protected.

- **Live graph:** `datcom-store.spanner_dc_graph_prod_DEFAULT`, a copy of the
  production Knowledge Graph.
- **Import pipeline (ET) status:** project and dataset from
  [import environment defaults](../../../common/config/import-environments.yaml)
  (production: `datcom-import-automation-prod.import_automation`).

| Query | When |
|---|---|
| Latest dates in the graph | Always |
| URLs stored in the graph | Always |
| Pipeline status | Always |
| Last load into the graph | Always |
| Latest date without future years | Only when `newest_graph_date` is after the current year |
| Latest values for one place | Always, as evidence |
| License stored in the graph | Always, for the license check |

## Latest dates in the graph

Returns `{prov_id}`, which later queries need, the dates for the whole import,
the two StatVars with the most data, and the StatVar whose data ends earliest.
The last one shows when only part of an import is stale. A StatVar can have
several versions, and this shows only the newest date across them.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT
  k.provenance AS prov_id,
  k.key AS statvar,
  n.name AS statvar_name,
  MIN(JSON_VALUE(s, "$.earliest_date")) AS min_date,
  MAX(JSON_VALUE(s, "$.latest_date")) AS max_date,
  SUM(INT64(s.observation_count)) AS observations,
  MAX(MAX(JSON_VALUE(s, "$.latest_date"))) OVER () AS newest_graph_date,
  MIN(MAX(JSON_VALUE(s, "$.latest_date"))) OVER () AS oldest_statvar_max_date
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.KeyValueStore` k
INNER JOIN UNNEST(JSON_QUERY_ARRAY(k.value, "$.series_summary")) AS s
INNER JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n
  ON n.subject_id = k.key
WHERE k.type = "ProvenanceSummary"
  AND JSON_VALUE(k.value, "$.import_name") = "{import_name}"
GROUP BY prov_id, statvar, statvar_name
QUALIFY ROW_NUMBER() OVER (ORDER BY observations DESC) <= 2
  OR ROW_NUMBER() OVER (ORDER BY max_date, observations DESC) = 1
ORDER BY observations DESC'
```

## URLs stored in the graph

`Edge` says which URLs and dates belong to the import, but stores them in a
shortened, hashed form. `Node` has the full values, but not which import they
belong to. So the query needs both.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT DISTINCT e.predicate, COALESCE(n.value, e.object_id) AS value
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.Edge` e
INNER JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n
  ON n.subject_id = e.object_id
WHERE e.subject_id = "{prov_id}"
  AND e.predicate IN (
    "url", "sourceDataUrl", "cachedSourceDataUrl", "descriptionUrl",
    "automaticRefreshType", "sourceReleaseFrequency", "nextSourceReleaseDate",
    "importedSourceReleaseDate", "lastDataRefreshDate", "latestObservationDate"
  )
ORDER BY e.predicate'
```

## Pipeline status

`STAGING` means the last run produced new output that was accepted. `SKIP` means
it found no change. `VALIDATION` and `FAILURE` mean the run was blocked.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT ImportName, State, LatestVersion, JobId, StatusUpdateTimestamp
FROM `datcom-import-automation-prod.import_automation.ImportSummary`
WHERE ImportName = "{import_name}"'
```

## Last load into the graph

If `Version` differs from `LatestVersion` in the pipeline status, or there are
no rows, the latest output is not in the graph. That alone does not make an
import stale, because both versions can hold the same data.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT Version, Status, UpdateTimestamp
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.ImportVersionHistory`
WHERE ImportName = "{import_name}"
ORDER BY UpdateTimestamp DESC
LIMIT 1'
```

## Latest date without future years

Some imports include predictions, such as debt payments up to 2032. These make
`newest_graph_date` look current even when the real data is old. This returns
the latest date up to the current year for one main StatVar. Values for recent
years can still be predictions. The next query lists those separately, by
`method` (e.g., `WorldBankProjection`).

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT MAX(o.date) AS latest_date
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.TimeSeries` t
INNER JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Observation` o
  USING (variable_measured, entity1, extra_entities_id, facet_id)
WHERE t.variable_measured = "{statvar}"
  AND JSON_VALUE(t.facet, "$.provenance") = "{prov_id}"
  AND o.date <= "{current_year}-12-31"'
```

## Latest values for one place

Compare these with the source's latest value for the same StatVar and place. One
StatVar can have several versions, such as chained and unchained prices. This
returns the latest value of each, so one that stopped updating is not hidden by
one that is current. Match the `method` and `unit` with the source too.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT
  JSON_VALUE(t.facet, "$.measurementMethod") AS method,
  JSON_VALUE(t.facet, "$.unit") AS unit,
  o.date,
  o.value
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.TimeSeries` t
INNER JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Observation` o
  USING (variable_measured, entity1, extra_entities_id, facet_id)
WHERE t.variable_measured = "{statvar}"
  AND t.entity1 = "{place}"
  AND JSON_VALUE(t.facet, "$.provenance") = "{prov_id}"
  AND o.date <= "{current_year}-12-31"
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY t.facet_id, t.extra_entities_id ORDER BY o.date DESC) = 1
ORDER BY o.date DESC'
```

## License stored in the graph

Run this with `{prov_id}` as `{dcid}`. If it returns no license, run it again
with the `isPartOf` (Dataset) and `source` IDs it returned.

```bash
bq query --project_id=datcom-store --use_legacy_sql=false --format=csv '
SELECT DISTINCT e.predicate, COALESCE(n.value, e.object_id) AS value
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.Edge` e
INNER JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n
  ON n.subject_id = e.object_id
WHERE e.subject_id = "{dcid}"
  AND e.predicate IN (
    "license", "licenseType", "licenseAttribution", "isPartOf", "source"
  )
ORDER BY e.predicate'
```
