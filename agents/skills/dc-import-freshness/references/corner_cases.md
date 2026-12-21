# Freshness Audit Corner Cases & Failure Patterns

Catalog of known failure patterns and false-positive traps for Data Commons
import freshness checks.

---

## 1. Manifest & Pipeline Config Traps

1. **`skip_prod_ingestion: true` silently blocking promotion:**
   - Even when `cron_schedule` is active and ET succeeds, `config_override.skip_prod_ingestion: true` prevents prod Spanner ingestion (e.g., `CDC_PM25County`, `CDC_OzoneCensusTract`, `CDC_PM25CensusTract`, `EPACriteriaAirPollutants`).
   - **Exception (legitimate by design):** Some imports write directly to an external BigQuery dataset instead of Spanner (e.g., `NOAA_GlobalForecastSystem` writes via `dc_bq_ingest.py` to `datcom-external.NOAA_GFS_data_commons.Observation`). Always inspect the script before flagging `skip_prod_ingestion: true` as broken.
2. **Wiped-out / `INACTIVE` imports with active cron:**
   - An import can be wiped out in Spanner (`wipeout/*.mcf`, `et_state=INACTIVE`, 0 BQ obs) while still having an active `cron_schedule` and no `disable_import_workflow: true` in `manifest.json` (e.g., `Brazil_RuralDevelopmentProgram`), or an upstream-discontinued series can keep running on a weekly cron (`Google_COVID19Mobility`, `CDC_PalmerDroughtSeverityIndex`).
3. **Externalized URL configs in GCS:**
   - Download scripts often load source URLs from a GCS JSON/config file rather than hardcoding them in git (e.g., `gs://unresolved_mcf/cdc/environmental/import_configs.json`, `gs://unresolved_mcf/us_newyork/education/config.json`, `gs://unresolved_mcf/india_ndap/ndap/download_config.json`). Always read the GCS config file before assuming URLs are dynamic.
4. **Code-refactor "FRESH" false positives:**
   - Semi-automated/manual imports are sometimes marked `FRESH` in trackers after a code or StatVar Processor refactor that re-ingested old staged GCS files without refreshing upstream data (e.g., `IndiaNHM`, `IndiaWRISWaterQuality`, `SouthAfrica_Census`). Always check actual `Graph Date` and `Artifact Date`.

## 2. Code, Scraper & Downstream Parser Traps

5. **Frozen old-year URLs still returning HTTP 200 / 206:**
   - Hardcoded vintage URLs (e.g., `WorldBank_CommodityMarket` `-0050012025`, `RandolphGlacierInventory_Area` `rgi60`, `Argentina_Census` `010506_2025.xlsx`, `India_RBI_State_Statistics` `*_11122025*.XLSX`) keep returning `HTTP 200/206` forever, so ET cleanly `SKIP`s every week with zero errors.
6. **Year-loop bugs & dead code:**
   - Even/odd step bugs: `CRDC_Education_Discipline_Attendance` loops `range(2020, now+1, 2)` (even years only), silently skipping odd-start biennial CRDC releases (`2021-22`, `2023-24`).
   - Off-by-one end year: `EPAAirQualityIndex` loops `range(start, current_year)` (excluding current year); `EPACriteriaAirPollutants` defaults `data_end_year = current_year - 1`.
   - Dead future-discovery code: `US_UrbanSchool_Covid_Directional_Indicators` defines `generate_future_configs()` but never calls it in `main()`.
7. **Silent 404 / error swallowing:**
   - Downloaders that catch HTTP 404s and `return []` or silently fall back to an old GCS mirror (`NCHS_BRFSS_Asthma`, `NYU_Tennessee_Diabetes`, `NCSES_Demographics_SEH_Import`) mask moved/renamed upstream URLs.
8. **Fallback-only scraper traps:**
   - Scripts that only trigger live page scraping when hardcoded URLs in a GCS config return non-200 (`EPA_USAirPollutantEmissionTrends_NationalAndState`) will silently miss newer releases as long as old files stay HTTP 200.
9. **Downstream parser / PVMap / metadata year caps:**
   - Even when the download script loops dynamically to `current_year`, downstream files can silently drop newer years:
     - `table_config.json` hardcoded per-year entries ending in 2023 (`FBIHateCrimePublications`).
     - `pvmap.csv` hardcoded column headers ending in `fall 2022` (`NCES_HBCU_Enrollment_Import`).
     - `*_metadata.csv` hardcoded `end_date,2025` (`SouthKorea_Employment`).
     - ZIP member substring filters (`"school finance"` in `US_UrbanSchool_Finances`) missing renamed files in newer years.
