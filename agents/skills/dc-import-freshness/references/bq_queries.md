# Read-Only BigQuery Recipes for Freshness Audits

All queries are strictly read-only (`SELECT` only). Resolve the ET status
BigQuery project and dataset from
[import environment defaults](../../../common/config/import-environments.yaml)
(prod default: `datcom-import-automation-prod.import_automation`). Live
production Knowledge Graph queries target
`datcom-store.spanner_dc_graph_prod_DEFAULT` (the Cloud Datastream replica of
the production Spanner Knowledge Graph).

## Read-Only `bq` Setup

Use the caller's existing `gcloud` / `bq` authentication:

```bash
run_bq() {
  bq query --project_id=datcom-store --use_legacy_sql=false \
    --format=csv --max_rows="${2:-2000}" "$1"
}
```

If your environment requires explicit access-token forwarding (for example,
when using a read-only service account via `--impersonate-service-account`),
clear `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT` when passing
`CLOUDSDK_AUTH_ACCESS_TOKEN` so `bq` does not double-impersonate.

## 1. Single-Provenance Live Graph Summary (`KeyValueStore`, ~290 MB)

Returns `min_date`, `newest_graph_date`, and `oldest_statvar_max_date` for the
target provenance:

```sql
WITH series AS (
  SELECT
    k.provenance AS prov_id,
    JSON_VALUE(k.value, '$.import_name') AS import_name,
    k.key AS statvar,
    INT64(k.value.observation_count) AS sv_obs,
    INT64(k.value.time_series_count) AS sv_ts,
    s
  FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.KeyValueStore` k,
    UNNEST(JSON_QUERY_ARRAY(k.value, '$.series_summary')) AS s
  WHERE k.type = 'ProvenanceSummary'
    AND k.provenance = '{prov_id}'
),
per_sv AS (
  SELECT
    prov_id,
    ANY_VALUE(import_name) AS import_name,
    statvar,
    ANY_VALUE(sv_obs) AS sv_obs,
    ANY_VALUE(sv_ts) AS sv_ts,
    MIN(JSON_VALUE(s, '$.earliest_date')) AS sv_min_date,
    MAX(JSON_VALUE(s, '$.latest_date')) AS sv_max_date
  FROM series
  GROUP BY prov_id, statvar
)
SELECT
  prov_id,
  ANY_VALUE(import_name) AS import_name,
  COUNT(*) AS unique_statvars,
  SUM(sv_obs) AS total_observations,
  SUM(sv_ts) AS total_time_series,
  MIN(sv_min_date) AS min_date,
  MAX(sv_max_date) AS newest_graph_date,
  MIN(sv_max_date) AS oldest_statvar_max_date
FROM per_sv
GROUP BY prov_id
ORDER BY total_observations DESC
```

## 2. Live Provenance Metadata (`Edge` + `Node`)

Joining `Node` resolves base64-hashed literal `object_id` strings to exact URLs
and dates. License predicates are read by the `dc-import-license` skill:

```sql
SELECT
  e.subject_id AS prov_id,
  e.predicate,
  COALESCE(n.value, e.object_id) AS obj_value
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.Edge` e
LEFT JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n
  ON e.object_id = n.subject_id
WHERE e.subject_id = '{prov_id}'
  AND e.predicate IN (
    'url', 'sourceDataUrl', 'cachedSourceDataUrl',
    'dataTransformationLogic', 'lastDataRefreshDate',
    'latestObservationDate', 'nextDataRefreshDate',
    'importedSourceReleaseDate', 'nextSourceReleaseDate',
    'processingMethod', 'automaticRefreshType',
    'sourceReleaseFrequency', 'source', 'isPartOf'
  )
ORDER BY e.subject_id, e.predicate
```

## 3. ET Pipeline Status (`ImportSummary` and `ImportHistory`)

```sql
-- Latest ET state for the import (STAGING, SKIP, VALIDATION, FAILURE, INACTIVE)
SELECT ImportName, State, LatestVersion, JobId,
       StatusUpdateTimestamp, DataImportTimestamp
FROM `datcom-import-automation-prod.import_automation.ImportSummary`
WHERE ImportName = '{import_name}'
```

