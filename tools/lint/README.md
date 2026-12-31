# Repo lint checks

Lint checks that run in CI in addition to ruff and yapf. Each Python script
uses only the standard library (with no third-party Python dependencies).

`./run_tests.sh -l` runs these checks along with ruff and yapf. In CI, it runs
in the lint step of [cloudbuild.py.yaml](../../cloudbuild.py.yaml).

| # | Check | Script | Mode |
|---:|---|---|---|
| 1 | [absl flags registered on import](#1-absl-flags-registered-on-import) | [absl_flags_lint.py](absl_flags_lint.py) | Blocking |
| 2 | [Provenance MCF validation & manifest parity](#2-provenance-mcf-validation--manifest-parity) | [provenance_mcf_lint.py](provenance_mcf_lint.py) | Blocking |
| 3 | [Code complexity](#3-code-complexity) | [complexity_lint.py](complexity_lint.py) | Blocking |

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
- Bidirectional `manifest.json` `node_mcf` wiring: every referenced `*provenance.mcf` exists and matches `import_name`, and every `*provenance.mcf` next to a `manifest.json` is referenced by `node_mcf` (pass the import folder or `manifest.json` so orphan detection runs)

### Legacy exclusion lists

Pre-existing files with missing `source`/`isPartOf`, non-`datacommons_public/` `cachedSourceDataUrl` paths, non-directory `dataTransformationLogic` URLs, or `dataBuildGroup` are temporarily allowlisted in `EXCLUDED_*` sets inside `provenance_mcf_lint.py`. As those files are cleaned up, remove them from the exclusion sets — stale entries cause the check to fail.

### Running only this check

```bash
# Check the whole repo.
python3 tools/lint/provenance_mcf_lint.py

# Check a specific import folder or manifest.
python3 tools/lint/provenance_mcf_lint.py statvar_imports/usa_dol/minimum_wage
```

## 3. Code complexity

[complexity_lint.py](complexity_lint.py) uses
[`scc`](https://github.com/boyter/scc) to enforce a per-file lexical complexity
ceiling of ≤ 150 (`MAX_COMPLEXITY`) across all scanned source files (`.py`,
`.go`, `.sh`, `.R`, `.r`, `.tf`), including test files.

In addition to blocking violations, the check prints three Markdown-formatted
summary tables (enforcement includes test files, while the Python distribution
and Top-N tables exclude test files by default):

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
- **Top N most complex files:** Ranked highest-complexity files (default 15)
  with their `Level`, `Complexity`, `Cognitive`, `Code Lines`,
  `Complexity / 100 Lines`, and full untruncated `File` path. Excludes
  `*_test.py`, `test_*.py`, and `*_test.go` unless you pass `--include-tests`.

The check automatically excludes generated protobuf files (`*_pb2.py`) and
non-source or fixture directories (`.git`, `.env`, `.venv`, `venv`,
`node_modules`, `__pycache__`, `.ruff_cache`, `scratch`, `tmp`, `lib`, `bin`,
`dc_generated`, `test_data`, `testdata`).

### Exemptions and one-way ratchet

`EXEMPTED_FILES_BY_CAP` in [complexity_lint.py](complexity_lint.py) lists the 42
existing files over 150 when blocking enforcement began. Each exempted file sits
in a tight 25-point ceiling bucket calculated as `ceil(complexity / 25) * 25`
(for example, 151–175 → 175 and 176–200 → 200).

`EXEMPTED_FILES_BY_CAP` works as a **one-way ratchet**: never add files to it or
raise an existing cap.

The check exits with code `1` on complexity violations or stale ratchet entries.
Resolve each failure mode as follows:

| Failure mode | Required action |
|---|---|
| File exceeds the default limit of 150 per file | Refactor the file to ≤ 150. Do not add it to `EXEMPTED_FILES_BY_CAP`. |
| Exempted file exceeds its bucket cap | Reduce the file to ≤ its bucket cap. Do not raise the cap in `EXEMPTED_FILES_BY_CAP`. |
| Exempted file improves into a lower 25-point bucket | Move the file to its lower 25-point bucket (`ceil(complexity / 25) * 25`) in `EXEMPTED_FILES_BY_CAP`. |
| Exempted file improves to ≤ 150 | Remove the file from `EXEMPTED_FILES_BY_CAP`. |
| Exempted file is deleted or renamed | Remove the stale entry from `EXEMPTED_FILES_BY_CAP`. |

When you pass specific subdirectories or files to `complexity_lint.py`,
missing-file checks apply only to exempted paths under those targets.

### `scc` dependency

[complexity_lint.py](complexity_lint.py) uses only the Python standard library
and invokes the external `scc` CLI binary. CI and local runs handle `scc`
differently:

- **CI:** [cloudbuild.py.yaml](../../cloudbuild.py.yaml) sets `REQUIRE_SCC=true`
  and installs pinned Linux `x86_64` `scc` v4.1.0 via
  [install_scc_ci.sh](install_scc_ci.sh). The installer verifies the SHA-256
  checksum and fails fast on download or checksum errors. If `scc` is missing
  under `REQUIRE_SCC=true`, `./run_tests.sh -l` fails (`Complexity=FAIL`).
- **Local development (missing `scc`):** `./run_tests.sh -l` prints install
  instructions (`https://github.com/boyter/scc#install`) and skips the check
  (`Complexity=SKIP`). Install `scc` as a system package (for example,
  `brew install scc`, `go install github.com/boyter/scc/v4@latest`, or from the
  [`v4.1.0` release](https://github.com/boyter/scc/releases/tag/v4.1.0)).
- **Local development (installed `scc`):** `./run_tests.sh -l` runs the check in
  blocking mode (`Complexity=PASS` or `Complexity=FAIL`). If the local version
  differs from CI's pinned `4.1.0` (`EXPECTED_SCC_VERSION`),
  `complexity_lint.py` prints a non-blocking `WARNING:` to `stderr` because
  scores may differ slightly across versions.

### Metrics and caveats

The check reports two file-level lexical metrics from `scc`:

- **Complexity:** Count of branching and boolean control tokens across the file.
- **Cognitive:** Indentation-weighted estimate that penalizes deeply nested
  control flow more heavily than flat branching.

Because `scc` performs fast lexical scanning at file granularity rather than
AST-based per-function McCabe cyclomatic analysis, large modules with many
small functions accumulate higher totals, and edge cases inside strings or
comments can differ slightly from an AST parser.

#### Known `scc` v4.1.0 raw-string quirk

In `scc` v4.1.0, Python raw strings (`r'...'` or `r"..."`) containing an
escaped quote (`\'` or `\"`) desynchronize `scc`'s Python lexer. Python keeps
the raw string open past `\'` or `\"`, while `scc` closes the string early and
scans subsequent code as string literals, undercounting complexity for the rest
of the file. This bug is untracked upstream on
[`boyter/scc`](https://github.com/boyter/scc) as of v4.1.0.

Three files affected by this bug fall outside `EXEMPTED_FILES_BY_CAP`:

- `statvar_imports/argentina_census/download.py` (`scc` reports 33)
- `statvar_imports/dartmouth_atlas_medicare/download.py` (`scc` reports 0)
- `scripts/us_usda/quickstats/process.py` (`scc` reports 34)

Editing those raw strings, or upgrading `scc` once upstream fixes the lexer,
may expose true complexity > 150 and require refactoring.

### Running only this check

Run [complexity_lint.py](complexity_lint.py) directly to check the whole
repository, target specific paths, or customize the report:

```bash
# Check complexity for the whole repo.
python3 tools/lint/complexity_lint.py

# Check specific files or folders.
python3 tools/lint/complexity_lint.py util/ tools/lint/

# Customize top-N count, include test files in Top-N, or force ANSI colors.
python3 tools/lint/complexity_lint.py --top 25 --include-tests --color always
```
