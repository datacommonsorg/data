# `dc-import-freshness` Scripts

Reusable, checked-in helper scripts for the `dc-import-freshness` skill.
Always reuse these scripts (and shared repository utilities below) instead of
writing one-off fetch or parsing scripts in scratch/tmp directories.

Run scripts via `./agents/common/run_python.sh` from the repository root so
commands stay consistent and prefix-matchable.

## Scripts in This Folder

| Script | Purpose | Network Needed? | Tests |
|---|---|---|---|
| [`extract_import_urls.py`](extract_import_urls.py) | Extracts `manifest.json` flags (`skip_prod_ingestion`, `disable_import_workflow`, cron), runtime HTTP/GCS URLs, hardcoded-year signals, metadata `end_date` caps, and local `provenance.mcf` fields (`sourceDataUrl`, `url`, `license*`, `sourceReleaseFrequency`, `nextSourceReleaseDate`, `latestObservationDate`, `lastDataRefreshDate`). | No (offline) | [`extract_import_urls_test.py`](extract_import_urls_test.py) |
| [`probe_source_url.py`](probe_source_url.py) | Read-only, credential-free HTTP/HTTPS prober (fetches at most 4096 bytes, blocks private/local IPs on redirect, detects soft-404s, reports `http_status`, `final_url`, `last_modified`, `content_type`). Supports `--workers`. | Yes (online) | [`probe_source_url_test.py`](probe_source_url_test.py) |
| [`diff_headers.py`](diff_headers.py) | Compares column headers between a prior local/`gs://` file and a newer local/`gs://`/`http(s)://` file (CSV, TSV, `.gz`, `.zip`, `.xlsx`). Reports `added`, `removed`, `renamed_candidates`, and `header_match`. | GCS / online | [`diff_headers_test.py`](diff_headers_test.py) |

## Shared Repository Utilities to Reuse

Before adding a new script here, check whether an existing utility in `util/`
or `tools/` already solves the task:

| Utility | Purpose |
|---|---|
| `util/download_util.py` / `util/download_util_script.py` | HTTP/HTTPS and `gs://` downloads with retries, caching, timeouts, and `.gz`/`.zip` extraction. |
| `util/file_util.py` / `util/gcs_file.py` | Reading/writing local and GCS files. |
| `util/file_dict_io/` | Streaming structured records (CSV, TSV, JSON, JSONL, MCF, Avro, sharded files). |
| `util/redaction/` | Scrubbing API keys, tokens, and credentials from logs, URLs, and outputs. |
| `util/mcf_dict_util.py` | Reading and inspecting MCF files. |
| `util/extract_source_dataset_provenance.py` | Extracting the `Provenance` → `Dataset` → `Source` hierarchy (requires `DC_API_KEY`). |
| `tools/download_utils/requests_wrappers.py` | Reusable `requests` HTTP wrappers. |
| `tools/import_differ/` | Comparing import outputs across runs (`import_differ.py`, `bigquery_differ.py`). |

## Running Tests

```bash
python3 -m unittest discover -s agents/skills/dc-import-freshness/scripts -p "*_test.py"
```

## Contributing a New Helper

If a check cannot be handled by the scripts above or `util/`/`tools/`, add a
focused, reusable script here (stdlib-only when possible, zero secrets in logs),
add a matching `*_test.py`, and list it in the table above and in `../SKILL.md`.
