#!/bin/bash
# Copyright 2026 Google LLC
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
# Runs stat_var_processor.py in parallel across independent yearly SAHIE CSVs
# (input_files/sahie_*.csv) with bounded concurrency, then merges shard outputs
# into output_files/census_sahie.{csv,tmcf} (and optional *_stat_vars*.mcf).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
SV_PROCESSOR="${SV_PROCESSOR:-${REPO_ROOT}/tools/statvar_importer/stat_var_processor.py}"
INPUT_DIR="${INPUT_DIR:-input_files}"
INPUT_GLOB="${INPUT_GLOB:-sahie_*.csv}"
TMP_OUTPUT_DIR="${TMP_OUTPUT_DIR:-tmp_output}"
COUNTERS_DIR="${COUNTERS_DIR:-counters}"
OUTPUT_DIR="${OUTPUT_DIR:-output_files}"
PV_MAP="${PV_MAP:-census_sahie_pv_map.csv}"
CONFIG_FILE="${CONFIG_FILE:-census_sahie_metadata.csv}"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
MAX_PARALLEL="${MAX_PARALLEL:-8}"

if ! [[ "${MAX_PARALLEL}" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: MAX_PARALLEL must be a positive integer, got '${MAX_PARALLEL}'." >&2
  exit 1
fi

cleanup() {
  rm -rf "${TMP_OUTPUT_DIR}"
}
trap cleanup EXIT

rm -rf "${TMP_OUTPUT_DIR}" "${COUNTERS_DIR}" "${OUTPUT_DIR}"
mkdir -p "${TMP_OUTPUT_DIR}" "${COUNTERS_DIR}" "${OUTPUT_DIR}"

shopt -s nullglob
input_csvs=("${INPUT_DIR}"/${INPUT_GLOB})
if (( ${#input_csvs[@]} == 0 )); then
  echo "ERROR: No input CSV files found matching '${INPUT_DIR}/${INPUT_GLOB}'." >&2
  exit 1
fi

# Sort deterministically so merged CSV row order is reproducible across runs.
IFS=$'\n' input_csvs=($(printf '%s\n' "${input_csvs[@]}" | sort))
unset IFS

echo "Found ${#input_csvs[@]} SAHIE input CSV(s) to process (MAX_PARALLEL=${MAX_PARALLEL})."

# Download the shared StatVar MCF once locally before spawning workers to avoid
# redundant ~90 MiB GCS downloads per yearly shard.
LOCAL_STATVAR_MCF="${EXISTING_STATVAR_MCF}"
if [[ "${EXISTING_STATVAR_MCF}" == gs://* ]]; then
  LOCAL_STATVAR_MCF="${TMP_OUTPUT_DIR}/stat_vars.mcf"
  echo "Copying ${EXISTING_STATVAR_MCF} once to ${LOCAL_STATVAR_MCF}..."
  python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from file_util import file_copy
file_copy(sys.argv[2], sys.argv[3])
' "${REPO_ROOT}/util" "${EXISTING_STATVAR_MCF}" "${LOCAL_STATVAR_MCF}"
  if [[ ! -s "${LOCAL_STATVAR_MCF}" ]]; then
    echo "ERROR: Downloaded StatVar MCF '${LOCAL_STATVAR_MCF}' is missing or empty." >&2
    exit 1
  fi
fi

process_shard() {
  local input_csv="$1"
  local stem
  stem="$(basename "${input_csv}" .csv)"
  local start_sec=$SECONDS

  local sv_args=()
  if [[ -n "${LOCAL_STATVAR_MCF}" ]]; then
    sv_args+=("--existing_statvar_mcf=${LOCAL_STATVAR_MCF}")
  fi

  echo "Starting stat_var_processor for ${input_csv} -> ${TMP_OUTPUT_DIR}/${stem}"
  python3 "${SV_PROCESSOR}" \
    --input_data="${input_csv}" \
    --pv_map="${PV_MAP}" \
    --config_file="${CONFIG_FILE}" \
    "${sv_args[@]}" \
    --output_path="${TMP_OUTPUT_DIR}/${stem}" \
    --output_counters="${COUNTERS_DIR}/${stem}_counters.csv"

  local shard_csv="${TMP_OUTPUT_DIR}/${stem}.csv"
  local shard_tmcf="${TMP_OUTPUT_DIR}/${stem}.tmcf"
  if [[ ! -s "${shard_csv}" ]]; then
    echo "ERROR: Shard CSV missing or empty: ${shard_csv}" >&2
    return 1
  fi
  if (( $(wc -l < "${shard_csv}") <= 1 )); then
    echo "ERROR: Shard CSV has no observation rows: ${shard_csv}" >&2
    return 1
  fi
  if [[ ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Shard TMCF missing or empty: ${shard_tmcf}" >&2
    return 1
  fi

  local elapsed=$((SECONDS - start_sec))
  echo "Finished ${input_csv} in ${elapsed}s."
  grep -E "output-svobs-csv-rows|generated-unique-statvars|dropped-output-statvars-mcf|error-unresolved-place" \
    "${COUNTERS_DIR}/${stem}_counters.csv" || true
}

kill_remaining_jobs() {
  local bg_pids
  bg_pids="$(jobs -p || true)"
  if [[ -n "${bg_pids}" ]]; then
    local pid
    for pid in ${bg_pids}; do
      if command -v pkill >/dev/null 2>&1; then
        pkill -TERM -P "${pid}" 2>/dev/null || true
      fi
      kill "${pid}" 2>/dev/null || true
    done
    wait ${bg_pids} 2>/dev/null || true
  fi
}

active_jobs=0
failed=0

for input_csv in "${input_csvs[@]}"; do
  process_shard "${input_csv}" &
  (( active_jobs++ )) || true

  if (( active_jobs >= MAX_PARALLEL )); then
    if ! wait -n; then
      echo "ERROR: A stat_var_processor shard failed; aborting remaining workers." >&2
      failed=1
      kill_remaining_jobs
      break
    fi
    (( active_jobs-- )) || true
  fi
done

if (( failed == 0 )); then
  while (( active_jobs > 0 )); do
    if ! wait -n; then
      echo "ERROR: A stat_var_processor shard failed; aborting remaining workers." >&2
      failed=1
      kill_remaining_jobs
      break
    fi
    (( active_jobs-- )) || true
  done
fi

if (( failed != 0 )); then
  exit 1
fi

echo "All ${#input_csvs[@]} shard(s) completed; merging outputs..."

merged_stage_dir="${TMP_OUTPUT_DIR}/merged"
mkdir -p "${merged_stage_dir}"

first_stem="$(basename "${input_csvs[0]}" .csv)"
first_csv="${TMP_OUTPUT_DIR}/${first_stem}.csv"
first_tmcf="${TMP_OUTPUT_DIR}/${first_stem}.tmcf"
expected_header="$(head -n 1 "${first_csv}")"

staged_csv="${merged_stage_dir}/census_sahie.csv"
staged_tmcf="${merged_stage_dir}/census_sahie.tmcf"

# Normalize TMCF table name from the shard stem (e.g., sahie_2018) to
# census_sahie so it matches output_files/census_sahie.csv identically to
# single-process stat_var_processor.py output.
sed "s|:${first_stem}->|:census_sahie->|g" "${first_tmcf}" > "${staged_tmcf}"
if ! grep -q "Node: E:census_sahie->E0" "${staged_tmcf}"; then
  echo "ERROR: Failed to normalize table name in ${staged_tmcf}." >&2
  exit 1
fi

printf '%s\n' "${expected_header}" > "${staged_csv}"
for input_csv in "${input_csvs[@]}"; do
  stem="$(basename "${input_csv}" .csv)"
  shard_csv="${TMP_OUTPUT_DIR}/${stem}.csv"
  shard_tmcf="${TMP_OUTPUT_DIR}/${stem}.tmcf"
  shard_header="$(head -n 1 "${shard_csv}")"
  if [[ "${shard_header}" != "${expected_header}" ]]; then
    echo "ERROR: Header mismatch in ${shard_csv}: got '${shard_header}', expected '${expected_header}'." >&2
    exit 1
  fi
  if ! diff -q "${staged_tmcf}" <(sed "s|:${stem}->|:census_sahie->|g" "${shard_tmcf}") >/dev/null; then
    echo "ERROR: Normalized TMCF mismatch in ${shard_tmcf} vs ${staged_tmcf}." >&2
    exit 1
  fi
  tail -n +2 "${shard_csv}" >> "${staged_csv}"
done

merge_mcf_files() {
  local input_glob="$1"
  local output_mcf="$2"
  # Merge MCF files via mcf_file_util while dropping comment-only header blocks
  # (which otherwise serialize as empty `Node: l:<file>/<md5>` nodes).
  python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
import mcf_file_util
nodes = mcf_file_util.load_mcf_nodes(sys.argv[2])
real_nodes = {
    k: v for k, v in nodes.items()
    if k and ("Node" in v or "dcid" in v)
}
if real_nodes:
    mcf_file_util.write_mcf_nodes(
        [real_nodes], sys.argv[3], mode="w", ignore_comments=True, sort=True)
    print(f"Merged {len(real_nodes)} MCF node(s) into {sys.argv[3]}.")
' "${REPO_ROOT}/tools/statvar_importer" "${input_glob}" "${output_mcf}"
}

# Merge StatVar MCF only if at least one shard produced new StatVars
# (when all StatVars exist in existing_statvar_mcf, no shard writes *_stat_vars.mcf).
statvar_mcfs=("${TMP_OUTPUT_DIR}"/*_stat_vars.mcf)
if (( ${#statvar_mcfs[@]} > 0 )); then
  merge_mcf_files "${TMP_OUTPUT_DIR}/*_stat_vars.mcf" \
    "${merged_stage_dir}/census_sahie_stat_vars.mcf"
fi

# Merge schema MCF only if produced by any shard.
schema_mcfs=("${TMP_OUTPUT_DIR}"/*_stat_vars_schema.mcf)
if (( ${#schema_mcfs[@]} > 0 )); then
  merge_mcf_files "${TMP_OUTPUT_DIR}/*_stat_vars_schema.mcf" \
    "${merged_stage_dir}/census_sahie_stat_vars_schema.mcf"
fi

# Publish merged artifacts atomically into OUTPUT_DIR only after all merges
# and consistency checks succeed.
mv "${merged_stage_dir}"/* "${OUTPUT_DIR}/"
rm -rf "${TMP_OUTPUT_DIR}"

merged_csv="${OUTPUT_DIR}/census_sahie.csv"
merged_tmcf="${OUTPUT_DIR}/census_sahie.tmcf"
total_rows=$(( $(wc -l < "${merged_csv}") - 1 ))
echo "Merged ${total_rows} observation row(s) into ${merged_csv} and ${merged_tmcf}."
