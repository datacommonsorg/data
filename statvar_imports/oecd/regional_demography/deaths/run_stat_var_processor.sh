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
# Runs StatVar Processor in parallel shards (partitioned by REF_AREA) for
# OECDRegionalDemography_Deaths and merges the shard CSV, TMCF, and MCF
# outputs atomically into artifacts/OECDRegionalDemography_Deaths/output/.

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
cd "${SCRIPT_DIR}"

RUN_DIR="artifacts/OECDRegionalDemography_Deaths"
INPUT_CSV="${RUN_DIR}/input_files/REGION_DEMOGR_death_5Y.csv"
EXISTING_STATVAR_MCF="${RUN_DIR}/existing_stat_vars.mcf"
SHARDS_DIR="${RUN_DIR}/shards"
SHARD_OUTPUT_DIR="${RUN_DIR}/shard_output"
OUTPUT_DIR="${RUN_DIR}/output"
OUTPUT_STAGING_DIR="${RUN_DIR}/output.staging.$$"
OUTPUT_PREV_DIR="${RUN_DIR}/output.prev.$$"
COUNTERS_DIR="${RUN_DIR}/counters"
LOGS_DIR="${RUN_DIR}/logs"
OUTPUT_STEM="OECD_deaths_cleaned"
WORKERS="${SVP_WORKERS:-5}"
RECORDS_PER_SHARD=1150000

cleanup_staging() {
  if [[ ! -d "${OUTPUT_DIR}" && -d "${OUTPUT_PREV_DIR}" ]]; then
    mv "${OUTPUT_PREV_DIR}" "${OUTPUT_DIR}" || true
  fi
  rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}"
}
trap cleanup_staging EXIT

if [[ ! -s "${INPUT_CSV}" ]]; then
  echo "ERROR: Input CSV not found or empty: ${INPUT_CSV}" >&2
  exit 1
fi

# 0. Verify input CSV header positions and non-empty data rows via download_data.
PYTHONPATH="${REPO_ROOT}" python3 - "${INPUT_CSV}" <<'PY'
import sys
from statvar_imports.oecd.regional_demography.deaths import download_data

try:
    download_data.validate_downloaded_csv(sys.argv[1])
except RuntimeError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(1)
PY

mkdir -p "${RUN_DIR}"

# 1. Copy existing StatVars once to avoid repeated 90 MB GCS reads per worker.
python3 - "${REPO_ROOT}" "${EXISTING_STATVAR_MCF}" <<'PY'
import sys
repo_root, dst = sys.argv[1], sys.argv[2]
sys.path.insert(0, f"{repo_root}/util")
from file_util import file_copy
file_copy("gs://unresolved_mcf/scripts/statvar/stat_vars.mcf", dst)
PY

if [[ ! -s "${EXISTING_STATVAR_MCF}" ]]; then
  echo "ERROR: Failed to copy existing StatVars MCF to ${EXISTING_STATVAR_MCF}" >&2
  exit 1
fi

# 2. Split input CSV by REF_AREA so all rows for a place land in one shard.
rm -rf "${SHARDS_DIR}"
mkdir -p "${SHARDS_DIR}"
PYTHONPATH="${REPO_ROOT}:${REPO_ROOT}/util" \
  python3 "${REPO_ROOT}/util/file_sharder.py" \
    --shard_input="${INPUT_CSV}" \
    --shard_output="${SHARDS_DIR}/part@.csv" \
    --shard_key="REF_AREA" \
    --records_per_shard="${RECORDS_PER_SHARD}"

shard_inputs=("${SHARDS_DIR}"/part-*.csv)
if [[ "${#shard_inputs[@]}" -eq 0 ]]; then
  echo "ERROR: file_sharder.py produced no shards in ${SHARDS_DIR}" >&2
  exit 1
fi

# 3. Run StatVar Processor workers in parallel; redirect logs to avoid PTY throttling.
rm -rf "${SHARD_OUTPUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}"
mkdir -p "${SHARD_OUTPUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}"

printf '%s\0' "${shard_inputs[@]}" | xargs -0 -P "${WORKERS}" -I{} bash -ec '
  shard_path="$1"
  repo_root="$2"
  existing_mcf="$3"
  shard_out_dir="$4"
  counters_dir="$5"
  logs_dir="$6"
  name="$(basename "${shard_path}" .csv)"
  if ! python3 "${repo_root}/tools/statvar_importer/stat_var_processor.py" \
    --input_data="${shard_path}" \
    --pv_map=oecd_deaths_pvmap.csv,REF_AREA:../oecd_places_pvmap.csv \
    --config_file=oecd_deaths_statvar_processor_config.csv \
    --existing_statvar_mcf="${existing_mcf}" \
    --output_path="${shard_out_dir}/${name}" \
    --output_counters="${counters_dir}/${name}_counters.csv" \
    > "${logs_dir}/${name}.log" 2>&1; then
    echo "ERROR: stat_var_processor.py failed for shard ${name}. Tail of ${logs_dir}/${name}.log:" >&2
    tail -n 100 "${logs_dir}/${name}.log" >&2 || true
    exit 255
  fi