```sql
-- Recent 45-day ET history (ImportHistory is partitioned on UpdateTimestamp)
WITH h AS (
  SELECT ImportName, Status, Version, JobId, UpdateTimestamp, Comment,
    ROW_NUMBER() OVER (PARTITION BY ImportName ORDER BY UpdateTimestamp DESC) AS rn
  FROM `datcom-import-automation-prod.import_automation.ImportHistory`
  WHERE ImportName = '{import_name}'
    AND UpdateTimestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 45 DAY)
)
SELECT ImportName, Status, Version, UpdateTimestamp, Comment
FROM h WHERE rn <= 3
ORDER BY ImportName, UpdateTimestamp DESC
```

## 4. Spanner Ingestion History (`ImportVersionHistory`)

Compare `Version` against `ImportSummary.LatestVersion` to detect
`PROMOTION_LAG`:

```sql
WITH hist AS (
  SELECT
    ImportName,
    REGEXP_EXTRACT(ImportName, r'[^:]+$') AS short_name,
    Version, Status, ObservationCount, TimeSeriesCount, UpdateTimestamp,
    ROW_NUMBER() OVER (
      PARTITION BY REGEXP_EXTRACT(ImportName, r'[^:]+$')
      ORDER BY UpdateTimestamp DESC
    ) AS rn
  FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.ImportVersionHistory`
  WHERE REGEXP_EXTRACT(ImportName, r'[^:]+$') = '{import_name}'
)
SELECT short_name, ImportName, Version, Status,
       ObservationCount, TimeSeriesCount, UpdateTimestamp
FROM hist WHERE rn <= 2
ORDER BY short_name, UpdateTimestamp DESC
```

## 5. Top Prominent and Oldest StatVars (`KeyValueStore` + `Node`)

Provides human-readable prominent StatVars for final web search confirmation
and surfaces oldest-`max_date` StatVars for partial-table checks:

```sql
WITH sv AS (
  SELECT
    k.provenance AS prov_id,
    k.key AS statvar,
    n.name AS statvar_name,
    MIN(JSON_VALUE(s, '$.earliest_date')) AS min_date,
    MAX(JSON_VALUE(s, '$.latest_date')) AS max_date,
    SUM(INT64(s.observation_count)) AS obs_count
  FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.KeyValueStore` k
  LEFT JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Node` n
    ON k.key = n.subject_id,
    UNNEST(JSON_QUERY_ARRAY(k.value, '$.series_summary')) AS s
  WHERE k.provenance = '{prov_id}'
    AND k.type = 'ProvenanceSummary'
  GROUP BY 1, 2, 3
),
ranked AS (
  SELECT *,
    ROW_NUMBER() OVER (PARTITION BY prov_id ORDER BY obs_count DESC) AS rn_top,
    ROW_NUMBER() OVER (PARTITION BY prov_id ORDER BY max_date ASC, obs_count DESC) AS rn_old
  FROM sv
)
SELECT prov_id, statvar, statvar_name, min_date, max_date, obs_count, rn_top, rn_old
FROM ranked
WHERE rn_top <= 2 OR rn_old <= 1
ORDER BY prov_id, rn_top
```

## 6. Fast Historical Date Check for Forecast or Future-Date Imports

Run **only** when `newest_graph_date > '{current_year}-12-31'`. Restrict to the
top 1–2 prominent StatVars (`rn_top <= 2` from Query 5) so `Observation` prunes
cleanly by its leading cluster key `(variable_measured, ...)` and finishes in
~1–2 seconds instead of scanning thousands of StatVars:

```sql
SELECT
  t.variable_measured,
  MIN(o.date) AS min_hist_date,
  MAX(o.date) AS max_hist_date,
  COUNT(*) AS hist_observations
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.TimeSeries` t
JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Observation` o
  USING (variable_measured, entity1, extra_entities_id, facet_id)
WHERE t.variable_measured IN ('{top_statvar_1}', '{top_statvar_2}')
  AND JSON_VALUE(t.facet, '$.provenance') = '{prov_id}'
  AND o.date <= '{current_year}-12-31'
GROUP BY t.variable_measured
```

## 7. Live Graph Evidence

Returns the latest observations for one StatVar and place under this
provenance, to set beside the upstream tuple:

```sql
SELECT
  t.variable_measured,
  t.entity1 AS place,
  o.date,
  o.value
FROM `datcom-store.spanner_dc_graph_prod_DEFAULT.TimeSeries` t
JOIN `datcom-store.spanner_dc_graph_prod_DEFAULT.Observation` o
  USING (variable_measured, entity1, extra_entities_id, facet_id)
WHERE t.variable_measured = '{statvar}'
  AND t.entity1 = '{place}'
  AND JSON_VALUE(t.facet, '$.provenance') = '{prov_id}'
ORDER BY o.date DESC
LIMIT 3
```
