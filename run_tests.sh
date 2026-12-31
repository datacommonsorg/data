#!/bin/bash

# Copyright 2020 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set -e

# Top-level folders whose unit tests are run with `unittest discover`.
# Lint and format checks run on the whole repo instead (see run_py_lint_*), so
# new Python folders are checked without having to be added here.
PYTHON_FOLDERS="util/ tools/ import-automation/executor import-automation/workflow scripts/ agents/common/ statvar_imports/"

# Allow overriding via environment; default to false when unset.
PYTHON_REQUIREMENTS_INSTALLED="${PYTHON_REQUIREMENTS_INSTALLED:-false}"
REQUIRE_SCC="${REQUIRE_SCC:-false}"

function setup_python {
  if [[ "$PYTHON_REQUIREMENTS_INSTALLED" = false ]]
  then
    python3 -m venv .env
    source .env/bin/activate
    echo "Installing Python requirements"
    if ! command -v uv &> /dev/null; then
      echo "Installing uv"
      pip3 install uv -q
    fi
    echo "Using uv for package installation"
    uv pip install --torch-backend cpu -r requirements_all.txt -q
    PYTHON_REQUIREMENTS_INSTALLED=true
  else
    if [ -f ".env/bin/activate" ]; then
      source .env/bin/activate
    fi
  fi
}

# Fixes lint
function run_py_lint_fix {
  setup_python
  echo "#### Fixing Python lint (ruff)"
  # Applies only safe fixes; remaining issues are reported for manual fixes.
  ruff check --fix . || true
  echo "#### Fixing Python code"
  yapf -r -i -p --style=google .
}

function run_ruff_lint {
  echo ""
  echo "#### [1/5] Ruff lint ($(ruff --version) | ruff.toml)"
  local start=$SECONDS
  local ruff_files
  ruff_files=$(ruff check --show-files . 2>/dev/null | wc -l | tr -d ' ')
  local ruff_out
  local ruff_rc=0
  ruff_out=$(ruff check .) || ruff_rc=$?
  if [[ $ruff_rc -eq 0 ]]; then
    echo "Checked ${ruff_files} files, 0 failed ($((SECONDS - start))s)."
    return 0
  fi
  if [[ -n "$ruff_out" ]]; then
    printf '%s\n' "$ruff_out"
  fi
  if [[ $ruff_rc -eq 1 ]]; then
    ruff check --statistics --quiet . || true
    echo "Checked ${ruff_files} files, lint errors found ($((SECONDS - start))s)."
    echo "ERROR: Fix lint errors (some can be fixed by running ./run_tests.sh -f)" >&2
  else
    echo "ERROR: ruff failed with exit code ${ruff_rc} ($((SECONDS - start))s)." >&2
  fi
  return "$ruff_rc"
}

function run_yapf_lint {
  echo ""
  echo "#### [2/5] YAPF format ($(yapf --version) | style: google | .yapfignore)"
  local start=$SECONDS
  if yapf -r --diff -p --style=google .; then
    echo "YAPF format check passed ($((SECONDS - start))s)."
    return 0
  fi
  echo "YAPF format check failed ($((SECONDS - start))s)."
  echo "ERROR: Fix formatting errors by running ./run_tests.sh -f" >&2
  return 1
}

function run_absl_flags_lint {
  echo ""
  echo "#### [3/5] absl flags lint (no module-level flag definitions)"
  PYTHONUNBUFFERED=1 python3 tools/lint/absl_flags_lint.py
}

function run_provenance_mcf_lint {
  echo ""
  echo "#### [4/5] Provenance MCF lint (schema, public URLs, manifest parity)"
  PYTHONUNBUFFERED=1 python3 tools/lint/provenance_mcf_lint.py
}

function is_scc_required {
  [[ "$REQUIRE_SCC" = "true" || "$REQUIRE_SCC" = "1" ]]
}

