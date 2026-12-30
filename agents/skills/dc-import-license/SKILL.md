---
name: dc-import-license
description: >-
  Checks whether one Data Commons import's upstream license is compatible with
  LICENSING_POLICY.md and whether it changed since it was recorded. Use when
  asked about an import's license or terms of use. dc-import-freshness runs
  it on every audit.
---

# Check One Import's License

Assign one `License Status` for an import by comparing its recorded license with
the live upstream terms, judged against
[LICENSING_POLICY.md](../../../LICENSING_POLICY.md).

**This flags items for legal review. It is not a legal determination.**

## Inputs

| Input | Resolution |
|---|---|
| `{import_name}` | Exact import name. Ask if missing. |

Follow the CLI and GCP authentication setup in
[dependency-setup.md](../../dependency-setup.md). Keep all BigQuery, GCS, and
external checks read-only, and run them with your own login. Do not use or
impersonate a service account.

## License Status

Judge the live terms only by `LICENSING_POLICY.md`. Assign exactly one status:
the first row that matches.

| Status | Criteria | Action |
|---|---|---|
| `UNKNOWN` | The live license could not be confirmed. | State the exact blocker; flag for legal review. |
| `INCOMPATIBLE` | The live terms break the policy (e.g., non-commercial, proprietary, or restrictions beyond attribution under a license the policy does not approve). | Escalate for legal review; block refresh and ingest. Note any change from the recorded license. |
| `LICENSE_CHANGED` | The live license differs from a recorded one. A new URL for the same license is not a change. | Escalate for legal review with old vs. new license and URL before refreshing. |
| `NEEDS_REVIEW` | The live terms are too unclear to judge against the policy. | Quote the unclear terms; escalate for legal review. |
| `COMPATIBLE` | The policy permits the live terms: an approved license, U.S. Government Work, or free data that requires only attribution, whatever the license is called. | Quote any extra conditions the source adds. |

## Steps

### 1. Collect the recorded license

Gather every recorded value:

- **Live graph:** run "License stored in the graph" in
  [bq_queries.md](../dc-import-freshness/references/bq_queries.md) for the
  import's provenance, then its Dataset and Source if it has no license.
  "Latest dates in the graph" gives the `{prov_id}`, if you do not have it yet.
- **Repository:** the import's `provenance.mcf` and `README.md`.

**Done when** each source above has a recorded value or "none".

### 2. Read the live license

Open the official dataset page, its `license` URL, or its Terms of Use, and
quote the clause that grants or restricts reuse. Note redirects and 404s. To
read the page, download it with the existing script and search the copy:

```bash
./agents/common/run_python.sh util/download_util_script.py \
  --download_url='{license_url}' --output_folder='/tmp/{import_name}'
```

**Done when** the live license is quoted with its URL, or the exact blocker is
recorded.

### 3. Assign the status

Compare live against recorded values and apply the
[License Status](#license-status) table from the top.

**Done when** one status is set, with the quoted clause and URL.

### 4. Report

Report `License Status`, recorded license (KG / README / MCF), live license and
URL, checked date, and notes or change alert.

**Done when** the status and quoted evidence are reported.
