# Import Automation Executor

This directory contains code for the executor of the import automation system,
which runs user scripts, generates CSVs and MCFs, and imports them to the Data
Commons knowledge graph using the importer.

## Running locally

Authenticate with GCP first: `gcloud auth application-default login`

Run `./run_import.sh -h` to run an import locally, inside Docker, or on Cloud Batch.

## Local Executor

Run `. run_local_executor.sh --help` for usage.

## Running Tests

```
. run_test.sh
```
