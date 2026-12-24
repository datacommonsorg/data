# Provenance Metadata Guide

Every data import in the Data Commons `data` repository defines its attribution, source links, licensing, and refresh metadata in a Provenance MCF file in the import's folder.

## File Naming and `manifest.json` Wiring

1. **Single-import folder:** Name the file `provenance.mcf` next to `manifest.json`.
2. **Multi-import folder:** Name each file `<ImportName>_provenance.mcf` (matching `import_name` in `manifest.json`).
3. **Wire into `manifest.json`:** Reference the Provenance MCF in `node_mcf` on an entry of `import_inputs` for that import specification:
   - If the import has no other `node_mcf`, use a string:
     ```json
     "node_mcf": "provenance.mcf"
     ```
   - If `node_mcf` already references StatisticalVariable or schema MCFs, convert it to a list:
     ```json
     "node_mcf": [
       "output/*.mcf",
       "provenance.mcf"
     ]
     ```

The `Node:` DCID inside the MCF must be `dcid:dc/base/<ImportName>`, matching `import_name` in `manifest.json`.

## Ground Rules

- **Enums are unquoted `dcid:` references** (`licenseType: dcid:PublicDomain`, never `"dcid:PublicDomain"`).
- **Text, URLs, dates, durations, and cron schedules are quoted strings.** Multiple values are comma-separated (`"https://...", "https://..."`).
- **All URLs must be public `https://` links.** Do not include internal filesystem paths, credentials, tokens, or private Cloud Storage bucket links.
- **Keep directory links clean:** Set `dataTransformationLogic` to the GitHub directory URL (`/tree/master/...`), not a file (`/blob/master/.../README.md`).

## Property Reference

### Identity & Grouping

| Property | Format / Type | Rules |
| --- | --- | --- |
| `Node` | `dcid:dc/base/<ImportName>` | Exact match to `import_name` in `manifest.json`. One `Provenance` node per file. |
| `typeOf` | `dcid:Provenance` | Constant. |
| `name` | Quoted string | Human-readable title (≤ 80–100 chars, no underscores or internal suffixes) when overriding the default. |
| `description` | Quoted string | Concise summary (dataset scope, geography, granularity, publisher). Avoid download dates or license prose. |
| `citation` | Quoted string | Publisher's recommended citation, if provided. |
| `source` | `dcid:dc/s/<SourceId>` | Unquoted `Source` node DCID representing the publishing organization. |
| `isPartOf` | `dcid:dc/d/<DatasetId>` | Unquoted `Dataset` node DCID representing the parent dataset or survey program. |
| `isBasedOn` | `dcid:dc/base/<ParentImport>` | Unquoted `Provenance` node DCID(s) of source input import(s) for aggregated or derived imports. |
| `provenanceCategory` | `dcid:<ProvenanceCategoryEnum>` | One of: `StatisticsProvenance`, `AggregatedStatisticsProvenance`, `PlaceProvenance`, `EntityProvenance`, `SchemaProvenance`, `CuratedStatvarProvenance`, `GeneratedStatvarProvenance`, `ImputedStatisticsProvenance`, `IntermediateStatisticsProvenance`, `CustomSchemaProvenance`. |

### Links & Licensing

| Property | Format / Type | Rules |
| --- | --- | --- |
| `url` | Quoted `https://` URL(s) | Publisher landing page for the table or release (no login required). |
| `descriptionUrl` | Quoted `https://` URL(s) | Methodology, codebook, or technical documentation (omit if identical to `url`). |
| `sourceDataUrl` | Quoted `https://` URL(s) | Direct download URL(s) or API endpoint fetched by the import scripts. |
| `cachedSourceDataUrl` | Quoted `https://` URL | Public Cloud Storage folder under `datacommons_public` if cached publicly; omit when redistribution is not permitted. |
| `license` | Quoted `https://` URL | Publisher terms-of-use or license page. Set together with `licenseType`. |
| `licenseType` | `dcid:<LicenseTypeEnum>` | Standard enum value (e.g. `dcid:PublicDomain`, `dcid:CreativeCommons0`, `dcid:CreativeCommonsAttributionLicense`, `dcid:CreativeCommonsAttributionShareAlikeLicense`, `dcid:OpenDataCommonsAttributionLicense`, `dcid:OpenDataCommonsOpenDatabaseLicense`). New custom license types require schema review. |

### Processing, Refresh & Cadence

