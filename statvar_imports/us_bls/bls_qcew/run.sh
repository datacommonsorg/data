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
# Shards extracted BLS QCEW CSVs (input_files/extracted/{quarter,annual}/*/*.csv)
# by 2-character area_fips prefix via util/file_sharder.py, then runs
# stat_var_processor.py in parallel across the shards with bounded concurrency.
#
# Why a wrapper script is used instead of stat_var_processor.py --parallelism:
#   stat_var_processor.py's parallel_process() calls task.get() inside the loop
#   that submits tasks, so shards execute sequentially. Running per-shard
#   processes here with bounded concurrency and largest-first ordering keeps
#   wall-clock time bounded by the largest state shard (Texas, FIPS 48) while
#   downloading the shared existing StatVar MCFs from GCS only once.
#
# Per-shard CSVs are intentionally kept separate (output/<prefix>_<freq>_<year>.csv)
# rather than merged into a single multi-tens-of-GB file so the downstream
# genmcf tool can process them in parallel across threads. A single normalized
# output/bls_qcew.tmcf and deduplicated output/bls_qcew_stat_vars*.mcf (only
# when new nodes are produced) are published alongside them.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
FILE_SHARDER="${FILE_SHARDER:-${REPO_ROOT}/util/file_sharder.py}"
SV_PROCESSOR="${SV_PROCESSOR:-${REPO_ROOT}/tools/statvar_importer/stat_var_processor.py}"
EXTRACTED_DIR="${EXTRACTED_DIR:-input_files/extracted}"
SHARDS_DIR="${SHARDS_DIR:-input_files/shards}"
TMP_OUTPUT_DIR="${TMP_OUTPUT_DIR:-tmp_output}"
COUNTERS_DIR="${COUNTERS_DIR:-counters}"
OUTPUT_DIR="${OUTPUT_DIR:-output}"
QUARTER_PV_MAP="${QUARTER_PV_MAP:-qcew_pvmap_quarter.csv}"
ANNUAL_PV_MAP="${ANNUAL_PV_MAP:-qcew_pvmap_annual.csv}"
CONFIG_FILE="${CONFIG_FILE:-qcew_common_metadata.csv}"
# merged_statvar.mcf is byte-identical to the 20260807 refresh's
# bls_qcew_statvars_merged_statvar.mcf (2025-11-05 snapshot).
# bls_qcew_stat_vars.mcf adds the 1,789 QCEW StatVars submitted later to the
# Data Commons schema (stat_vars/bls_qcew_stat_vars.mcf, including NAICS
# 238xxx/44134/45712/51921 DCIDs) so they are reused without changing
# util/naics_codes.py.
DEFAULT_EXISTING_STATVAR_MCF="gs://unresolved_mcf/bls/qcew/statvars/merged_statvar.mcf,gs://unresolved_mcf/bls/qcew/statvars/bls_qcew_stat_vars.mcf"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-${DEFAULT_EXISTING_STATVAR_MCF}}"
# Optional space-separated extra flags for local/offline debugging.
EXTRA_SVP_ARGS="${EXTRA_SVP_ARGS:-}"

if [[ -z "${MAX_PARALLEL:-}" ]]; then
  detected_cpus="$(nproc 2>/dev/null || echo 4)"
  # Cap default concurrency at 32 so peak per-worker RSS (~4-9 GiB for the
  # largest full-year state shards) stays well within the 512 GiB Batch VM.
  if (( detected_cpus > 32 )); then
    MAX_PARALLEL=32
  else
    MAX_PARALLEL="${detected_cpus}"
  fi
fi

