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
# Runs stat_var_processor.py across the three CDC NORS aggregation levels
# (Transmission Mode, Etiology, and Etiology Status), sharding each level by
# Year across parallel workers so aggregations within YYYY-MM remain exact, and
# merges all outputs atomically into a single CSV, TMCF, and StatVar MCF.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
SV_PROCESSOR="${SV_PROCESSOR:-${SCRIPT_DIR}/../../../tools/statvar_importer/stat_var_processor.py}"
MCF_FILE_UTIL="${SCRIPT_DIR}/../../../tools/statvar_importer/mcf_file_util.py"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
ARTIFACTS_DIR="${ARTIFACTS_DIR:-artifacts/CDC_NORS_NonInfectious}"
STAGED_DIR="${STAGED_DIR:-${ARTIFACTS_DIR}/staged}"
OUTPUT_DIR="${OUTPUT_DIR:-${ARTIFACTS_DIR}/output}"
COUNTERS_DIR="${COUNTERS_DIR:-${ARTIFACTS_DIR}/counters}"
MAX_PARALLEL="${MAX_PARALLEL:-8}"
OUTPUT_STEM="NORS_NonInfectious_Disease"

PASS_NAMES=(
  "nors_transmission_mode"
  "nors_etiology"
  "nors_etiology_status"
)

PASS_SHARD_COUNTS=(3 2 3)

PASS_PVMAPS=(
  "cdc_nors_base_pvmap.csv,State:cdc_nors_places_pvmap.csv"
  "cdc_nors_base_pvmap.csv,State:cdc_nors_places_pvmap.csv,Etiology:cdc_nors_etiology_pvmap.csv"
  "cdc_nors_base_pvmap.csv,State:cdc_nors_places_pvmap.csv,Etiology:cdc_nors_etiology_pvmap.csv,cdc_nors_etiology_status_pvmap.csv"
)

PASS_REQUIRED_PROPS=(
  "measuredProperty,populationType,transmissionMode"
  "measuredProperty,populationType,transmissionMode,etiology"
  "measuredProperty,populationType,transmissionMode,etiology,medicalStatus"
)

for pass_name in "${PASS_NAMES[@]}"; do
  if [[ ! -s "${STAGED_DIR}/${pass_name}.csv" ]]; then
    echo "ERROR: Missing or empty staged input: ${STAGED_DIR}/${pass_name}.csv" >&2
    exit 1
  fi
done

TMP_DIR="$(mktemp -d)"
STAGE_SHARDS_DIR="${TMP_DIR}/shards"
STAGE_PASS_DIR="${TMP_DIR}/passes"
STAGE_OUTPUT_DIR="${TMP_DIR}/output"
STAGE_COUNTERS_DIR="${TMP_DIR}/counters"
mkdir -p "${STAGE_SHARDS_DIR}" "${STAGE_PASS_DIR}" "${STAGE_OUTPUT_DIR}" "${STAGE_COUNTERS_DIR}"

cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

