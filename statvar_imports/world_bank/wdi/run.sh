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
# Sharded StatVar Processor runner for WorldDevelopmentIndicators.
# Partitions downloaded per-country CSV files into 12 Country-Code-disjoint
# batches processed in parallel, conditionally processes any Excel (.xls/.xlsx)
# fallback files with their own config, validates shard outputs, and atomically
# publishes artifacts/WorldDevelopmentIndicators/output/WorldBank.{csv,tmcf}
# plus any generated StatVar/schema MCFs.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON="${PYTHON_BIN}"
elif [[ -x "${REPO_ROOT}/.env/bin/python" ]]; then
  PYTHON="${REPO_ROOT}/.env/bin/python"
else
  PYTHON="python3"
fi

SV_PROCESSOR="${REPO_ROOT}/tools/statvar_importer/stat_var_processor.py"
RUN_DIR="artifacts/WorldDevelopmentIndicators"
CSV_INPUT_DIR="${RUN_DIR}/input_files/csv"
XLS_INPUT_DIR="${RUN_DIR}/input_files/xls"
SHARD_OUT_DIR="${RUN_DIR}/shard_output"
OUTPUT_DIR="${RUN_DIR}/output"
STAGING_DIR="${RUN_DIR}/output.staging.$$"
PREV_OUTPUT_DIR="${RUN_DIR}/output.prev.$$"
COUNTERS_DIR="${RUN_DIR}/counters"
LOGS_DIR="${RUN_DIR}/logs"
INTERMEDIATE_DIR="${RUN_DIR}/intermediate"
EXISTING_STATVAR_GCS="${EXISTING_STATVAR_MCF:-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
LOCAL_STATVAR_MCF="${RUN_DIR}/stat_vars.mcf"
LOCAL_STATVAR_TMP="${LOCAL_STATVAR_MCF}.tmp.$$"

NUM_SHARDS="${NUM_SHARDS:-12}"
MAX_WORKERS="${MAX_WORKERS:-6}"

validate_positive_int() {
  local name="$1"
  local val="$2"
  if [[ ! "${val}" =~ ^[1-9][0-9]*$ ]]; then
    echo "ERROR: ${name} must be a positive integer, got '${val}'." >&2
    exit 1
  fi
}

validate_positive_int "NUM_SHARDS" "${NUM_SHARDS}"
validate_positive_int "MAX_WORKERS" "${MAX_WORKERS}"

cleanup() {
  rm -rf "${INTERMEDIATE_DIR}" "${STAGING_DIR}" "${LOCAL_STATVAR_TMP}" "${PREV_OUTPUT_DIR}"
}
trap cleanup EXIT

rm -rf "${SHARD_OUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}" "${INTERMEDIATE_DIR}" "${STAGING_DIR}"
mkdir -p "${SHARD_OUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}" "${INTERMEDIATE_DIR}"

