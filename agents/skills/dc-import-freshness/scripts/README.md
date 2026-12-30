# `dc-import-freshness` Scripts

Reusable helper scripts for the `dc-import-freshness` skill.
Always reuse these scripts (and shared repository utilities below) instead of
writing one-off fetch or parsing scripts in scratch/tmp directories.

Run scripts via `./agents/common/run_python.sh` from the repository root.

## Scripts in This Folder

| Script | Purpose | Tests |
|---|---|---|
| [`extract_import_urls.py`](extract_import_urls.py) | Extracts `manifest.json` flags (`skip_prod_ingestion`, `disable_import_workflow`, cron), runtime HTTP/GCS URLs, hardcoded-year signals, metadata `end_date` caps, and local `provenance.mcf` (or `{import_name}_provenance.mcf`) fields (`sourceDataUrl`, `url`, `license*`, `sourceReleaseFrequency`, `nextSourceReleaseDate`, `latestObservationDate`, `lastDataRefreshDate`). | [`extract_import_urls_test.py`](extract_import_urls_test.py) |
| [`probe_source_url.py`](probe_source_url.py) | Read-only, credential-free HTTP/HTTPS prober (fetches at most 4096 bytes, blocks private/local IPs on redirect, detects soft-404s, reports `http_status`, `final_url`, `last_modified`, `content_type`). Supports `--workers`. | [`probe_source_url_test.py`](probe_source_url_test.py) |
| [`diff_headers.py`](diff_headers.py) | Compares column headers between a prior local/`gs://` file and a newer local/`gs://`/`http(s)://` file (CSV, TSV, `.gz`, `.zip`, `.xlsx`). Reports `added`, `removed`, `renamed_candidates`, and `header_match`. | [`diff_headers_test.py`](diff_headers_test.py) |

## Shared Repository Utilities to Reuse

Before adding a new script here, check whether an existing utility already
solves the task:

- [`util/README.md`](../../../../util/README.md) — shared `util/` libraries.
- [`tools/README.md`](../../../../tools/README.md) — shared `tools/` utilities.

## Running Tests

```bash
python3 -m unittest discover -s agents/skills/dc-import-freshness/scripts -p "*_test.py"
```

## Contributing a New Helper

If a check cannot be handled by the scripts above or `util/`/`tools/`, add a
focused, reusable script here (stdlib-only when possible, zero secrets in logs),
add a matching `*_test.py`, and list it in the table above.