' _ {} "${REPO_ROOT}" "${EXISTING_STATVAR_MCF}" "${SHARD_OUTPUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}"

# 4. Merge shard CSV, TMCF, and any non-empty StatVar/schema MCF files in a
# staging directory before publishing OUTPUT_DIR atomically.
rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}"
mkdir -p "${OUTPUT_STAGING_DIR}"

shard_csvs=("${SHARD_OUTPUT_DIR}"/part-*.csv)
if [[ "${#shard_csvs[@]}" -ne "${#shard_inputs[@]}" ]]; then
  echo "ERROR: Expected ${#shard_inputs[@]} shard CSV outputs in ${SHARD_OUTPUT_DIR}, found ${#shard_csvs[@]}" >&2
  exit 1
fi

first="${shard_csvs[0]}"
expected_header="$(head -n 1 "${first}")"
printf '%s\n' "${expected_header}" > "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv"
for f in "${shard_csvs[@]}"; do
  shard_header="$(head -n 1 "${f}")"
  if [[ "${shard_header}" != "${expected_header}" ]]; then
    echo "ERROR: Shard CSV header mismatch in ${f} (expected ${expected_header}, got ${shard_header})" >&2
    exit 1
  fi
  tail -n +2 "${f}" >> "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv"
done

first_stem="$(basename "${first%.csv}")"
sed "s|:${first_stem}->|:${OUTPUT_STEM}->|g" "${first%.csv}.tmcf" \
  > "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.tmcf"

merge_mcf_files() {
  local output_mcf="$1"
  shift
  if [[ "$#" -eq 0 ]]; then
    return 0
  fi
  PYTHONPATH="${REPO_ROOT}:${REPO_ROOT}/tools/statvar_importer:${REPO_ROOT}/util" \
    python3 - "${output_mcf}" "$@" <<'PY'
import sys
from counters import Counters
import mcf_file_util

output_mcf, input_mcfs = sys.argv[1], sys.argv[2:]
counters = Counters()
nodes = mcf_file_util.load_mcf_nodes(input_mcfs, counters=counters)
merge_errors = counters.get_counter('error-mcf-node-merge')
if merge_errors:
    print(
        f'ERROR: {merge_errors} conflicting MCF node merge(s) while building {output_mcf}',
        file=sys.stderr,
    )
    sys.exit(1)
nodes = {
    dcid: pvs
    for dcid, pvs in nodes.items()
    if dcid and isinstance(pvs, dict) and (pvs.get('Node') or pvs.get('dcid'))
}
if nodes:
    mcf_file_util.write_mcf_nodes(
        [nodes], output_mcf, ignore_comments=True, sort=True)
PY
}

sv_mcfs=()
for f in "${SHARD_OUTPUT_DIR}"/*_stat_vars.mcf; do
  if [[ -s "${f}" ]]; then
    sv_mcfs+=("${f}")
  fi
done
if [[ "${#sv_mcfs[@]}" -gt 0 ]]; then
  merge_mcf_files "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}_stat_vars.mcf" "${sv_mcfs[@]}"
fi

schema_mcfs=()
for f in "${SHARD_OUTPUT_DIR}"/*_stat_vars_schema.mcf; do
  if [[ -s "${f}" ]]; then
    schema_mcfs+=("${f}")
  fi
done
if [[ "${#schema_mcfs[@]}" -gt 0 ]]; then
  merge_mcf_files "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}_stat_vars_schema.mcf" "${schema_mcfs[@]}"
fi

if [[ ! -s "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv" || ! -s "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.tmcf" ]]; then
  echo "ERROR: Merged CSV or TMCF is missing or empty in ${OUTPUT_STAGING_DIR}" >&2
  exit 1
fi
if ! awk 'NR>1 && /[^[:space:]]/ {found=1; exit 0} END {exit (found ? 0 : 1)}' \
  "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv"; then
  echo "ERROR: Merged CSV has no observation rows in ${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv" >&2
  exit 1
fi

if [[ -d "${OUTPUT_DIR}" ]]; then
  mv "${OUTPUT_DIR}" "${OUTPUT_PREV_DIR}"
fi
mv "${OUTPUT_STAGING_DIR}" "${OUTPUT_DIR}"
rm -rf "${OUTPUT_PREV_DIR}" "${SHARDS_DIR}" "${SHARD_OUTPUT_DIR}"
