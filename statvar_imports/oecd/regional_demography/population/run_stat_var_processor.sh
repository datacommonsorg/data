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
# OECDRegionalDemography_Population and merges the shard CSV, TMCF, and MCF
# outputs atomically into artifacts/OECDRegionalDemography_Population/output/.

set -euo pipefail
shopt -s nullglob

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
cd "${SCRIPT_DIR}"

RUN_DIR="artifacts/OECDRegionalDemography_Population"
INPUT_CSV="${RUN_DIR}/input_files/REGION_DEMOGR_population.csv"
EXISTING_STATVAR_MCF="${RUN_DIR}/existing_stat_vars.mcf"
SHARDS_DIR="${RUN_DIR}/shards"
SHARD_OUTPUT_DIR="${RUN_DIR}/shard_output"
OUTPUT_DIR="${RUN_DIR}/output"
OUTPUT_STAGING_DIR="${RUN_DIR}/output.staging.$$"
OUTPUT_PREV_DIR="${RUN_DIR}/output.prev.$$"
COUNTERS_DIR="${RUN_DIR}/counters"
LOGS_DIR="${RUN_DIR}/logs"
OUTPUT_STEM="OECD_population_cleaned"
WORKERS="${SVP_WORKERS:-6}"
RECORDS_PER_SHARD=1400000

cleanup_staging() {
  rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}"
}
trap cleanup_staging EXIT

if [[ ! -s "${INPUT_CSV}" ]]; then
  echo "ERROR: Input CSV not found or empty: ${INPUT_CSV}" >&2
  exit 1
fi

# 0. Verify input CSV header positions match oecd_population_statvar_processor_config.csv
# (`input_columns,23` and `mapped_columns,"9,15,17,19"`).
python3 - "${INPUT_CSV}" <<'PY'
import csv
import sys

expected = {
    1: "STRUCTURE",
    9: "REF_AREA",
    15: "AGE",
    17: "SEX",
    19: "UNIT_MEASURE",
    21: "TIME_PERIOD",
    23: "OBS_VALUE",
}
path = sys.argv[1]
with open(path, "r", encoding="utf-8-sig", errors="replace") as fp:
    first_line = fp.readline()
header = next(csv.reader([first_line]), [])
mismatches = [
    f"col {idx}: expected {name!r}, got {(header[idx - 1].strip() if len(header) >= idx else '<missing>')!r}"
    for idx, name in expected.items()
    if len(header) < idx or header[idx - 1].strip() != name
]
if mismatches:
    print(
        f"ERROR: Input CSV header mismatch in {path}: {'; '.join(mismatches)}",
        file=sys.stderr,
    )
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
    --pv_map=oecd_population_pvmap.csv,REF_AREA:../oecd_places_pvmap.csv \
    --config_file=oecd_population_statvar_processor_config.csv \
    --existing_statvar_mcf="${existing_mcf}" \
    --output_path="${shard_out_dir}/${name}" \
    --output_counters="${counters_dir}/${name}_counters.csv" \
    > "${logs_dir}/${name}.log" 2>&1; then
    echo "ERROR: stat_var_processor.py failed for shard ${name}. Tail of ${logs_dir}/${name}.log:" >&2
    tail -n 100 "${logs_dir}/${name}.log" >&2 || true
    exit 1
  fi
' _ {} "${REPO_ROOT}" "${EXISTING_STATVAR_MCF}" "${SHARD_OUTPUT_DIR}" "${COUNTERS_DIR}" "${LOGS_DIR}"

# 4. Merge shard CSV, TMCF, and any non-empty StatVar/schema MCF files in a
# staging directory before publishing OUTPUT_DIR atomically.
rm -rf "${OUTPUT_STAGING_DIR}" "${OUTPUT_PREV_DIR}"
mkdir -p "${OUTPUT_STAGING_DIR}"

shard_csvs=("${SHARD_OUTPUT_DIR}"/part-*.csv)
if [[ "${#shard_csvs[@]}" -eq 0 ]]; then
  echo "ERROR: No shard CSV outputs found to merge in ${SHARD_OUTPUT_DIR}" >&2
  exit 1
fi

first="${shard_csvs[0]}"
head -n 1 "${first}" > "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv"
for f in "${shard_csvs[@]}"; do
  tail -n +2 "${f}" >> "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv"
done

first_stem="$(basename "${first%.csv}")"
sed "s|:${first_stem}->|:${OUTPUT_STEM}->|g" "${first%.csv}.tmcf" \
  > "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.tmcf"

sv_mcfs=()
for f in "${SHARD_OUTPUT_DIR}"/*_stat_vars.mcf; do
  if [[ -s "${f}" ]]; then
    sv_mcfs+=("${f}")
  fi
done
if [[ "${#sv_mcfs[@]}" -gt 0 ]]; then
  python3 "${REPO_ROOT}/tools/statvar_importer/mcf_file_util.py" \
    --input_mcf="$(IFS=,; echo "${sv_mcfs[*]}")" \
    --output_mcf="${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}_stat_vars.mcf"
fi

schema_mcfs=()
for f in "${SHARD_OUTPUT_DIR}"/*_stat_vars_schema.mcf; do
  if [[ -s "${f}" ]]; then
    schema_mcfs+=("${f}")
  fi
done
if [[ "${#schema_mcfs[@]}" -gt 0 ]]; then
  python3 "${REPO_ROOT}/tools/statvar_importer/mcf_file_util.py" \
    --input_mcf="$(IFS=,; echo "${schema_mcfs[*]}")" \
    --output_mcf="${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}_stat_vars_schema.mcf"
fi

if [[ ! -s "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.csv" || ! -s "${OUTPUT_STAGING_DIR}/${OUTPUT_STEM}.tmcf" ]]; then
  echo "ERROR: Merged CSV or TMCF is missing or empty in ${OUTPUT_STAGING_DIR}" >&2
  exit 1
fi

if [[ -d "${OUTPUT_DIR}" ]]; then
  mv "${OUTPUT_DIR}" "${OUTPUT_PREV_DIR}"
fi
mv "${OUTPUT_STAGING_DIR}" "${OUTPUT_DIR}"
rm -rf "${OUTPUT_PREV_DIR}" "${SHARDS_DIR}" "${SHARD_OUTPUT_DIR}"