10. **SDK / API wrapper downloaders:**
    - Imports using Python SDKs (`bblocks.DebtIDS()`, `fredapi`, GEE, ArcGIS, WHO xMart) have no static file URL to probe. Verify the underlying API/table/indicator ID and confirm the latest release via web search.

## 3. Upstream & Secondary Mirror Traps

11. **Secondary aggregator / mirror staleness:**
    - Imports pulling from mirrors or aggregators (`*.opendataforafrica.org`, `dsfsi/data-commons-data`, NDAP) can match their configured URL and appear `FRESH` while lagging the primary national/international statistical agency by **1–8 years** (e.g., `EthiopiaStatistics`, `Kenya_Census`, `SouthAfrica_Census`, `Uganda_Census`, `SouthAfrica_Budget`, `India_LifeExpectancy`). Always verify against the primary agency via web search.
12. **Misclassified manual GCS mirrors:**
    - Imports labeled `Automated` in trackers may actually run a `download.sh` / `preprocess.py` that only copies static manually staged files from `gs://unresolved_mcf/...` (e.g., `Rwanda_Census`, `SouthKorea_Demographics`, `SouthKorea_Education`, `SouthKorea_Health`, `FBIGovCrime`).
13. **Cron timing lag vs. true staleness:**
    - Monthly releases published hours or 1 day after a weekly cron (`BLS_CPI`, `BLS_CPI_Category`) will auto-update on the next scheduled run. Note the next cron date so teams don't file unnecessary bugs.
14. **Intentional preliminary-data filtering:**
    - Some scripts intentionally exclude preliminary observations (e.g., `BLS_JOLTS` filters `footnote_codes != 'P'`), making a 1-month lag behind preliminary releases `FRESH` by design.

## 4. Date, Encoding & Multi-Table Traps

15. **Future / forecast / projection dates (`> current_year`):**
    - Scheduled projections (`WorldBank_IDS` to `2032`) and climate projections (`NASA_NEX*` to `2100-12`) mask whether historical actuals updated. Spot-check the top 1–2 prominent StatVars with `o.date <= '{current_year}-12-31'`.
16. **Corrupted / placeholder dates & date-parsing bugs:**
    - Corrupted future years (`WikidataPopulation` `3120`) mask staleness.
    - Date-parsing bugs can masquerade as placeholder dates: `USFEMA_NationalRiskIndex` (`generate_schema_and_tmcf.py:470`) parsed `"1.20.0"` with `pd.to_datetime` instead of `"December 2025"`, turning every `observationDate` into `2000-01`.
17. **Multi-table partial staleness masked by `newest_graph_date`:**
    - `Japan_Census` has `newest_graph_date = 2026` (from Dashboard employment/student tables), while its core `Count_Person` table stops at `2020` (missing the 2025 Census). Always inspect both top prominent StatVars and `oldest_statvar_max_date`.
18. **Retired historical series causing false-positive `oldest_statvar_max_date` skew:**
    - Retired currencies (`DT.CUR.DMAK.ZS` Deutsche Mark in `WorldBank_IDS`), sparse historical bilateral pairs (8 obs in `1970`), or retired agency administrative tables (`Mongolia_Employment` `2024-04`) should not falsely mark an active import `STALE`.
19. **School-year encoding (`YYYY-YY` → `YYYY`):**
    - NCES imports (`NCES_PublicSchoolStats`, `NCES_SchoolDistrictStats`) encode school year `2025-26` as `2025`. Verify the encoding convention in the transform script before flagging a 1-year lag.

## 5. Metadata & Tracker Discrepancy Traps

20. **Stale, copy-pasted, or wrong KG `sourceDataUrl` / `url`:**
    - Live Graph metadata frequently lags behind the working script (`CDC_PM25County` → old `dqwm-pbi7`, 26+ Census ACS Subject Tables → old year or `ACSST1Y` instead of `ACSST5Y`) or is copy-pasted from an unrelated import (`USFEMA_NationalRiskIndex` → `UNEnergy`; `India_LifeExpectancy` → World Bank IDS; `FEC` → BLS LAUS; `USBTS_Tract_Household_Transportation` → CDC SPEI). Report `STALE_KG_METADATA` separately from data freshness.
21. **Tracker / manifest naming mismatches & malformed `prov_id`s:**
    - Tracker names with descriptive suffixes or truncation (`Indonesia_Census`, `Sweden_Census`, `Zurich_*`) or malformed prefixes (`dcid:dc/base/MexicoCensus_Demographics`) can break automated joins to `manifest.json` and `KeyValueStore`. Normalize/resolve aliases before reporting missing manifests or 0 BQ rows.