if ! [[ "${MAX_PARALLEL}" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: MAX_PARALLEL must be a positive integer, got '${MAX_PARALLEL}'." >&2
  exit 1
fi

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

cleanup() {
  kill_remaining_jobs
  rm -rf "${TMP_OUTPUT_DIR}"
}
trap cleanup EXIT

rm -rf "${TMP_OUTPUT_DIR}"
mkdir -p "${TMP_OUTPUT_DIR}/shards" "${TMP_OUTPUT_DIR}/existing_statvars" "${COUNTERS_DIR}"
# Clear stale per-shard processor counter CSVs.
rm -f "${COUNTERS_DIR}"/*_counters.csv

# Shard extracted singlefile CSVs by 2-char area_fips prefix so all own_code
# rows for a place stay in one shard for #Aggregate,sum. --shard_threads=1
# avoids Python GIL/lock contention under hash routing.
shopt -s nullglob
extracted_csvs=("${EXTRACTED_DIR}"/quarter/*/*.csv "${EXTRACTED_DIR}"/annual/*/*.csv)
if (( ${#extracted_csvs[@]} == 0 )); then
  echo "ERROR: No extracted CSV files found under '${EXTRACTED_DIR}/{quarter,annual}/*/*.csv'." >&2
  exit 1
fi
rm -rf "${SHARDS_DIR}"
for src_csv in "${extracted_csvs[@]}"; do
  year="$(basename "$(dirname "${src_csv}")")"
  freq="$(basename "$(dirname "$(dirname "${src_csv}")")")"
  if ! [[ "${year}" =~ ^[0-9]{4}$ ]]; then
    echo "ERROR: Unexpected non-year directory '${year}' for ${src_csv}." >&2
    exit 1
  fi
  header="$(head -n 1 "${src_csv}" | sed $'1s/^\xef\xbb\xbf//' | tr -d '\r"')"
  if ! [[ ",${header}," == *",area_fips,"* ]]; then
    echo "ERROR: Missing 'area_fips' column in ${src_csv}." >&2
    exit 1
  fi
  mkdir -p "${SHARDS_DIR}/${freq}"
  echo "Sharding ${src_csv} -> ${SHARDS_DIR}/${freq}/{prefix}_${freq}_${year}.csv"
  "${PYTHON_BIN}" "${FILE_SHARDER}" \
    --shard_input="${src_csv}" \
    --shard_output="${SHARDS_DIR}/${freq}/{prefix}_${freq}_${year}.csv" \
    --shard_key=area_fips \
    --shard_key_prefix_length=2 \
    --shard_encoding=utf-8-sig \
    --shard_threads=1
  produced=("${SHARDS_DIR}/${freq}"/*_"${freq}_${year}.csv")
  if (( ${#produced[@]} == 0 )); then
    echo "ERROR: Sharding ${src_csv} produced no output shards (empty/header-only CSV)." >&2
    exit 1
  fi
done

quarter_csvs=("${SHARDS_DIR}"/quarter/*.csv)
annual_csvs=("${SHARDS_DIR}"/annual/*.csv)
all_csvs=("${quarter_csvs[@]}" "${annual_csvs[@]}")

if (( ${#all_csvs[@]} == 0 )); then
  echo "ERROR: No shard CSV files found under '${SHARDS_DIR}/{quarter,annual}/*.csv'." >&2
  exit 1
fi

# Sort largest-first (with path tie-breaker) so heavy shards such as Texas (48)
# start immediately instead of extending the tail of the batch run.
mapfile -t ordered_csvs < <(
  for f in "${all_csvs[@]}"; do
    printf '%s\t%s\n' "$(wc -c < "${f}" | tr -d ' ')" "${f}"
  done | sort -t$'\t' -k1,1nr -k2,2 | cut -f2-
)

echo "Found ${#quarter_csvs[@]} quarterly and ${#annual_csvs[@]} annual shard(s) (MAX_PARALLEL=${MAX_PARALLEL})."

# Copy any gs:// existing StatVar MCFs locally once before spawning workers to
# avoid repeating ~84 MB of GCS downloads across every shard.
LOCAL_STATVAR_MCF=""
if [[ -n "${EXISTING_STATVAR_MCF}" ]]; then
  IFS=',' read -r -a mcf_sources <<< "${EXISTING_STATVAR_MCF}"
  local_mcf_list=()
  idx=0
  for src in "${mcf_sources[@]}"; do
    src="${src#"${src%%[![:space:]]*}"}"
    src="${src%"${src##*[![:space:]]}"}"
    if [[ -z "${src}" ]]; then
      continue
    fi
    base="$(basename "${src}")"
    staged="${TMP_OUTPUT_DIR}/existing_statvars/existing_${idx}_${base}"
    if [[ "${src}" == gs://* ]]; then
      echo "Copying ${src} once to ${staged}..."
      "${PYTHON_BIN}" -c '
import sys
sys.path.insert(0, sys.argv[1])
from file_util import file_copy
file_copy(sys.argv[2], sys.argv[3])
' "${REPO_ROOT}/util" "${src}" "${staged}"
      if [[ ! -s "${staged}" ]]; then
        echo "ERROR: Downloaded StatVar MCF '${src}' -> '${staged}' is missing or empty." >&2
        exit 1
      fi
      candidate="${staged}"
    else
      if [[ ! -s "${src}" ]]; then
        echo "ERROR: Local StatVar MCF '${src}' is missing or empty." >&2
        exit 1
      fi
      candidate="${src}"
    fi
    # Strip '#' comment lines before passing to stat_var_processor.py:
    # mcf_file_util.add_mcf_node() does not return early on comment-only blocks
    # (such as "# Auto generated using command: ..."), storing them under an
    # empty DCID that leaks into DCIDs generated for brand-new StatVars.
    if LC_ALL=C grep -qE '^[[:space:]]*#' "${candidate}"; then
      cleaned="${staged}.clean"
      LC_ALL=C grep -vE '^[[:space:]]*#' "${candidate}" > "${cleaned}" || true
      if ! LC_ALL=C grep -q '^Node:' "${cleaned}"; then
        echo "ERROR: StatVar MCF '${src}' contains no 'Node:' entries after stripping comments." >&2
        exit 1
      fi
      mv "${cleaned}" "${staged}"
      echo "Stripped comment lines from ${src} -> ${staged}."
      candidate="${staged}"
    fi
    local_mcf_list+=("${candidate}")
    (( idx++ )) || true
  done
  if (( ${#local_mcf_list[@]} > 0 )); then
    LOCAL_STATVAR_MCF="$(IFS=','; echo "${local_mcf_list[*]}")"
  fi
fi

# Returns 0 iff every data row in the input shard matches the PV map's explicit
# #ignore rules (own_code in {0, 9} or area_fips in {USCMS, USMSA, USNMS}).
# Starting in 2025 annual / 2026 quarterly, BLS publishes only own_code=0 for
# MSA/CSA shards (C1-C4, CS), so those shards legitimately emit 0 observations.
all_rows_ignored() {
  local input_csv="$1"
  "${PYTHON_BIN}" -c '
import csv, sys
ignored_own = {"0", "9"}
ignored_fips = {"USCMS", "USMSA", "USNMS"}
with open(sys.argv[1], "r", encoding="utf-8-sig", newline="") as fh:
    reader = csv.DictReader(fh)
    if not reader.fieldnames:
        sys.exit(1)
    fields = {name.strip().strip("\"").lower(): name for name in reader.fieldnames}
    if "own_code" not in fields or "area_fips" not in fields:
        sys.exit(1)
    own_col, fips_col = fields["own_code"], fields["area_fips"]
    for row in reader:
        own = (row.get(own_col) or "").strip().strip("\"")
        fips = (row.get(fips_col) or "").strip().strip("\"")
        if own not in ignored_own and fips not in ignored_fips:
            sys.exit(1)
sys.exit(0)
' "${input_csv}"
}

process_shard() {
  local input_csv="$1"
  local freq
  freq="$(basename "$(dirname "${input_csv}")")"
  local pv_map
  case "${freq}" in
    quarter) pv_map="${QUARTER_PV_MAP}" ;;
    annual) pv_map="${ANNUAL_PV_MAP}" ;;
    *)
      echo "ERROR: Unexpected shard frequency directory '${freq}' for ${input_csv}." >&2
      return 1
      ;;
  esac

  local stem
  stem="$(basename "${input_csv}" .csv)"
  local out_prefix="${TMP_OUTPUT_DIR}/shards/${stem}"
  local work_dir="${TMP_OUTPUT_DIR}/work_${stem}"
  local counter_file="${COUNTERS_DIR}/${stem}_counters.csv"
  mkdir -p "${work_dir}"
  local start_sec=$SECONDS

  # Keep parallel shard workers offline so concurrent shards do not trigger
  # HTTP 429 rate-limiting on autopush.api.datacommons.org. Existing StatVar
  # DCIDs are resolved locally via --existing_statvar_mcf and filtered once in
  # merge_mcf_files(); places are already dcid: values in the PV maps; and
  # qcew_common_metadata.csv stays verbatim from the 2026-08-07 refresh.
  local sv_args=(
    "--reconcile_nodes=False"
    "--recon_lookup_api=False"
    "--output_only_new_statvars=False"
    "--generate_schema_mcf=False"
    "--check_url=False"
    "--resolve_places=False"
    "--dc_api_key="
    "--maps_api_key="
  )
  if [[ -n "${LOCAL_STATVAR_MCF}" ]]; then
    sv_args+=("--existing_statvar_mcf=${LOCAL_STATVAR_MCF}")
  fi
  if [[ -n "${EXTRA_SVP_ARGS}" ]]; then
    # shellcheck disable=SC2206
    sv_args+=(${EXTRA_SVP_ARGS})
  fi

  echo "Starting stat_var_processor (${freq}) for ${input_csv} -> ${out_prefix}"
  "${PYTHON_BIN}" "${SV_PROCESSOR}" \
    --input_data="${input_csv}" \
    --pv_map="${pv_map}" \
    --config_file="${CONFIG_FILE}" \
    "${sv_args[@]}" \
    --intermediate_dir="${work_dir}" \
    --output_path="${out_prefix}" \
    --output_counters="${counter_file}"

  local shard_csv="${out_prefix}.csv"
  local shard_tmcf="${out_prefix}.tmcf"
  if [[ ! -s "${shard_csv}" ]]; then
    echo "ERROR: Shard CSV missing or empty: ${shard_csv}" >&2
    return 1
  fi
  if [[ ! -s "${shard_tmcf}" ]]; then
    echo "ERROR: Shard TMCF missing or empty: ${shard_tmcf}" >&2
    return 1
  fi

  local row_lines
  row_lines="$(wc -l < "${shard_csv}" | tr -d ' ')"
  if (( row_lines <= 1 )); then
    if all_rows_ignored "${input_csv}"; then
      echo "NOTE: Shard ${stem} produced 0 observations because all input rows match PV map #ignore rules; omitting empty CSV."
      touch "${out_prefix}.all_ignored"
    else
      echo "ERROR: Shard ${stem} produced 0 observations despite containing non-ignored input rows." >&2
      return 1
    fi
  fi

  rm -rf "${work_dir}"
  local elapsed=$((SECONDS - start_sec))
  echo "Finished ${stem} (${row_lines} lines incl. header) in ${elapsed}s."
  if [[ -f "${counter_file}" ]]; then
    grep -E "output-svobs-csv-rows|generated-unique-statvars|dropped-output-statvars-mcf|error-unresolved-place" \
      "${counter_file}" || true
  fi
}

active_jobs=0
failed=0

for input_csv in "${ordered_csvs[@]}"; do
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

echo "All ${#ordered_csvs[@]} shard(s) completed; validating and staging outputs..."

stage_dir="${TMP_OUTPUT_DIR}/published"
mkdir -p "${stage_dir}"
staged_tmcf="${stage_dir}/bls_qcew.tmcf"
expected_header=""
quarter_published=0
annual_published=0

# Iterate in deterministic filename order when validating and staging.
mapfile -t sorted_csvs < <(printf '%s\n' "${all_csvs[@]}" | sort)
for input_csv in "${sorted_csvs[@]}"; do
  freq="$(basename "$(dirname "${input_csv}")")"
  stem="$(basename "${input_csv}" .csv)"
  out_prefix="${TMP_OUTPUT_DIR}/shards/${stem}"
  if [[ -f "${out_prefix}.all_ignored" ]]; then
    continue
  fi

  shard_csv="${out_prefix}.csv"
  shard_tmcf="${out_prefix}.tmcf"
  shard_header="$(head -n 1 "${shard_csv}")"
  if [[ -z "${expected_header}" ]]; then
    expected_header="${shard_header}"
    # Normalize the TMCF table name from the shard stem to bls_qcew so all
    # published shard CSVs share one template MCF.
    sed "s|:${stem}->|:bls_qcew->|g" "${shard_tmcf}" > "${staged_tmcf}"
    if ! grep -q "Node: E:bls_qcew->E0" "${staged_tmcf}"; then
      echo "ERROR: Failed to normalize table name in ${staged_tmcf}." >&2
      exit 1
    fi
  else
    if [[ "${shard_header}" != "${expected_header}" ]]; then
      echo "ERROR: Header mismatch in ${shard_csv}: got '${shard_header}', expected '${expected_header}'." >&2
      exit 1
    fi
    if ! diff -q "${staged_tmcf}" <(sed "s|:${stem}->|:bls_qcew->|g" "${shard_tmcf}") >/dev/null; then
      echo "ERROR: Normalized TMCF mismatch in ${shard_tmcf} vs ${staged_tmcf}." >&2
      exit 1
    fi
  fi

  mv "${shard_csv}" "${stage_dir}/${stem}.csv"
  if [[ "${freq}" == "quarter" ]]; then
    (( quarter_published++ )) || true
  else
    (( annual_published++ )) || true
  fi
done

if (( ${#quarter_csvs[@]} > 0 && quarter_published == 0 )); then
  echo "ERROR: All ${#quarter_csvs[@]} quarterly shard(s) produced 0 observations." >&2
  exit 1
fi
if (( ${#annual_csvs[@]} > 0 && annual_published == 0 )); then
  echo "ERROR: All ${#annual_csvs[@]} annual shard(s) produced 0 observations." >&2
  exit 1
fi

merge_mcf_files() {
  local input_glob="$1"
  local output_mcf="$2"
  local exclude_mcfs="${3:-}"
  # Merge MCF files via mcf_file_util while dropping comment-only header blocks
  # (which otherwise serialize as empty `Node: l:<file>/<md5>` nodes) and any
  # StatVars already present in the preloaded existing_statvar_mcf files.
  "${PYTHON_BIN}" -c '
import glob, sys
sys.path.insert(0, sys.argv[1])
import mcf_file_util

input_files = sorted(glob.glob(sys.argv[2]))
output_mcf = sys.argv[3]
exclude_arg = sys.argv[4]

existing_dcids = set()
if exclude_arg:
    for path in exclude_arg.split(","):
        path = path.strip()
        if not path:
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("Node:"):
                    dcid = line.split(":", 1)[1].strip()
                    if dcid:
                        existing_dcids.add(mcf_file_util.strip_namespace(dcid))

merged = {}
for path in input_files:
    nodes = mcf_file_util.load_mcf_nodes(path)
    for key, pvs in nodes.items():
        if not key or ("Node" not in pvs and "dcid" not in pvs):
            continue
        bare = mcf_file_util.strip_namespace(key)
        if bare in existing_dcids:
            continue
        if key not in merged:
            merged[key] = pvs

if merged:
    mcf_file_util.write_mcf_nodes(
        [merged], output_mcf, mode="w", ignore_comments=True, sort=True)
    print(f"Merged {len(merged)} new MCF node(s) into {output_mcf}.")
else:
    print(f"No new MCF nodes to write for {sys.argv[2]}.")
' "${REPO_ROOT}/tools/statvar_importer" "${input_glob}" "${output_mcf}" "${exclude_mcfs}"
}

statvar_mcfs=("${TMP_OUTPUT_DIR}/shards"/*_stat_vars.mcf)
if (( ${#statvar_mcfs[@]} > 0 )); then
  merge_mcf_files "${TMP_OUTPUT_DIR}/shards/*_stat_vars.mcf" \
    "${stage_dir}/bls_qcew_stat_vars.mcf" \
    "${LOCAL_STATVAR_MCF}"
fi

schema_mcfs=("${TMP_OUTPUT_DIR}/shards"/*_stat_vars_schema.mcf)
if (( ${#schema_mcfs[@]} > 0 )); then
  merge_mcf_files "${TMP_OUTPUT_DIR}/shards/*_stat_vars_schema.mcf" \
    "${stage_dir}/bls_qcew_stat_vars_schema.mcf" \
    ""
fi

# Atomically swap the staged output directory into OUTPUT_DIR.
backup_dir=""
if [[ -e "${OUTPUT_DIR}" ]]; then
  backup_dir="${TMP_OUTPUT_DIR}/output_bak"
  mv "${OUTPUT_DIR}" "${backup_dir}"
fi
if ! mv "${stage_dir}" "${OUTPUT_DIR}"; then
  if [[ -n "${backup_dir}" && -e "${backup_dir}" ]]; then
    mv "${backup_dir}" "${OUTPUT_DIR}"
  fi
  echo "ERROR: Failed to publish staged outputs to ${OUTPUT_DIR}." >&2
  exit 1
fi

echo "Published ${quarter_published} quarterly and ${annual_published} annual CSV shard(s) and ${OUTPUT_DIR}/bls_qcew.tmcf."
