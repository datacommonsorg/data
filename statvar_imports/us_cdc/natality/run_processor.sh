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
# Runs stat_var_processor.py in parallel across staged CDC Wonder Natality
# country, state, and county CSV shards, consolidates county outputs, and
# atomically promotes output/ and counters/.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
SV_PROCESSOR="${SV_PROCESSOR:-${SCRIPT_DIR}/../../../tools/statvar_importer/stat_var_processor.py}"
MCF_FILE_UTIL="${SCRIPT_DIR}/../../../tools/statvar_importer/mcf_file_util.py"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
STAGED_DIR="${STAGED_DIR:-input_files/staged}"
OUTPUT_DIR="${OUTPUT_DIR:-output}"
COUNTERS_DIR="${COUNTERS_DIR:-counters}"
MAX_PARALLEL="${MAX_PARALLEL:-14}"

COUNTRY_INPUT="${STAGED_DIR}/country.csv"
STATE_INPUT="${STAGED_DIR}/state.csv"

shopt -s nullglob
COUNTY_SHARDS=("${STAGED_DIR}"/county_shard_*.csv)
shopt -u nullglob

if [[ ! -s "${COUNTRY_INPUT}" ]]; then
  echo "ERROR: Missing or empty staged country input: ${COUNTRY_INPUT}" >&2
  exit 1
fi
if [[ ! -s "${STATE_INPUT}" ]]; then
  echo "ERROR: Missing or empty staged state input: ${STATE_INPUT}" >&2
  exit 1
fi
if [[ ${#COUNTY_SHARDS[@]} -eq 0 ]]; then
  echo "ERROR: No staged county shards found in ${STAGED_DIR}/county_shard_*.csv" >&2
  exit 1
fi

TMP_DIR="$(mktemp -d)"
STAGE_OUTPUT_DIR="${TMP_DIR}/output"
STAGE_COUNTERS_DIR="${TMP_DIR}/counters"
mkdir -p "${STAGE_OUTPUT_DIR}" "${STAGE_COUNTERS_DIR}"

cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

# Cache gs:// existing_statvar_mcf once locally so parallel workers do not each
# re-download the ~90 MB stat_vars.mcf file from GCS.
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

ALL_INPUTS=("${COUNTRY_INPUT}" "${STATE_INPUT}" "${COUNTY_SHARDS[@]}")
echo "Running stat_var_processor.py on ${#ALL_INPUTS[@]} staged input(s) (max_parallel=${MAX_PARALLEL})..."

PIDS=()
STEMS=()
FAILED=0

wait_for_batch() {
  local idx
  for idx in "${!PIDS[@]}"; do
    if ! wait "${PIDS[$idx]}"; then
      echo "ERROR: stat_var_processor.py failed for ${STEMS[$idx]}" >&2
      FAILED=1
    fi
  done
  PIDS=()
  STEMS=()
}

for input_path in "${ALL_INPUTS[@]}"; do
  stem="$(basename "${input_path}" .csv)"
  cmd=(
    "${PYTHON_BIN}" "${SV_PROCESSOR}"
    --input_data="${input_path}"
    --pv_map=cdcwonder_natality_pvmap.csv
    --config_file=cdcwonder_natality_metadata.csv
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
  echo "ERROR: One or more CDC Wonder Natality StatVar Processor workers failed." >&2
  exit 1
fi

# Verify country and state outputs exist and are non-empty.
for prefix in country state; do
  if [[ ! -s "${STAGE_OUTPUT_DIR}/${prefix}.csv" || ! -s "${STAGE_OUTPUT_DIR}/${prefix}.tmcf" ]]; then
    echo "ERROR: Expected ${prefix} output CSV/TMCF missing or empty." >&2
    exit 1
  fi
done

# Consolidate county shard TMCFs into one canonical county.tmcf after verifying
# every shard produced an identical schema, and concatenate shard CSVs into
# output/county.csv.
FIRST_STEM="$(basename "${COUNTY_SHARDS[0]}" .csv)"
FIRST_TMCF="${STAGE_OUTPUT_DIR}/${FIRST_STEM}.tmcf"
if [[ ! -s "${FIRST_TMCF}" ]]; then
  echo "ERROR: Expected county shard TMCF not generated: ${FIRST_TMCF}" >&2
  exit 1
fi
sed "s/${FIRST_STEM}/county/g" "${FIRST_TMCF}" > "${STAGE_OUTPUT_DIR}/county.tmcf.tmp"
mv "${STAGE_OUTPUT_DIR}/county.tmcf.tmp" "${STAGE_OUTPUT_DIR}/county.tmcf"

COUNTY_CSV_TMP="${STAGE_OUTPUT_DIR}/county.csv.tmp"
head -n 1 "${STAGE_OUTPUT_DIR}/${FIRST_STEM}.csv" > "${COUNTY_CSV_TMP}"

for shard_path in "${COUNTY_SHARDS[@]}"; do
  stem="$(basename "${shard_path}" .csv)"
  shard_tmcf="${STAGE_OUTPUT_DIR}/${stem}.tmcf"
  shard_csv="${STAGE_OUTPUT_DIR}/${stem}.csv"
  if [[ ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Expected county shard TMCF missing or empty: ${shard_tmcf}" >&2
    exit 1
  fi
  if ! diff -u "${STAGE_OUTPUT_DIR}/county.tmcf" <(sed "s/${stem}/county/g" "${shard_tmcf}"); then
    echo "ERROR: County shard TMCF schema mismatch for ${stem}" >&2
    exit 1
  fi
  if [[ ! -s "${shard_csv}" ]]; then
    echo "ERROR: Expected county shard CSV missing or empty: ${shard_csv}" >&2
    exit 1
  fi
  tail -n +2 "${shard_csv}" >> "${COUNTY_CSV_TMP}"
  rm -f "${shard_tmcf}" "${shard_csv}"
done
mv "${COUNTY_CSV_TMP}" "${STAGE_OUTPUT_DIR}/county.csv"

# If multiple county shards emitted new StatVar or schema MCF files, deduplicate
# each kind atomically into one canonical county MCF file.
dedup_county_mcfs() {
  local suffix="$1"
  local target_mcf="$2"
  local mcf_files=()
  shopt -s nullglob
  mcf_files=("${STAGE_OUTPUT_DIR}"/county_shard_*"${suffix}")
  shopt -u nullglob
  if [[ ${#mcf_files[@]} -gt 1 ]]; then
    local tmp_mcf="${target_mcf}.tmp"
    "${PYTHON_BIN}" "${MCF_FILE_UTIL}" \
      --input_mcf="$(IFS=,; echo "${mcf_files[*]}")" \
      --output_mcf="${tmp_mcf}"
    mv "${tmp_mcf}" "${target_mcf}"
    rm -f "${mcf_files[@]}"
  elif [[ ${#mcf_files[@]} -eq 1 ]]; then
    mv "${mcf_files[0]}" "${target_mcf}"
  fi
}

dedup_county_mcfs "_stat_vars.mcf" "${STAGE_OUTPUT_DIR}/county_stat_vars.mcf"
dedup_county_mcfs "_stat_vars_schema.mcf" "${STAGE_OUTPUT_DIR}/county_stat_vars_schema.mcf"

# Promote verified staged outputs and counters atomically.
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

echo "StatVar Processor output summary:"
for prefix in country state county; do
  rows=$(( $(wc -l < "${OUTPUT_DIR}/${prefix}.csv") - 1 ))
  echo "  ${prefix}.csv: ${rows} observation rows"
done
echo "Completed CDC Wonder Natality StatVar Processor run."
