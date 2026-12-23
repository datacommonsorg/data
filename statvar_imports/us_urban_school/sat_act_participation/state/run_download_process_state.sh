#!/bin/bash
# Copyright 2025 Google LLC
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
#
# Downloads legacy state SAT/ACT workbooks (2012-2021) and biennial CRDC
# public-use SAT/ACT school CSVs (2022+), aggregates CRDC school CSVs into
# state/national staged CSVs, and runs StatVar Processor into output_files_state/.

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
cd "${SCRIPT_DIR}"

OUTPUT_DIR="output_files_state"
OUTPUT_STAGING_DIR="${OUTPUT_DIR}.staging.$$"
OUTPUT_PREV_DIR="${OUTPUT_DIR}.prev.$$"
COUNTERS_DIR="counters"
TMP_EXISTING_MCF="$(mktemp "${TMPDIR:-/tmp}/sat_act_existing_svs.XXXXXX.mcf")"
TMP_INTERMEDIATE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/sat_act_svp_tmp.XXXXXX")"

cleanup() {
  rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}" "${TMP_EXISTING_MCF}" "${TMP_INTERMEDIATE_DIR}"
}
trap cleanup EXIT

# 1. Download raw legacy Excel workbooks and raw CRDC school CSVs.
python3 download_statelevel.py
echo "--- Download complete ---"

# 2. Aggregate raw CRDC school CSVs (2022+) to state & national staged CSVs.
python3 preprocess_statelevel.py
echo "--- Preprocessing complete ---"

# 3. Copy existing StatVars MCF once to avoid repeated ~90 MB GCS downloads.
python3 - "${REPO_ROOT}" "${TMP_EXISTING_MCF}" <<'PY'
import sys

repo_root, dst = sys.argv[1], sys.argv[2]
sys.path.insert(0, f"{repo_root}/util")
from file_util import file_copy

file_copy("gs://unresolved_mcf/scripts/statvar/stat_vars.mcf", dst)
PY

if [[ ! -s "${TMP_EXISTING_MCF}" ]]; then
  echo "ERROR: Failed to copy existing StatVars MCF to ${TMP_EXISTING_MCF}" >&2
  exit 1
fi

# 4. Run StatVar Processor on legacy Excel workbooks and staged CRDC CSVs into
# a staging directory before publishing output_files_state/ atomically.
rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}" "${COUNTERS_DIR}"
mkdir -p "${OUTPUT_STAGING_DIR}" "${COUNTERS_DIR}"

inputs=(
  input_files_state/*_sat_act_participation.xlsx
  staged_inputs/*_sat_act_participation.csv
)
if [[ "${#inputs[@]}" -eq 0 ]]; then
  echo "ERROR: No input files found to process." >&2
  exit 1
fi

processed_count=0
for input_file in "${inputs[@]}"; do
  filename="$(basename "${input_file}")"
  year="${filename%%_*}"
  output_path="${OUTPUT_STAGING_DIR}/output_${year}"
  counters_path="${COUNTERS_DIR}/output_${year}_counters.csv"

  echo "Processing file: ${input_file} (year=${year})"
  python3 "${REPO_ROOT}/tools/statvar_importer/stat_var_processor.py" \
    --input_data="${input_file}" \
    --pv_map=config/SATorACT_Participation_pvmap.csv \
    --config_file=config/SATorACT_Participation_metadata.csv \
    --output_path="${output_path}" \
    --output_counters="${counters_path}" \
    --intermediate_dir="${TMP_INTERMEDIATE_DIR}/${year}" \
    --existing_statvar_mcf="${TMP_EXISTING_MCF}"

  if [[ ! -s "${output_path}.csv" ]]; then
    echo "ERROR: Expected non-empty output CSV at ${output_path}.csv" >&2
    exit 1
  fi
  processed_count=$((processed_count + 1))
done

echo "--- All ${processed_count} files processed ---"

if [[ -d "${OUTPUT_DIR}" ]]; then
  mv "${OUTPUT_DIR}" "${OUTPUT_PREV_DIR}"
fi
mv "${OUTPUT_STAGING_DIR}" "${OUTPUT_DIR}"
rm -rf "${OUTPUT_PREV_DIR}"
