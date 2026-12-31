# Repo lint checks

Lint checks that run in CI in addition to ruff and yapf. Each Python script
uses only the standard library (with no third-party Python dependencies).

`./run_tests.sh -l` runs these checks along with ruff and yapf. In CI, it runs
in the lint step of [cloudbuild.py.yaml](../../cloudbuild.py.yaml).

| # | Check | Script | Mode |
|---:|---|---|---|
| 1 | [absl flags registered on import](#1-absl-flags-registered-on-import) | [absl_flags_lint.py](absl_flags_lint.py) | Blocking |
| 2 | [Provenance MCF validation & manifest parity](#2-provenance-mcf-validation--manifest-parity) | [provenance_mcf_lint.py](provenance_mcf_lint.py) | Blocking |
| 3 | [Code complexity report](#3-code-complexity-report) | [complexity_lint.py](complexity_lint.py) | Informational |

## 1. absl flags registered on import

absl keeps one flag registry per process. If a file defines a flag at module
level, the flag is registered as soon as the file is imported, for example by a
test or by another script. Two files that define a flag with the same name then
can't be imported together: the second import fails with `DuplicateFlagError`.

The check fails if any of these run when a file is imported:

- `flags.DEFINE_*()` calls
- other `absl.flags` functions that need the flag to be defined first, such as
  `flags.mark_flag_as_required()` or `@flags.validator`
- calls to a function that defines flags, such as `_define_flags()`

Code runs on import if it's at module level, including inside module-level
`if`, `try`, `with`, and `for` blocks, and inside class bodies. Code inside
functions or under `if __name__ == '__main__':` doesn't.

### How to fix

Move the flag definitions, and calls like `flags.mark_flag_as_required()`, into
a function. Call it under `if __name__ == '__main__':`, just before `app.run()`.

Before:

```python
from absl import app
from absl import flags

flags.DEFINE_string('input_path', None, 'Input CSV file.')
flags.mark_flag_as_required('input_path')
_FLAGS = flags.FLAGS


def main(_):
    process(_FLAGS.input_path)


if __name__ == '__main__':
    app.run(main)
```

After:

```python
from absl import app
from absl import flags

_FLAGS = flags.FLAGS


def _define_flags():
    flags.DEFINE_string('input_path', None, 'Input CSV file.')
    flags.mark_flag_as_required('input_path')


def main(_):
    process(_FLAGS.input_path)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
```

Running the script works the same as before, and `--help` still lists the
flags. Read flag values only in `main()`, and pass them as arguments to other
functions, so that tests can call those functions without setting flags.

### Files that aren't fixed yet

Files that registered flags on import when this check was added are listed in
`EXCLUDED_FILES` in [absl_flags_lint.py](absl_flags_lint.py), and are skipped.

- When you fix a file, remove it from `EXCLUDED_FILES`. The check fails if a
  listed file no longer registers flags on import, or no longer exists, so the
  list only gets shorter.
- Don't add files to the list. Fix the file instead.

### Running only this check

```bash
# Check the whole repo.
python3 tools/lint/absl_flags_lint.py

# Check specific files or folders.
python3 tools/lint/absl_flags_lint.py path/to/script.py path/to/folder
```

## 2. Provenance MCF validation & manifest parity

Each automated import folder in this repository defines its dataset attribution and refresh metadata in `provenance.mcf` (or `<ImportName>_provenance.mcf`) and wires it into `manifest.json` under `import_inputs[*].node_mcf`.

[provenance_mcf_lint.py](provenance_mcf_lint.py) checks every `*provenance.mcf` and `manifest.json` for:

- Single `Node: dcid:dc/base/<ImportName>` matching filename and `manifest.json` `import_name`
- `typeOf: dcid:Provenance`, valid unquoted `dcid:` enum references, and valid `source` (`dcid:dc/s/...`) and `isPartOf` (`dcid:dc/d/...`) syntax
- Public `https://` URLs with no internal paths (`cachedSourceDataUrl` must use `https://console.cloud.google.com/storage/browser/datacommons_public/`, and `dataTransformationLogic` must point to a directory under `https://github.com/datacommonsorg/data/tree/master/`)
- No automation-owned or internal-only properties (`lastDataRefreshDate` and `latestObservationDate` are forbidden on automated imports and allowed on manual imports with `dcid:NoAutomaticRefresh`; `nextDataRefreshDate`, `dataBuildGroup`, etc. are always forbidden)
- Valid ISO-8601 `sourceReleaseFrequency`, ISO date strings, and 5-field cron expressions
- Bidirectional `manifest.json` `node_mcf` wiring: every referenced `*provenance.mcf` exists and matches `import_name`, every `*provenance.mcf` next to a `manifest.json` is referenced by `node_mcf` (pass the import folder or `manifest.json` so orphan detection runs), and `automaticRefreshSchedule` matches the manifest spec's `cron_schedule` when set

### Legacy exclusion lists

Pre-existing files with missing `source`/`isPartOf`, non-`datacommons_public/` `cachedSourceDataUrl` paths, non-directory `dataTransformationLogic` URLs, or `dataBuildGroup` are temporarily allowlisted in `EXCLUDED_*` sets inside `provenance_mcf_lint.py`. As those files are cleaned up, remove them from the exclusion sets — stale entries cause the check to fail.

### Running only this check

```bash
# Check the whole repo.
python3 tools/lint/provenance_mcf_lint.py

# Check a specific import folder or manifest.
python3 tools/lint/provenance_mcf_lint.py statvar_imports/usa_dol/minimum_wage
```

## 3. Code complexity report

Reports lexical code complexity across repository source files (`.py`, `.go`,
`.sh`, `.R`, `.r`, `.tf`) using [`scc`](https://github.com/boyter/scc).

This check currently runs in **informational** (non-blocking) mode and prints
three Markdown-formatted tables:

- **Summary by language:** Per-language totals (`Files`, `Code Lines`,
  `Total Complexity`, `Cognitive`, and `Complexity / 100 Lines`), including test
  files.
- **Python complexity distribution:** Non-overlapping file counts across five
  severity bands for non-test Python files (shown when Python files are
  present):
  - `> 300`: `Critical`
  - `201 - 300`: `Very High`
  - `151 - 200`: `High`
  - `101 - 150`: `Elevated`
  - `<= 100`: `OK`
- **Top N most complex files:** Ranked worst offenders (default `15`, excluding
  test files matching `*_test.py`, `test_*.py`, and `*_test.go`) with their
  `Level`, `Complexity`, `Cognitive`, `Code Lines`, `Complexity / 100 Lines`,
  and full untruncated `File` path.

Generated protobuf files (`*_pb2.py`) and non-source or fixture directories
(`.git`, `.env`, `.venv`, `venv`, `node_modules`, `__pycache__`, `.ruff_cache`,
`scratch`, `tmp`, `lib`, `bin`, `dc_generated`, `test_data`, `testdata`) are
excluded automatically.

### `scc` dependency

The Python wrapper ([complexity_lint.py](complexity_lint.py)) uses only the
Python standard library, but invokes the external `scc` system CLI binary:

- **Local development:** Install `scc` as a system package (for example,
  `brew install scc`, `go install github.com/boyter/scc/v4@latest`, or from
  [GitHub Releases](https://github.com/boyter/scc/releases)). If `scc` is not
  installed locally, `./run_tests.sh -l` prints install instructions
  (`https://github.com/boyter/scc#install`) and skips the informational report
  (`Complexity=SKIP`) without failing the lint run.
- **CI:** [cloudbuild.py.yaml](../../cloudbuild.py.yaml) temporarily installs a
  pinned Linux `x86_64` `scc` binary in the lint container via
  [install_scc_ci.sh](install_scc_ci.sh), verifying its SHA-256 checksum
  (falling back to `Complexity=SKIP` on transient download errors while failing
  fast on checksum mismatches).

### Metrics and caveats

- **Complexity:** A lexical, file-level count of branching and boolean control
  tokens across the file.
- **Cognitive:** An indentation-weighted complexity estimate that penalizes
  deeply nested control flow more heavily than flat branching.

Because `scc` performs fast lexical scanning at file granularity rather than
AST-based per-function McCabe cyclomatic analysis, large modules with many
small functions accumulate higher file totals, and edge cases inside strings or
comments can differ slightly from an AST parser. Use the report as a directional
signal for identifying modules worth splitting or simplifying.

### Running only this check

```bash
# Report complexity for the whole repo.
python3 tools/lint/complexity_lint.py

# Check specific files or folders.
python3 tools/lint/complexity_lint.py util/ tools/lint/

# Customize top-N count, include test files, or force ANSI colors.
python3 tools/lint/complexity_lint.py --top 25 --include-tests --color always
```

### Future tightening

Once the highest-complexity legacy modules are refactored, this check can be
tightened with a per-file ratchet baseline (similar to `EXCLUDED_FILES` in
[absl_flags_lint.py](absl_flags_lint.py)) so existing files can only move down
in complexity and newly added files stay below an enforced ceiling.