# Cache gs:// existing_statvar_mcf once locally and pre-filter to
# MedicalConditionIncident nodes so parallel workers index ~8.5k relevant
# StatVars instead of ~253k unrelated StatVars.
RESOLVED_STATVAR_MCF="${EXISTING_STATVAR_MCF}"
if [[ -n "${EXISTING_STATVAR_MCF}" ]]; then
  TMP_RAW_STATVAR_MCF="${EXISTING_STATVAR_MCF}"
  if [[ "${EXISTING_STATVAR_MCF}" == gs://* ]]; then
    TMP_RAW_STATVAR_MCF="${TMP_DIR}/existing_statvars_all.mcf"
    echo "Downloading ${EXISTING_STATVAR_MCF} once to ${TMP_RAW_STATVAR_MCF}..."
    "${PYTHON_BIN}" -c '
import sys
sys.path.insert(0, sys.argv[1])
import file_util
file_util.file_copy(sys.argv[2], sys.argv[3])
' "${SCRIPT_DIR}/../../../util" "${EXISTING_STATVAR_MCF}" "${TMP_RAW_STATVAR_MCF}"
    if [[ ! -s "${TMP_RAW_STATVAR_MCF}" ]]; then
      echo "ERROR: Downloaded existing_statvar_mcf is missing or empty: ${TMP_RAW_STATVAR_MCF}" >&2
      exit 1
    fi
  fi
  TMP_FILTERED_MCF="${TMP_DIR}/existing_statvars_filtered.mcf"
  "${PYTHON_BIN}" -c '
import sys
src, dst = sys.argv[1], sys.argv[2]
kept = 0
with open(src, "r", encoding="utf-8") as fin, open(dst, "w", encoding="utf-8") as fout:
    block = []
    for line in fin:
        if line.strip():
            block.append(line)
        else:
            if block and any("MedicalConditionIncident" in l for l in block):
                fout.writelines(block)
                fout.write("\n")
                kept += 1
            block = []
    if block and any("MedicalConditionIncident" in l for l in block):
        fout.writelines(block)
        fout.write("\n")
        kept += 1
print(f"Filtered existing_statvar_mcf to {kept} MedicalConditionIncident nodes.")
' "${TMP_RAW_STATVAR_MCF}" "${TMP_FILTERED_MCF}"
  if [[ ! -s "${TMP_FILTERED_MCF}" ]]; then
    echo "ERROR: Filtered existing_statvar_mcf is empty: ${TMP_FILTERED_MCF}" >&2
    exit 1
  fi
  RESOLVED_STATVAR_MCF="${TMP_FILTERED_MCF}"
fi

# Split each staged CSV by Year into balanced shards so rows with the same
# YYYY-MM observationDate always stay in the same shard for exact #Aggregate sums.
for idx in "${!PASS_NAMES[@]}"; do
  pass_name="${PASS_NAMES[$idx]}"
  num_shards="${PASS_SHARD_COUNTS[$idx]}"
  "${PYTHON_BIN}" -c '
import csv, os, sys
from collections import Counter

src, dst_dir, prefix, num_shards = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
with open(src, "r", encoding="utf-8", newline="") as fin:
    rows = list(csv.reader(fin))
header, data = rows[0], rows[1:]
year_idx = header.index("Year")
year_counts = Counter(r[year_idx] for r in data)
# Greedily balance total rows per shard by assigning whole years.
shard_loads = [0] * num_shards
year_to_shard = {}
for year, cnt in sorted(year_counts.items(), key=lambda kv: (-kv[1], kv[0])):
    target = min(range(num_shards), key=lambda i: shard_loads[i])
    year_to_shard[year] = target
    shard_loads[target] += cnt

buckets = [[] for _ in range(num_shards)]
for r in data:
    buckets[year_to_shard[r[year_idx]]].append(r)

written = 0
for i, bucket in enumerate(buckets):
    if not bucket:
        continue
    out_path = os.path.join(dst_dir, f"{prefix}_shard_{i}.csv")
    with open(out_path, "w", encoding="utf-8", newline="") as fout:
        w = csv.writer(fout)
        w.writerow(header)
        w.writerows(bucket)
    written += 1
print(f"Sharded {prefix}: {len(data)} rows across {written} Year-balanced shard(s) {shard_loads}")
' "${STAGED_DIR}/${pass_name}.csv" "${STAGE_SHARDS_DIR}" "${pass_name}" "${num_shards}"
done

PIDS=()
STEMS=()
ALL_STEMS=()
FAILED=0

wait_for_batch() {
  local i
  for i in "${!PIDS[@]}"; do
    if ! wait "${PIDS[$i]}"; then
      echo "ERROR: stat_var_processor.py failed for ${STEMS[$i]}" >&2
      FAILED=1
    fi
  done
  PIDS=()
  STEMS=()
}

echo "Running stat_var_processor.py across Year-balanced shards (max_parallel=${MAX_PARALLEL})..."

for idx in "${!PASS_NAMES[@]}"; do
  pass_name="${PASS_NAMES[$idx]}"
  pv_map="${PASS_PVMAPS[$idx]}"
  pass_config="${TMP_DIR}/${pass_name}_config.csv"
  cp cdc_nors_statvar_processor_config.csv "${pass_config}"
  printf '\nrequired_statvar_properties,"%s"\n' "${PASS_REQUIRED_PROPS[$idx]}" >> "${pass_config}"
  shopt -s nullglob
  shard_files=("${STAGE_SHARDS_DIR}/${pass_name}_shard_"*.csv)
  shopt -u nullglob
  if [[ ${#shard_files[@]} -eq 0 ]]; then
    echo "ERROR: No shard files generated for ${pass_name}" >&2
    exit 1
  fi

  for shard_path in "${shard_files[@]}"; do
    stem="$(basename "${shard_path}" .csv)"
    inter_dir="${TMP_DIR}/intermediate_${stem}"
    mkdir -p "${inter_dir}"

    cmd=(
      "${PYTHON_BIN}" "${SV_PROCESSOR}"
      --input_data="${shard_path}"
      --pv_map="${pv_map}"
      --config_file="${pass_config}"
      --statvar_dcid_remap_csv=statvar_remap.csv
      --intermediate_dir="${inter_dir}"
      --output_path="${STAGE_PASS_DIR}/${stem}"
      --output_counters="${STAGE_COUNTERS_DIR}/${stem}_counters.csv"
    )
    if [[ -n "${RESOLVED_STATVAR_MCF}" ]]; then
      cmd+=(--existing_statvar_mcf="${RESOLVED_STATVAR_MCF}")
    fi

    echo "Starting ${stem}..."
    "${cmd[@]}" &
    PIDS+=("$!")
    STEMS+=("${stem}")
    ALL_STEMS+=("${stem}")

    if [[ ${#PIDS[@]} -ge ${MAX_PARALLEL} ]]; then
      wait_for_batch
    fi
  done
done

if [[ ${#PIDS[@]} -gt 0 ]]; then
  wait_for_batch
fi

if [[ ${FAILED} -ne 0 ]]; then
  echo "ERROR: One or more CDC NORS StatVar Processor shards failed." >&2
  exit 1
fi

# Verify every shard emitted non-empty CSV and TMCF with identical schemas, then
# consolidate into a single canonical CSV and TMCF for input0.
FIRST_STEM="${ALL_STEMS[0]}"
FIRST_CSV="${STAGE_PASS_DIR}/${FIRST_STEM}.csv"
FIRST_TMCF="${STAGE_PASS_DIR}/${FIRST_STEM}.tmcf"
if [[ ! -s "${FIRST_CSV}" || ! -s "${FIRST_TMCF}" ]]; then
  echo "ERROR: Expected CSV/TMCF missing or empty for ${FIRST_STEM}" >&2
  exit 1
fi

FIRST_HEADER="$(head -n 1 "${FIRST_CSV}")"
sed "s/${FIRST_STEM}/${OUTPUT_STEM}/g" "${FIRST_TMCF}" > "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}.tmcf"
printf "%s\n" "${FIRST_HEADER}" > "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}.csv"

for stem in "${ALL_STEMS[@]}"; do
  shard_csv="${STAGE_PASS_DIR}/${stem}.csv"
  shard_tmcf="${STAGE_PASS_DIR}/${stem}.tmcf"
  if [[ ! -s "${shard_csv}" || ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Expected output CSV/TMCF missing or empty for ${stem}" >&2
    exit 1
  fi
  shard_header="$(head -n 1 "${shard_csv}")"
  if [[ "${shard_header}" != "${FIRST_HEADER}" ]]; then
    echo "ERROR: CSV header mismatch for ${stem}: expected '${FIRST_HEADER}', got '${shard_header}'" >&2
    exit 1
  fi
  if ! diff -u <(sort "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}.tmcf") <(sed "s/${stem}/${OUTPUT_STEM}/g" "${shard_tmcf}" | sort); then
    echo "ERROR: TMCF schema mismatch for ${stem}" >&2
    exit 1
  fi
  tail -n +2 "${shard_csv}" >> "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}.csv"
done

# Fail fast if any cross-pass or cross-shard duplicate observation keys exist.
"${PYTHON_BIN}" -c '
import csv, sys
csv_path = sys.argv[1]
seen = set()
dups = []
with open(csv_path, "r", encoding="utf-8", newline="") as fin:
    reader = csv.DictReader(fin)
    for row_num, row in enumerate(reader, start=2):
        key = (row["observationAbout"], row["observationDate"], row["variableMeasured"])
        if key in seen:
            if len(dups) < 10:
                dups.append((row_num, key))
        else:
            seen.add(key)
if dups:
    print(f"ERROR: Found duplicate (observationAbout, observationDate, variableMeasured) rows in {csv_path}: {dups}", file=sys.stderr)
    sys.exit(1)
print(f"Verified 0 duplicate observation keys across {len(seen)} rows in {csv_path}.")
' "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}.csv"

# Deduplicate any generated StatVar or schema MCF files across shards.
merge_shard_mcfs() {
  local suffix="$1"
  local target_mcf="$2"
  local mcf_files=()
  local f
  shopt -s nullglob
  for f in "${STAGE_PASS_DIR}"/*"${suffix}"; do
    if [[ -s "${f}" ]]; then
      mcf_files+=("${f}")
    fi
  done
  shopt -u nullglob
  if [[ ${#mcf_files[@]} -gt 1 ]]; then
    "${PYTHON_BIN}" "${MCF_FILE_UTIL}" \
      --input_mcf="$(IFS=,; echo "${mcf_files[*]}")" \
      --output_mcf="${target_mcf}.tmp"
    mv "${target_mcf}.tmp" "${target_mcf}"
  elif [[ ${#mcf_files[@]} -eq 1 ]]; then
    cp "${mcf_files[0]}" "${target_mcf}"
  fi
}

merge_shard_mcfs "_stat_vars.mcf" "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}_stat_vars.mcf"
merge_shard_mcfs "_stat_vars_schema.mcf" "${STAGE_OUTPUT_DIR}/${OUTPUT_STEM}_stat_vars_schema.mcf"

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

total_rows=$(( $(wc -l < "${OUTPUT_DIR}/${OUTPUT_STEM}.csv") - 1 ))
echo "Completed CDC NORS StatVar Processor run: ${total_rows} observation rows written to ${OUTPUT_DIR}/${OUTPUT_STEM}.csv"
