# Import artifact layout

For the current Cloud Batch executor, derive the bucket-relative prefix and
candidate base from the effective environment and selected import:

```text
gcs_object_prefix = <manifest-directory>/<import-name>
gcs_import_base_uri =
  gs://<bucket>/<gcs_object_prefix>
```

Under that base, expect:

```text
<gcs_import_base_uri>/
├── latest_version.txt
├── historic/*.mcf*
└── <version>/
    ├── manifest.json
    ├── source_files/...
    ├── provenance/genmcf/import_metadata_mcf.mcf
    ├── input<N>/genmcf/*.mcf
    ├── input<N>/genmcf/report.json
    ├── input<N>/genmcf/summary_report.csv
    ├── input<N>/validation/merged_validation_config.json
    ├── input<N>/validation/validation_output.csv
    ├── input<N>/validation/differ_summary.json
    ├── input<N>/validation/nodes-original.mcf
    ├── input<N>/validation/nodes-added.mcf
    ├── input<N>/validation/nodes-deleted.mcf
    ├── input<N>/validation/nodes-modified.mcf
    ├── historic/genmcf/*.mcf*
    └── import_summary.json
```

This is a candidate template. List actual objects and report only those found.
Preserve `input<N>` because one manifest specification can contain multiple
`import_inputs`. `gcs_object_prefix` contains no bucket or `gs://` scheme.
`merged_validation_config.json` exists only when an import-specific override is
merged. Differ MCF files exist only when their corresponding output is written.
`nodes-original.mcf` is written only when modified nodes exist and contains
their previous-version representations, paired with `nodes-modified.mcf`. The
two `historic/` paths exist only for an import with
[historic data](#historic-data).

For recent finalized versions, including the most recent one, use the bounded
summary-list helper and follow its operational reference. Read the exact
`<version>/import_summary.json` and verify its import identity before using
the summary or its `job_id`. Use each selected version URI as the base for
exact summary or artifact inspection. Never list every object below the import
prefix.

The import job writes `import_summary.json` with a preliminary `STAGING`
status. The validation job overwrites that status with the final
classification.

This GCS history contains only attempts that reached summary creation. A Batch
failure before `import_summary.json` exists has no version-summary entry, so a
missing summary does not prove that no attempt occurred.

List artifacts only below an already selected `<version>/` directory or below
`historic/`. Summary status and artifact inventory are separate operations; do
not list artifacts merely to determine status.

## Categories

- Acquisition sources: URLs and source commands in the manifest.
- Raw source artifacts: actual objects below `<version>/source_files/`.
- Import-tool inputs: declared `template_mcf`, `cleaned_csv`, and `node_mcf`
  files copied to the version root when upload is enabled.
- Generated/resolved MCF: actual MCF output below `input<N>/genmcf/`.
- Validation/differ artifacts: actual files below `input<N>/validation/`.

## Determine whether an artifact was retained

- Read the exact version's manifest to identify the configured scripts,
  generated inputs, and source-file upload patterns.
- Use `import_inputs` to identify files normally uploaded to the version root.
- Use `source_files` to identify files intended for upload under
  `source_files/`.
- GenMCF and validation stages upload their artifacts under `input<N>/genmcf/`
  and `input<N>/validation/`.
- List the exact version's GCS objects to confirm which artifacts are
  available.

A missing object is unavailable for historical debugging. Its absence does not
prove that the runtime never created it.

For artifact fields and generation rules, use the component-owned contracts:

- [Validation framework](../../../../tools/import_validation/README.md)
- [Import Differ](../../../../tools/import_differ/README.md)
- `<IMPORT_REPO>/docs/usage.md` for GenMCF reports and summaries

Do not invent a separate unresolved-MCF location. Report legacy/importer-service
resolved or unresolved objects only when the selected deployment and observed
objects prove that path.

## Historic data

An import can keep frozen data that its scripts no longer produce, such as early
years that the source stopped publishing. A person places that data once, as
resolved MCF, in `<gcs_import_base_uri>/historic/`.

- At the end of each import job, the executor copies every `*.mcf*` file below
  `historic/`, and no other file, to `<version>/historic/genmcf/`. It records
  the copied bytes as `import_stats.historic_data_size` in
  `import_summary.json`.
- The executor configuration field `ingest_historic_data` controls the copy. Its
  repository default is true.
- The version's `graph_path` in `import_summary.json`, by default
  `/*/genmcf/*.mcf*`, covers `historic/genmcf/` together with each
  `input<N>/genmcf/`.
- The job succeeds with a missing or empty `historic/`: it copies nothing and
  records a size of 0. Import Differ and the validation rules run on the
  `input<N>` directories only, so no check reports the gap, and the version
  holds no historic data.
- The folder belongs to one bucket and one `gcs_object_prefix`. An import that
  runs in another environment, moves its manifest directory, or changes its
  import name needs a copy of the folder under the new base before its first run
  there.

To find out whether an import has historic data, list
`<gcs_import_base_uri>/historic/`. To find out whether a version includes it,
read `import_stats.historic_data_size` or list `<version>/historic/genmcf/`.

## Version pointers

- The configured accepted pointer is currently named by
  `storage_version_filename`, whose repository default is
  `latest_version.txt`. It advances only for accepted `STAGING` data.
- A run that fails, or whose candidate is classified `VALIDATION` or `SKIP`,
  does not update it.

Use this repository-defined name for the current support path and verify the
live object. It is an ET artifact convention, not a field selected from the
environment configuration. Do not assume a support request mentioning
`latest.txt` refers to a real object.