function run_complexity_lint {
  echo ""
  if ! command -v scc >/dev/null 2>&1; then
    echo "#### [5/5] Code complexity (scc | max 150 per file, 25-pt ratchet)"
    if is_scc_required; then
      echo "ERROR: 'scc' is required (REQUIRE_SCC=${REQUIRE_SCC}) but is not installed (see https://github.com/boyter/scc#install)." >&2
    else
      echo "Skipping code complexity check: 'scc' is not installed (see https://github.com/boyter/scc#install)."
    fi
    return 127
  fi
  local scc_version
  scc_version=$(scc --version 2>/dev/null | head -n 1 || true)
  echo "#### [5/5] Code complexity (${scc_version:-scc} | max 150 per file, 25-pt ratchet)"
  PYTHONUNBUFFERED=1 python3 tools/lint/complexity_lint.py
}

# Tests Python code style
function run_py_lint_test {
  setup_python
  local total_start=$SECONDS
  local failed=0
  local ruff_status="PASS"
  local yapf_status="PASS"
  local absl_flags_status="PASS"
  local provenance_mcf_status="PASS"
  local complexity_status="PASS"

  echo "### Running lint checks"

  if ! run_ruff_lint; then
    ruff_status="FAIL"
    failed=1
  fi
  if ! run_yapf_lint; then
    yapf_status="FAIL"
    failed=1
  fi
  if ! run_absl_flags_lint; then
    absl_flags_status="FAIL"
    failed=1
  fi
  if ! run_provenance_mcf_lint; then
    provenance_mcf_status="FAIL"
    failed=1
  fi
  local complexity_rc=0
  run_complexity_lint || complexity_rc=$?
  if [[ $complexity_rc -eq 127 ]] && ! is_scc_required; then
    complexity_status="SKIP"
  elif [[ $complexity_rc -ne 0 ]]; then
    complexity_status="FAIL"
    failed=1
  fi

  echo ""
  echo "### Lint summary ($((SECONDS - total_start))s total): Ruff=${ruff_status}, YAPF=${yapf_status}, absl_flags=${absl_flags_status}, provenance_mcf=${provenance_mcf_status}, Complexity=${complexity_status}"
  if [[ $failed -ne 0 ]]; then
    echo "ERROR: One or more lint checks failed." >&2
    exit 1
  fi
}

# Run Python tests. Requires folder to run tests in specified in $1.
function run_py_test {
  if [ $# -eq 0 ]
  then
    echo "Please specify a folder to run tests in"
    exit 1
  fi
  setup_python
  echo "#### Testing Python code in $1"
  python3 -m unittest discover -v -s $1 -p *_test.py >/dev/null
}

function run_all_py_tests {
  for FOLDER in $PYTHON_FOLDERS
  do
    run_py_test $FOLDER
  done
}

function help {
  echo "Usage: $0 -rpluaf"
  echo "-r       Install Python requirements"
  echo "-l       Run lint checks for Python code, Provenance MCF files, and code complexity"
  echo "-p       Run Python tests in specified folder, e.g. ./run_tests.sh -p util"
  echo "-u       Run all Python unit tests"
  echo "-a       Run all checks (unit tests and lint)"
  echo "-f       Fix lint"
  exit 1
}

while getopts rp:lusiaf OPTION; do
  case $OPTION in
    r)
        echo "### Installing Python requirements"
        setup_python
        ;;
    l)
        run_py_lint_test
        ;;
    p)
        echo "### Running Python tests in ${OPTARG}"
        run_py_test ${OPTARG}
        ;;
    u)
        echo "### Running all Python unit tests"
        run_all_py_tests
        ;;
    f)
        echo "### Fixing lint errors"
        run_py_lint_fix
        ;;
    a)
        echo "### Running all checks (unit tests and lint)"
        run_all_py_tests
        run_py_lint_test
        ;;
    *)
        help
    esac
done

if [ $OPTIND -eq 1 ]
then
  help
fi
