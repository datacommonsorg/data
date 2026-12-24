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
# Downloads legacy state SAT/ACT workbooks (2012-2021) and CRDC school CSVs
# (2022+), aggregates CRDC CSVs to state/national staged CSVs, and runs
# StatVar Processor into output_files_state/.

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
cd "${SCRIPT_DIR}"

OUTPUT_DIR="output_files_state"
STAGING_DIR="${OUTPUT_DIR}.staging.$$"
PREV_DIR="${OUTPUT_DIR}.prev.$$"
COUNTERS_DIR="counters"
TMP_MCF="$(mktemp "${TMPDIR:-/tmp}/sat_act_existing_svs.XXXXXX.mcf")"
TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/sat_act_svp.XXXXXX")"
trap 'rm -rf "${STAGING_DIR}" "${PREV_DIR}" "${TMP_MCF}" "${TMP_WORK}"' EXIT

python3 download_statelevel.py
python3 preprocess_statelevel.py

# Cache existing StatVars MCF once to avoid repeated ~90 MB GCS downloads.
python3 -c 'import sys; sys.path.insert(0, sys.argv[1] + "/util"); from file_util import file_copy; file_copy("gs://unresolved_mcf/scripts/statvar/stat_vars.mcf", sys.argv[2])' \
  "${REPO_ROOT}" "${TMP_MCF}"
[[ -s "${TMP_MCF}" ]] || { echo "ERROR: Failed to fetch stat_vars.mcf" >&2; exit 1; }

rm -rf "${STAGING_DIR}" "${PREV_DIR}" "${COUNTERS_DIR}"
mkdir -p "${STAGING_DIR}" "${COUNTERS_DIR}"

inputs=(input_files_state/*_sat_act_participation.xlsx staged_inputs/*_sat_act_participation.csv)
[[ "${#inputs[@]}" -gt 0 ]] || { echo "ERROR: No input files found." >&2; exit 1; }

for input_file in "${inputs[@]}"; do
  year="$(basename "${input_file}")"
  year="${year%%_*}"
  output_path="${STAGING_DIR}/output_${year}"
  echo "Processing ${input_file} (year=${year})"
  python3 "${REPO_ROOT}/tools/statvar_importer/stat_var_processor.py" \
    --input_data="${input_file}" \
    --pv_map=config/SATorACT_Participation_pvmap.csv \
    --config_file=config/SATorACT_Participation_metadata.csv \
    --output_path="${output_path}" \
    --output_counters="${COUNTERS_DIR}/output_${year}_counters.csv" \
    --intermediate_dir="${TMP_WORK}/${year}" \
    --existing_statvar_mcf="${TMP_MCF}"
  [[ -s "${output_path}.csv" ]] || { echo "ERROR: Empty ${output_path}.csv" >&2; exit 1; }
done

if [[ -d "${OUTPUT_DIR}" ]]; then
  mv "${OUTPUT_DIR}" "${PREV_DIR}"
fi
if ! mv "${STAGING_DIR}" "${OUTPUT_DIR}"; then
  if [[ -d "${PREV_DIR}" ]]; then
    mv "${PREV_DIR}" "${OUTPUT_DIR}" || true
  fi
  exit 1
fi
rm -rf "${PREV_DIR}"
