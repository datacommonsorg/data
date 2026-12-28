# Patterns That Lead to a Wrong Verdict

Check these before setting the verdict. Each one has caused a stale import to
look fresh, or a fresh one to look stale.

## 1. Settings

| Pattern | What to check |
|---|---|
| **New data never reaches the graph.** The pipeline succeeds, but `skip_prod_ingestion: true` stops the load. | `config_override` in `manifest.json`. Some imports do this on purpose because they write to their own BigQuery table, so read the script first. |
| **A retired import still runs.** Its data was removed or the source stopped publishing, but the schedule is still on. | `State = INACTIVE`, no rows in the graph, or an "archived" note in the README. |
| **URLs are kept outside the code.** The script reads them from a config file in GCS. | Read that config file before deciding whether the URLs are up to date. |
| **A recent run used old files.** The import was re-run after a code change, but the source files were not refreshed. | Graph Date and Artifact Date, not the date of the last run. |

## 2. Scripts

| Pattern | What to check |
|---|---|
| **An old URL still works.** A link to a past year's file returns `HTTP 200`, so every run succeeds and finds nothing new. | Years, dates or version numbers inside the URL. |
| **The year loop skips years.** It steps by two and misses odd years, or stops before the current year. | The start, end and step of every year loop. |
| **Code to find new releases is never called.** | That the function is used, not just defined. |
| **Errors are hidden.** The script ignores a 404 or falls back to an old copy. | How the script handles failed downloads. |
| **The search for new files runs only when old links fail.** | Whether new releases are found while old links still work. |
| **A later step drops new years.** The download is fine, but a config, PVMap column or `end_date` stops at an earlier year, or a renamed file is filtered out. | `*_metadata.csv`, PVMap files, table configs and file name filters. |
| **URLs are stored in code or determined at runtime.** A download script may hardcode URLs directly, build them from a template, or scrape a source listing page at runtime rather than listing them in `provenance.mcf` or a GCS config. | Check `code_http_urls` from Step 1, inspect any URL template, link regex, or page parser in the download script, and probe the resolved URL or listing page to confirm it selects the newest release. |
| **There is no file URL to test.** The import uses an API or a Python library. | The dataset or indicator ID, and the source's own release page. |

## 3. Sources and Copies

| Pattern | What to check |
|---|---|
| **The import matches its URL, but the URL is a copy.** Regional portals and other republished copies can be years behind. | The official agency that produces the data. |
| **An "automated" import only copies files that someone uploaded by hand.** | Whether the script contacts the source at all. |
| **The source published just after the last run.** | The next scheduled run. The cause is `NOT_YET_PULLED`, and it needs no fix. |
| **The import leaves out early estimates on purpose.** | Filters in the script or PVMap. If so, being one release behind the estimates is `FRESH`. |

## 4. Dates

| Pattern | What to check |
|---|---|
| **Forecasts make old data look new.** | "Latest date without future years", and the `method` in "Latest values for one place". |
| **Dates are wrong.** For example, an impossible year, or the same date on every row because the script read the wrong column. | Unlikely dates in "Latest dates in the graph", then the script that sets the date. |
| **Only part of the import is stale.** One table is up to date and hides another that is not. | `oldest_statvar_max_date` and the main StatVars, not just the newest date. |
| **A discontinued series looks stale.** | Whether the source still publishes it. If not, ignore it. |
| **School years are stored as one year.** For example, 2025-26 can be stored as `2025` or `2026`. | How the script converts school years, before calling it a year behind. |

## 5. Names and Stored Details

| Pattern | What to check |
|---|---|
| **The URL stored in the graph is old, or was copied from another import.** | "URLs stored in the graph" against the script. Report `STALE_KG_METADATA`; this alone does not make the data stale. |
| **The import name does not match.** It was shortened or has extra words, so queries return nothing. | The exact `import_name` in `manifest.json`, before reporting missing data. |