| Property | Format / Type | Rules |
| --- | --- | --- |
| `processingMethod` | `dcid:<ProcessingMethodEnum>` | `dcid:StatVarProcessor` (pure config + PV-map imports), `dcid:CustomScript` (custom parsing or hybrid scripts), `dcid:SimpleImporter`, or `dcid:InternalPipeline`. |
| `dataTransformationLogic` | Quoted `https://` URL | `https://github.com/datacommonsorg/data/tree/master/<folder>` pointing to the import directory. |
| `entityResolutionType` | `dcid:<EntityResolutionTypeEnum>` | `dcid:IdBasedKgResolution`, `dcid:IdResolutionWithoutKg`, `dcid:NameBasedKgResolution`, or `dcid:NoEntityResolution`. |
| `automaticRefreshType` | `dcid:<AutomaticRefreshTypeEnum>` | `dcid:GCPCloudRunAutomaticRefresh`, `dcid:GCPCloudRunSemiAutomaticRefresh`, `dcid:NoAutomaticRefresh`, `dcid:GoogleKubernetesEngine`, or `dcid:InternalPipeline`. |
| `automaticRefreshSchedule` | Quoted cron string | 5-field UTC cron schedule matching `cron_schedule` in `manifest.json`. Omit for manual imports. |
| `sourceReleaseFrequency` | Quoted ISO-8601 duration | Strict ISO-8601 duration matching `P(\d+[YMWD])+` (e.g., `"P1Y"`, `"P1M"`, `"P1W"`). Omit rather than writing `"Never"` for one-off or discontinued datasets. |
| `earliestDataImportDate` | Quoted ISO date | `YYYY-MM-DD` when the import was first added. |
| `importedSourceReleaseDate` | Quoted ISO date | `YYYY-MM-DD` release date of the source dataset used for a static/manual import. |
| `earliestObservationDate` | Quoted ISO date | `YYYY`, `YYYY-MM`, or `YYYY-MM-DD` of the earliest observation. |

## Semi-Automated Imports

If an import depends on manual steps (for example, downloading files behind a login or anti-bot gate, manually staging raw inputs in GCS, or maintaining a static URL list in JSON instead of programmatic discovery):

1. Set `automaticRefreshType: dcid:GCPCloudRunSemiAutomaticRefresh` in `provenance.mcf`.
2. Document the exact manual workflow in the import folder's `README.md` (what is manual, where to fetch/verify files or update URLs, how inputs are staged, and how to trigger/verify the refresh).

## Properties Reserved for Automation & Deprecated Properties

Do **not** write the following operational properties by hand in `provenance.mcf` for automated or semi-automated imports (automation computes them per run):

- `lastDataRefreshDate` (allowed for manual imports with `automaticRefreshType: dcid:NoAutomaticRefresh` using `YYYY-MM-DD`)
- `latestObservationDate` (allowed for manual imports with `automaticRefreshType: dcid:NoAutomaticRefresh` using `YYYY`, `YYYY-MM`, or `YYYY-MM-DD`)
- `nextDataRefreshDate`
- `dataBuildGroup`
- `curator`
- `importTime`
- `importDuration`
- `resolvedTextMcfUrl`, `resolvedProtoMcfUrl`, `preResolutionTableUrl`, `preResolutionDownloadPrefixDir`, `preResolutionDownloadVersionFile`

Deprecated property (do not set):

- `licenseAttribution` (deprecated — use `citation` instead)

## Referencing `Source` and `Dataset` Nodes

- Always reuse an existing `Source` (`dcid:dc/s/...`) for the publishing organization and `Dataset` (`dcid:dc/d/...`) for the overarching program/survey whenever one already exists in the Knowledge Graph.
- Follow consistent naming when proposing new `Source` / `Dataset` entries:
  - **`Source`**: Use the publisher's full official English organization name (with country disambiguation only when ambiguous, e.g., `Central Statistics Office (CSO), Ireland`).
  - **`Dataset`**: Use the official program or survey name without repeating the organization prefix or redundant country prefix.
- Keep `Source` and `Dataset` DCIDs stable once assigned so existing Provenance references and explorer links remain valid.

## Validating Changes Locally

Run the Provenance MCF linter and unit tests from the repository root before opening a pull request:

```bash
# Validate all *provenance.mcf and manifest.json files (or pass a single folder).
python3 tools/lint/provenance_mcf_lint.py
python3 tools/lint/provenance_mcf_lint.py statvar_imports/<org>/<dataset>

# Run linter unit tests.
python3 -m unittest discover -v -s tools/lint -p '*_test.py'

# Run the full Python lint suite (Ruff, YAPF, absl_flags_lint, provenance_mcf_lint).
./run_tests.sh -l
```
