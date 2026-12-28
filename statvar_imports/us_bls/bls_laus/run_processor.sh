#!/usr/bin/env bash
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
# Runs stat_var_processor.py in parallel across staged BLS LAUS CSV shards.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
SV_PROCESSOR="${SV_PROCESSOR:-${SCRIPT_DIR}/../../../tools/statvar_importer/stat_var_processor.py}"
MCF_FILE_UTIL="${SCRIPT_DIR}/../../../tools/statvar_importer/mcf_file_util.py"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
STAGED_DIR="${STAGED_DIR:-input_files/staged}"
OUTPUT_DIR="${OUTPUT_DIR:-output_files}"
COUNTERS_DIR="${COUNTERS_DIR:-counters}"
MAX_PARALLEL="${MAX_PARALLEL:-8}"

shopt -s nullglob
SHARDS=("${STAGED_DIR}"/bls_laus_shard_*.csv)
shopt -u nullglob

if [[ ${#SHARDS[@]} -eq 0 ]]; then
  echo "ERROR: No staged shards found in ${STAGED_DIR}/bls_laus_shard_*.csv" >&2
  exit 1
fi

# Stage all worker outputs and temporary downloads inside a unique temporary
# directory so failed runs never leave partial outputs or erase prior runs.
TMP_DIR="$(mktemp -d)"
STAGE_OUTPUT_DIR="${TMP_DIR}/output_files"
STAGE_COUNTERS_DIR="${TMP_DIR}/counters"
mkdir -p "${STAGE_OUTPUT_DIR}" "${STAGE_COUNTERS_DIR}"

cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

# Cache gs:// existing_statvar_mcf once locally so parallel shards do not each
# re-download the ~95 MB stat_vars.mcf file from GCS.
RESOLVED_STATVAR_MCF="${EXISTING_STATVAR_MCF}"
if [[ "${EXISTING_STATVAR_MCF}" == gs://* ]]; then
  TMP_STATVAR_MCF="${TMP_DIR}/existing_statvars.mcf"
  echo "Downloading ${EXISTING_STATVAR_MCF} once to ${TMP_STATVAR_MCF}..."
  "${PYTHON_BIN}" -c '
import sys
sys.path.insert(0, sys.argv[1])
import file_util
file_util.file_copy(sys.argv[2], sys.argv[3])
' "${SCRIPT_DIR}/../../../util" "${EXISTING_STATVAR_MCF}" "${TMP_STATVAR_MCF}"
  if [[ ! -s "${TMP_STATVAR_MCF}" ]]; then
    echo "ERROR: Downloaded existing_statvar_mcf is missing or empty: ${TMP_STATVAR_MCF}" >&2
    exit 1
  fi
  RESOLVED_STATVAR_MCF="${TMP_STATVAR_MCF}"
fi

echo "Running stat_var_processor.py on ${#SHARDS[@]} shard(s) (max_parallel=${MAX_PARALLEL})..."

PIDS=()
STEMS=()
FAILED=0

wait_for_batch() {
  local idx
  for idx in "${!PIDS[@]}"; do
    if ! wait "${PIDS[$idx]}"; then
      echo "ERROR: stat_var_processor.py failed for shard ${STEMS[$idx]}" >&2
      FAILED=1
    fi
  done
  PIDS=()
  STEMS=()
}

for shard_path in "${SHARDS[@]}"; do
  stem="$(basename "${shard_path}" .csv)"
  cmd=(
    "${PYTHON_BIN}" "${SV_PROCESSOR}"
    --input_data="${shard_path}"
    --pv_map=bls_laus_pvmap.csv
    --config_file=bls_laus_metadata.csv
    --output_path="${STAGE_OUTPUT_DIR}/${stem}"
    --output_counters="${STAGE_COUNTERS_DIR}/${stem}_counters.csv"
  )
  if [[ -n "${RESOLVED_STATVAR_MCF}" ]]; then
    cmd+=(--existing_statvar_mcf="${RESOLVED_STATVAR_MCF}")
  fi

  echo "Starting ${stem}..."
  "${cmd[@]}" &
  PIDS+=("$!")
  STEMS+=("${stem}")

  if [[ ${#PIDS[@]} -ge ${MAX_PARALLEL} ]]; then
    wait_for_batch
  fi
done

if [[ ${#PIDS[@]} -gt 0 ]]; then
  wait_for_batch
fi

if [[ ${FAILED} -ne 0 ]]; then
  echo "ERROR: One or more BLS LAUS StatVar Processor shards failed." >&2
  exit 1
fi

# Consolidate the identical per-shard TMCF templates into one canonical TMCF,
# verifying every shard matches before removing per-shard TMCF files.
FIRST_STEM="$(basename "${SHARDS[0]}" .csv)"
FIRST_TMCF="${STAGE_OUTPUT_DIR}/${FIRST_STEM}.tmcf"
if [[ ! -s "${FIRST_TMCF}" ]]; then
  echo "ERROR: Expected TMCF not generated: ${FIRST_TMCF}" >&2
  exit 1
fi
sed "s/${FIRST_STEM}/bls_laus/g" "${FIRST_TMCF}" > "${STAGE_OUTPUT_DIR}/bls_laus.tmcf.tmp"
mv "${STAGE_OUTPUT_DIR}/bls_laus.tmcf.tmp" "${STAGE_OUTPUT_DIR}/bls_laus.tmcf"

for shard_path in "${SHARDS[@]}"; do
  stem="$(basename "${shard_path}" .csv)"
  shard_tmcf="${STAGE_OUTPUT_DIR}/${stem}.tmcf"
  if [[ ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Expected shard TMCF missing or empty: ${shard_tmcf}" >&2
    exit 1
  fi
  if ! diff -u "${STAGE_OUTPUT_DIR}/bls_laus.tmcf" <(sed "s/${stem}/bls_laus/g" "${shard_tmcf}"); then
    echo "ERROR: Shard TMCF schema mismatch for ${stem}" >&2
    exit 1
  fi
  rm -f "${shard_tmcf}"
  if [[ ! -s "${STAGE_OUTPUT_DIR}/${stem}.csv" ]]; then
    echo "ERROR: Expected output CSV missing or empty: ${STAGE_OUTPUT_DIR}/${stem}.csv" >&2
    exit 1
  fi
done

# If multiple shards emitted new StatVar or schema MCF files, deduplicate each
# kind atomically into one canonical MCF file.
dedup_shard_mcfs() {
  local suffix="$1"
  local target_mcf="$2"
  local mcf_files=()
  shopt -s nullglob
  mcf_files=("${STAGE_OUTPUT_DIR}"/*"${suffix}")
  shopt -u nullglob
  if [[ ${#mcf_files[@]} -gt 1 ]]; then
    local tmp_mcf="${target_mcf}.tmp"
    "${PYTHON_BIN}" "${MCF_FILE_UTIL}" \
      --input_mcf="$(IFS=,; echo "${mcf_files[*]}")" \
      --output_mcf="${tmp_mcf}"
    mv "${tmp_mcf}" "${target_mcf}"
    for mcf_file in "${mcf_files[@]}"; do
      if [[ "${mcf_file}" != "${target_mcf}" ]]; then
        rm -f "${mcf_file}"
      fi
    done
  fi
}

dedup_shard_mcfs "_stat_vars.mcf" "${STAGE_OUTPUT_DIR}/bls_laus_stat_vars.mcf"
dedup_shard_mcfs "_stat_vars_schema.mcf" "${STAGE_OUTPUT_DIR}/bls_laus_stat_vars_schema.mcf"

# Promote verified staged outputs and counters only after all shards succeed.
promote_dir() {
  local src_dir="$1"
  local dest_dir="$2"
  local dest_parent
  dest_parent="$(dirname "${dest_dir}")"
  mkdir -p "${dest_parent}"
  local new_dir="${dest_dir}.new.$$"
  local old_dir="${dest_dir}.old.$$"
  rm -rf "${new_dir}" "${old_dir}"
  cp -a "${src_dir}" "${new_dir}"
  if [[ -d "${dest_dir}" ]]; then
    mv "${dest_dir}" "${old_dir}"
  fi
  mv "${new_dir}" "${dest_dir}"
  rm -rf "${old_dir}"
}

promote_dir "${STAGE_OUTPUT_DIR}" "${OUTPUT_DIR}"
promote_dir "${STAGE_COUNTERS_DIR}" "${COUNTERS_DIR}"

echo "Per-shard StatVar Processor summary:"
for shard_path in "${SHARDS[@]}"; do
  stem="$(basename "${shard_path}" .csv)"
  rows=$(( $(wc -l < "${OUTPUT_DIR}/${stem}.csv") - 1 ))
  echo "  ${stem}: ${rows} observation rows"
done
echo "Completed BLS LAUS StatVar Processor run."