# Always copy existing StatVars MCF fresh into a temp file and atomically move
# it into place so parallel workers share one complete, up-to-date local copy.
if [[ "${EXISTING_STATVAR_GCS}" == gs://* ]]; then
  echo "Copying ${EXISTING_STATVAR_GCS} to ${LOCAL_STATVAR_MCF} ..."
  gcloud storage cp --verbosity=error "${EXISTING_STATVAR_GCS}" "${LOCAL_STATVAR_TMP}"
  if [[ ! -s "${LOCAL_STATVAR_TMP}" ]]; then
    echo "ERROR: Downloaded ${EXISTING_STATVAR_GCS} is empty." >&2
    exit 1
  fi
  mv -f "${LOCAL_STATVAR_TMP}" "${LOCAL_STATVAR_MCF}"
  STATVAR_MCF_PATH="${LOCAL_STATVAR_MCF}"
else
  if [[ ! -s "${EXISTING_STATVAR_GCS}" ]]; then
    echo "ERROR: Existing StatVar MCF not found or empty: ${EXISTING_STATVAR_GCS}" >&2
    exit 1
  fi
  STATVAR_MCF_PATH="${EXISTING_STATVAR_GCS}"
fi

shopt -s nullglob
all_csv_dir_files=()
if [[ -d "${CSV_INPUT_DIR}" ]]; then
  for p in "${CSV_INPUT_DIR}"/*; do
    [[ -f "$p" ]] && all_csv_dir_files+=("$p")
  done
fi
all_xls_dir_files=()
if [[ -d "${XLS_INPUT_DIR}" ]]; then
  for p in "${XLS_INPUT_DIR}"/*; do
    [[ -f "$p" ]] && all_xls_dir_files+=("$p")
  done
fi
csv_files=("${CSV_INPUT_DIR}"/API_*_DS2_*.csv)
xls_files=("${XLS_INPUT_DIR}"/*.xls "${XLS_INPUT_DIR}"/*.xlsx)
shopt -u nullglob

if (( ${#csv_files[@]} != ${#all_csv_dir_files[@]} )); then
  echo "ERROR: Unmatched files in ${CSV_INPUT_DIR} (matched ${#csv_files[@]} of ${#all_csv_dir_files[@]})." >&2
  exit 1
fi
if (( ${#xls_files[@]} != ${#all_xls_dir_files[@]} )); then
  echo "ERROR: Unmatched files in ${XLS_INPUT_DIR} (matched ${#xls_files[@]} of ${#all_xls_dir_files[@]})." >&2
  exit 1
fi
if (( ${#csv_files[@]} == 0 && ${#xls_files[@]} == 0 )); then
  echo "ERROR: No WDI input files found in ${CSV_INPUT_DIR} or ${XLS_INPUT_DIR}." >&2
  exit 1
fi

for p in "${csv_files[@]+"${csv_files[@]}"}" "${xls_files[@]+"${xls_files[@]}"}"; do
  if [[ "$p" == *,* ]]; then
    echo "ERROR: Input filename contains a comma (incompatible with --input_data): $p" >&2
    exit 1
  fi
done

# Sort CSV files deterministically and partition into NUM_SHARDS disjoint batches.
# Each file holds one country (Country Code), so rows sharing
# (StatVar, observationAbout, observationDate) always stay in the same shard.
declare -a sorted_csvs=()
declare -a shard_lists=()
for (( i=0; i<NUM_SHARDS; i++ )); do
  shard_lists[i]=""
done

if (( ${#csv_files[@]} > 0 )); then
  mapfile -t sorted_csvs < <(printf '%s\n' "${csv_files[@]}" | sort)
  for idx in "${!sorted_csvs[@]}"; do
    bucket=$(( idx % NUM_SHARDS ))
    if [[ -z "${shard_lists[bucket]}" ]]; then
      shard_lists[bucket]="${sorted_csvs[idx]}"
    else
      shard_lists[bucket]="${shard_lists[bucket]},${sorted_csvs[idx]}"
    fi
  done
fi

run_shard() {
  local shard_name="$1"
  local input_list="$2"
  local config_file="$3"
  local shard_dir="${SHARD_OUT_DIR}/${shard_name}"
  mkdir -p "${shard_dir}"

  "${PYTHON}" "${SV_PROCESSOR}" \
    --input_data="${input_list}" \
    --pv_map="wdi_pvmap.csv,wdi_places_pvmap.csv" \
    --config_file="${config_file}" \
    --existing_statvar_mcf="${STATVAR_MCF_PATH}" \
    --output_path="${shard_dir}/WorldBank" \
    --output_counters="${COUNTERS_DIR}/${shard_name}_counters.csv" \
    > "${LOGS_DIR}/${shard_name}.log" 2>&1
}

pids=()
shard_names=()

launch_job() {
  while (( $(jobs -rp | wc -l) >= MAX_WORKERS )); do
    wait -n || true
  done
  run_shard "$@" &
  pids+=($!)
  shard_names+=("$1")
}

if (( ${#sorted_csvs[@]} > 0 )); then
  echo "Launching up to ${NUM_SHARDS} CSV shards (${#sorted_csvs[@]} files) with ${MAX_WORKERS} workers ..."
  for (( i=0; i<NUM_SHARDS; i++ )); do
    if [[ -n "${shard_lists[i]}" ]]; then
      shard_id=$(printf "shard_%02d" $(( i + 1 )))
      launch_job "${shard_id}" "${shard_lists[i]}" "wdi_csv_statvar_processor_config.csv"
    fi
  done
fi

if (( ${#xls_files[@]} > 0 )); then
  mapfile -t sorted_xls < <(printf '%s\n' "${xls_files[@]}" | sort)
  xls_input_list=$(IFS=,; echo "${sorted_xls[*]}")
  echo "Launching Excel fallback shard (${#sorted_xls[@]} files) ..."
  launch_job "xls_fallback" "${xls_input_list}" "wdi_xls_statvar_processor_config.csv"
fi

failed=0
for i in "${!pids[@]}"; do
  if ! wait "${pids[i]}"; then
    echo "ERROR: Shard ${shard_names[i]} failed. Tail of ${LOGS_DIR}/${shard_names[i]}.log:" >&2
    tail -n 30 "${LOGS_DIR}/${shard_names[i]}.log" >&2 || true
    failed=1
  fi
done

if (( failed != 0 )); then
  exit 1
fi

# Verify every launched shard produced a non-empty CSV (>1 line) and matching
# header/TMCF before staging final outputs.
expected_shards=${#shard_names[@]}
if (( expected_shards == 0 )); then
  echo "ERROR: No shards were launched." >&2
  exit 1
fi

mapfile -t sorted_shard_names < <(printf '%s\n' "${shard_names[@]}" | sort)
sorted_shard_csvs=()
sorted_shard_tmcfs=()
non_empty_sv_mcfs=()
non_empty_schema_mcfs=()

for shard_name in "${sorted_shard_names[@]}"; do
  shard_csv="${SHARD_OUT_DIR}/${shard_name}/WorldBank.csv"
  shard_tmcf="${SHARD_OUT_DIR}/${shard_name}/WorldBank.tmcf"
  if [[ ! -s "${shard_csv}" || ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Shard ${shard_name} missing expected WorldBank.csv or WorldBank.tmcf." >&2
    exit 1
  fi
  line_count=$(wc -l < "${shard_csv}")
  if (( line_count <= 1 )); then
    echo "ERROR: Shard ${shard_name} produced 0 observation rows (${shard_csv})." >&2
    exit 1
  fi
  sorted_shard_csvs+=("${shard_csv}")
  sorted_shard_tmcfs+=("${shard_tmcf}")

  shard_sv_mcf="${SHARD_OUT_DIR}/${shard_name}/WorldBank_stat_vars.mcf"
  if [[ -s "${shard_sv_mcf}" ]] && grep -qE '^(Node|dcid):' "${shard_sv_mcf}"; then
    non_empty_sv_mcfs+=("${shard_sv_mcf}")
  fi
  shard_schema_mcf="${SHARD_OUT_DIR}/${shard_name}/WorldBank_stat_vars_schema.mcf"
  if [[ -s "${shard_schema_mcf}" ]] && grep -qE '^(Node|dcid):' "${shard_schema_mcf}"; then
    non_empty_schema_mcfs+=("${shard_schema_mcf}")
  fi
done

if (( ${#sorted_shard_csvs[@]} != expected_shards || ${#sorted_shard_tmcfs[@]} != expected_shards )); then
  echo "ERROR: Shard output count mismatch (expected ${expected_shards}, got ${#sorted_shard_csvs[@]} CSVs and ${#sorted_shard_tmcfs[@]} TMCFs)." >&2
  exit 1
fi

expected_header=$(head -n 1 "${sorted_shard_csvs[0]}")
expected_tmcf="${sorted_shard_tmcfs[0]}"
for i in "${!sorted_shard_csvs[@]}"; do
  header=$(head -n 1 "${sorted_shard_csvs[i]}")
  if [[ "${header}" != "${expected_header}" ]]; then
    echo "ERROR: CSV header mismatch in ${sorted_shard_csvs[i]}." >&2
    exit 1
  fi
  if ! cmp -s "${sorted_shard_tmcfs[i]}" "${expected_tmcf}"; then
    echo "ERROR: TMCF mismatch in ${sorted_shard_tmcfs[i]} vs ${expected_tmcf}." >&2
    exit 1
  fi
done

# Merge MCF nodes while dropping standalone comment-header entries (which
# mcf_file_util.py CLI otherwise turns into property-less local nodes).
merge_mcf_files() {
  local out_file="$1"
  shift
  "${PYTHON}" - "${REPO_ROOT}/tools/statvar_importer" "${out_file}" "$@" <<'EOF'
import sys

svp_dir, out_file, *in_files = sys.argv[1:]
sys.path.insert(0, svp_dir)
import mcf_file_util

nodes = mcf_file_util.load_mcf_nodes(in_files)
valid_nodes = {
    dcid: pvs
    for dcid, pvs in nodes.items()
    if dcid and ('Node' in pvs or 'dcid' in pvs)
}
if valid_nodes:
    mcf_file_util.write_mcf_nodes(
        [valid_nodes], out_file, ignore_comments=True, sort=True)
EOF
}

mkdir -p "${STAGING_DIR}"
printf '%s\n' "${expected_header}" > "${STAGING_DIR}/WorldBank.csv"
for f in "${sorted_shard_csvs[@]}"; do
  tail -n +2 "$f" >> "${STAGING_DIR}/WorldBank.csv"
done
cp "${expected_tmcf}" "${STAGING_DIR}/WorldBank.tmcf"

if (( ${#non_empty_sv_mcfs[@]} > 0 )); then
  merge_mcf_files "${STAGING_DIR}/WorldBank_stat_vars.mcf" "${non_empty_sv_mcfs[@]}"
fi
if (( ${#non_empty_schema_mcfs[@]} > 0 )); then
  merge_mcf_files "${STAGING_DIR}/WorldBank_stat_vars_schema.mcf" "${non_empty_schema_mcfs[@]}"
fi

# Atomically publish staged outputs and clean up intermediate shard outputs.
rm -rf "${PREV_OUTPUT_DIR}"
if [[ -d "${OUTPUT_DIR}" ]]; then
  mv "${OUTPUT_DIR}" "${PREV_OUTPUT_DIR}"
fi
mv "${STAGING_DIR}" "${OUTPUT_DIR}"
rm -rf "${PREV_OUTPUT_DIR}" "${SHARD_OUT_DIR}"

echo "Merged ${#sorted_shard_csvs[@]} shards into ${OUTPUT_DIR}/WorldBank.csv ($(wc -l < "${OUTPUT_DIR}/WorldBank.csv") lines)."
