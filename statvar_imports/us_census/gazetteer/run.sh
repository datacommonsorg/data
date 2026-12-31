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
# Runs StatVarProcessor Pass A (USCensusGazetteer_Places CSV for custom TMCF)
# and/or Pass B (USCensusGeos_SurfaceArea observations with optional
# undefined-place filtering).
#
# Usage:
#   bash run.sh                                # Both Pass A & Pass B in artifacts/USCensusGeos_SurfaceArea/
#   bash run.sh --pass_a_only --base_dir=artifacts/USCensusGazetteer_Places
#   bash run.sh --pass_b_only --filter_undefined_places
#   bash run.sh --offline

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "${SCRIPT_DIR}/../../../.env/bin/python" ]]; then
    PYTHON_BIN="${SCRIPT_DIR}/../../../.env/bin/python"
  else
    PYTHON_BIN="python3"
  fi
fi

SV_PROCESSOR="${SV_PROCESSOR:-${SCRIPT_DIR}/../../../tools/statvar_importer/stat_var_processor.py}"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
BASE_DIR="${SCRIPT_DIR}/artifacts/USCensusGeos_SurfaceArea"
OFFLINE=0
PASS_A_ONLY=0
PASS_B_ONLY=0
SKIP_HISTORICAL=0
FILTER_UNDEFINED_PLACES=0

for arg in "$@"; do
  case "${arg}" in
    --offline)
      OFFLINE=1
      ;;
    --pass_a_only)
      PASS_A_ONLY=1
      ;;
    --pass_b_only)
      PASS_B_ONLY=1
      ;;
    --skip_historical)
      SKIP_HISTORICAL=1
      ;;
    --filter_undefined_places)
      FILTER_UNDEFINED_PLACES=1
      ;;
    --base_dir=*)
      BASE_DIR="${arg#*=}"
      ;;
    *)
      echo "ERROR: Unknown argument: ${arg}" >&2
      echo "Usage: bash run.sh [--offline] [--pass_a_only|--pass_b_only] [--skip_historical] [--filter_undefined_places] [--base_dir=<path>]" >&2
      exit 1
      ;;
  esac
done

if [[ "${PASS_A_ONLY}" -eq 1 && "${PASS_B_ONLY}" -eq 1 ]]; then
  echo "ERROR: --pass_a_only and --pass_b_only are mutually exclusive." >&2
  exit 1
fi

if [[ "${OFFLINE}" -eq 1 && "${FILTER_UNDEFINED_PLACES}" -eq 1 ]]; then
  echo "ERROR: --filter_undefined_places requires DC API access and cannot be combined with --offline." >&2
  exit 1
fi

INPUT_DIR="${BASE_DIR}/input_files"
OUTPUT_DIR="${BASE_DIR}/output"
COUNTERS_DIR="${BASE_DIR}/counters"

if [[ ! -d "${INPUT_DIR}" ]]; then
  echo "ERROR: Input directory not found: ${INPUT_DIR}" >&2
  exit 1
fi

shopt -s nullglob
YEAR_DIRS=()
for d in "${INPUT_DIR}"/[0-9][0-9][0-9][0-9]; do
  if [[ -d "${d}" ]]; then
    YEAR_DIRS+=("$(basename "${d}")")
  fi
done
shopt -u nullglob

if [[ ${#YEAR_DIRS[@]} -eq 0 ]]; then
  echo "ERROR: No YYYY input directories found under ${INPUT_DIR}" >&2
  exit 1
fi

IFS=$'\n' YEAR_DIRS=($(sort <<<"${YEAR_DIRS[*]}"))
unset IFS
LATEST_YEAR="${YEAR_DIRS[${#YEAR_DIRS[@]}-1]}"

TMP_DIR="$(mktemp -d)"
TMP_YEAR_FILES=()
cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
  for f in "${TMP_YEAR_FILES[@]}"; do
    rm -f "${f}"
  done
}
trap cleanup EXIT

PASS_B_CONFIG="surface_area_statvar_processor_config.csv"
PASS_B_HIST_CONFIG="surface_area_historical_config.csv"
ACTIVE_EXISTING_MCF="${EXISTING_STATVAR_MCF}"

if [[ "${OFFLINE}" -eq 1 ]]; then
  ACTIVE_EXISTING_MCF=""
  PASS_B_CONFIG="${TMP_DIR}/surface_area_config_offline.csv"
  PASS_B_HIST_CONFIG="${TMP_DIR}/surface_area_hist_config_offline.csv"
  cp "surface_area_statvar_processor_config.csv" "${PASS_B_CONFIG}"
  cp "surface_area_historical_config.csv" "${PASS_B_HIST_CONFIG}"
  for cfg in "${PASS_B_CONFIG}" "${PASS_B_HIST_CONFIG}"; do
    {
      echo "reconcile_nodes,0"
      echo "output_only_new_statvars,0"
      echo "generate_schema_mcf,0"
    } >> "${cfg}"
  done
fi

rm -rf "${OUTPUT_DIR}" "${COUNTERS_DIR}"
mkdir -p "${OUTPUT_DIR}" "${COUNTERS_DIR}"

check_counters() {
  local counter_file="$1"
  # Per tools/statvar_importer/README.md, error-node-merge-conflict is expected
  # when matching/dropping an existing StatVar (SurfaceArea) fetched from KG.
  if grep -E '^"?([0-9]+:[A-Za-z0-9_]+_)?error[-_]' "${counter_file}" \
    | grep -vE '^"?([0-9]+:[A-Za-z0-9_]+_)?error-node-merge-conflict"?,'; then
    echo "ERROR: StatVarProcessor reported error counters in ${counter_file}" >&2
    exit 1
  fi
}

run_place_group() {
  local group="$1"
  local input_glob="$2"
  local config_file="$3"
  local pv_maps="$4"

  shopt -s nullglob
  local matched=(${input_glob})
  shopt -u nullglob
  if [[ ${#matched[@]} -eq 0 ]]; then
    echo "ERROR: Missing input files for Pass A group '${group}': ${input_glob}" >&2
    exit 1
  fi

  local out_prefix="${TMP_DIR}/places_${group}"
  local counter_file="${COUNTERS_DIR}/places_${group}_counters.csv"
  echo "[Pass A] Processing ${group} (${matched[*]})..."
  "${PYTHON_BIN}" "${SV_PROCESSOR}" \
    --input_data="${input_glob}" \
    --pv_map="${pv_maps}" \
    --config_file="${config_file}" \
    --existing_statvar_mcf="" \
    --log_every_n=10000 \
    --output_path="${out_prefix}" \
    --output_counters="${counter_file}"
  check_counters "${counter_file}"
}

if [[ "${PASS_B_ONLY}" -eq 0 ]]; then
  echo "=================================================================="
  echo "Pass A: Generating Place CSV rows from ${LATEST_YEAR} Gazetteer..."
  echo "=================================================================="
  LATEST_INPUT_DIR="${INPUT_DIR}/${LATEST_YEAR}"

  run_place_group "state" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_state_national.txt" \
    "gazetteer_places_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,places_state_pvmap.csv"

  run_place_group "counties" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_counties_national.txt" \
    "gazetteer_places_usps_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_counties_pvmap.csv"

  run_place_group "cousubs" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_cousubs_national.txt" \
    "gazetteer_places_usps_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_cousubs_pvmap.csv"

  run_place_group "place" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_place_national.txt" \
    "gazetteer_places_place_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_place_pvmap.csv"

  run_place_group "tracts" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_tracts_national.txt" \
    "gazetteer_places_usps_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,us_states_fips_pvmap.csv,places_tracts_pvmap.csv"

  run_place_group "cds" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_*CDs_national.txt" \
    "gazetteer_places_usps_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_geoid_pvmap.csv,us_states_fips_pvmap.csv,places_cds_pvmap.csv"

  run_place_group "cbsa" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_cbsa_national.txt" \
    "gazetteer_places_config.csv" \
    "gazetteer_places_common_pvmap.csv,places_cbsa_pvmap.csv"

  run_place_group "elsd" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_elsd_national.txt" \
    "gazetteer_places_school_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_school_grades_pvmap.csv,places_elsd_pvmap.csv"

  run_place_group "scsd" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_scsd_national.txt" \
    "gazetteer_places_school_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_school_grades_pvmap.csv,places_scsd_pvmap.csv"

  run_place_group "unsd" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_unsd_national.txt" \
    "gazetteer_places_school_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_school_grades_pvmap.csv,places_unsd_pvmap.csv"

  run_place_group "sdadm" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_sdadm_national.txt" \
    "gazetteer_places_school_config.csv" \
    "gazetteer_places_common_pvmap.csv,gazetteer_places_name_trim_pvmap.csv,us_states_fips_pvmap.csv,places_school_grades_pvmap.csv,places_sdadm_pvmap.csv"

  run_place_group "zcta" "${LATEST_INPUT_DIR}/${LATEST_YEAR}_Gaz_zcta_national.txt" \
    "gazetteer_places_config.csv" \
    "gazetteer_places_common_pvmap.csv,places_zcta_pvmap.csv"

  echo "[Pass A] Merging Place CSVs into ${OUTPUT_DIR}/gazetteer_places.csv..."
  "${PYTHON_BIN}" "${SCRIPT_DIR}/merge_places_csv.py" \
    --input_csvs="${TMP_DIR}/places_*.csv" \
    --output_csv="${OUTPUT_DIR}/gazetteer_places.csv" \
    --counters_output="${COUNTERS_DIR}/places_merge_counters.csv"

  if [[ ! -s "${OUTPUT_DIR}/gazetteer_places.csv" ]] || [[ "$(wc -l < "${OUTPUT_DIR}/gazetteer_places.csv")" -lt 2 ]]; then
    echo "ERROR: Merged Place CSV is missing or empty: ${OUTPUT_DIR}/gazetteer_places.csv" >&2
    exit 1
  fi
fi

if [[ "${PASS_A_ONLY}" -eq 0 ]]; then
  echo "=================================================================="
  echo "Pass B: Generating SurfaceArea observations..."
  echo "=================================================================="

  PASS_B_CSVS=()
  FIRST_TMCF=""
  STATVAR_MCFS=()

  write_year_pvmap() {
    local year="$1"
    local pvmap_path="${TMP_DIR}/tmp_year_${year}_pvmap.csv"
    printf "#key,property-1,value-1\nDEFAULT_PV,observationDate,%s\n" "${year}" > "${pvmap_path}"
    echo "${pvmap_path}"
  }

  build_year_pass_b_config() {
    local year="$1"
    local year_dir="${INPUT_DIR}/${year}"
    local delim_enc
    delim_enc="$("${PYTHON_BIN}" -c "
import glob, os, sys
files = sorted(glob.glob(os.path.join(sys.argv[1], '*_Gaz_*_national.txt')))
if not files:
    raise SystemExit(1)
with open(files[0], 'rb') as fp:
    hdr = fp.readline().decode('latin-1')
delim = '|' if '|' in hdr else r'\t'
enc = 'utf-8'
for p in files:
    with open(p, 'rb') as fp:
        try:
            fp.read().decode('utf-8')
        except UnicodeDecodeError:
            enc = 'latin-1'
            break
print(f'{delim},{enc}')
" "${year_dir}")"
    local delim="${delim_enc%,*}"
    local enc="${delim_enc#*,}"
    if [[ "${delim}" == "|" && "${enc}" == "utf-8" ]]; then
      echo "${PASS_B_CONFIG}"
      return 0
    fi
    local year_cfg="${TMP_DIR}/surface_area_config_${year}.csv"
    "${PYTHON_BIN}" -c "
import sys
src, dst, delim, enc = sys.argv[1:5]
with open(src, 'r', encoding='utf-8') as f:
    lines = [l.rstrip('\r\n') for l in f if l.strip()]
out = []
has_delim = False
has_enc = False
for l in lines:
    if l.startswith('input_delimiter,'):
        out.append(f'input_delimiter,{delim}')
        has_delim = True
    elif l.startswith('input_encoding,'):
        out.append(f'input_encoding,{enc}')
        has_enc = True
    else:
        out.append(l)
if not has_delim:
    out.append(f'input_delimiter,{delim}')
if enc != 'utf-8' and not has_enc:
    out.append(f'input_encoding,{enc}')
with open(dst, 'w', encoding='utf-8') as f:
    f.write('\n'.join(out) + '\n')
" "${PASS_B_CONFIG}" "${year_cfg}" "${delim}" "${enc}"
    echo "${year_cfg}"
  }

  if [[ "${SKIP_HISTORICAL}" -eq 0 ]]; then
    for hist_year in 2018 2025; do
      if [[ -d "${INPUT_DIR}/${hist_year}" ]]; then
        echo "[Pass B] Skipping historical ${hist_year} CSV because raw ${INPUT_DIR}/${hist_year} exists."
        continue
      fi
      hist_csv="${INPUT_DIR}/historical/${hist_year}_surface_area.csv"
      if [[ ! -f "${hist_csv}" ]]; then
        echo "ERROR: Missing historical baseline CSV: ${hist_csv}" >&2
        exit 1
      fi
      year_pvmap="$(write_year_pvmap "${hist_year}")"
      out_prefix="${TMP_DIR}/surface_area_${hist_year}"
      counter_file="${COUNTERS_DIR}/surface_area_${hist_year}_counters.csv"
      echo "[Pass B] Processing historical ${hist_year} CSV (${hist_csv})..."
      "${PYTHON_BIN}" "${SV_PROCESSOR}" \
        --input_data="${hist_csv}" \
        --pv_map="${year_pvmap},surface_area_historical_pvmap.csv" \
        --config_file="${PASS_B_HIST_CONFIG}" \
        --statvar_dcid_remap_csv="gazetteer_statvar_remap.csv" \
        --existing_statvar_mcf="${ACTIVE_EXISTING_MCF}" \
        --log_every_n=10000 \
        --output_path="${out_prefix}" \
        --output_counters="${counter_file}"
      check_counters "${counter_file}"
      PASS_B_CSVS+=("${out_prefix}.csv")
      if [[ -z "${FIRST_TMCF}" && -f "${out_prefix}.tmcf" ]]; then
        FIRST_TMCF="${out_prefix}.tmcf"
      fi
      if [[ -s "${out_prefix}_stat_vars.mcf" ]]; then
        STATVAR_MCFS+=("${out_prefix}_stat_vars.mcf")
      fi
    done
  fi

  for year in "${YEAR_DIRS[@]}"; do
    year_pvmap="$(write_year_pvmap "${year}")"
    year_cfg="$(build_year_pass_b_config "${year}")"
    out_prefix="${TMP_DIR}/surface_area_${year}"
    counter_file="${COUNTERS_DIR}/surface_area_${year}_counters.csv"
    echo "[Pass B] Processing ${year} Gazetteer .txt files..."
    "${PYTHON_BIN}" "${SV_PROCESSOR}" \
      --input_data="${INPUT_DIR}/${year}/*_Gaz_*_national.txt" \
      --pv_map="${year_pvmap},surface_area_pvmap.csv" \
      --config_file="${year_cfg}" \
      --statvar_dcid_remap_csv="gazetteer_statvar_remap.csv" \
      --existing_statvar_mcf="${ACTIVE_EXISTING_MCF}" \
      --log_every_n=10000 \
      --output_path="${out_prefix}" \
      --output_counters="${counter_file}"
    check_counters "${counter_file}"
    PASS_B_CSVS+=("${out_prefix}.csv")
    if [[ -z "${FIRST_TMCF}" && -f "${out_prefix}.tmcf" ]]; then
      FIRST_TMCF="${out_prefix}.tmcf"
    fi
    if [[ -s "${out_prefix}_stat_vars.mcf" ]]; then
      STATVAR_MCFS+=("${out_prefix}_stat_vars.mcf")
    fi
  done

  if [[ ${#PASS_B_CSVS[@]} -eq 0 || -z "${FIRST_TMCF}" ]]; then
    echo "ERROR: No Pass B CSV or TMCF outputs were generated." >&2
    exit 1
  fi

  head -n 1 "${PASS_B_CSVS[0]}" > "${OUTPUT_DIR}/surface_area.csv"
  for csv_file in "${PASS_B_CSVS[@]}"; do
    tail -n +2 "${csv_file}" >> "${OUTPUT_DIR}/surface_area.csv"
  done

  sed 's/\([EC]\):surface_area_[^-]*->/\1:surface_area->/g' "${FIRST_TMCF}" > "${OUTPUT_DIR}/surface_area.tmcf"

  if [[ ${#STATVAR_MCFS[@]} -gt 0 ]]; then
    cp "${STATVAR_MCFS[0]}" "${OUTPUT_DIR}/surface_area_stat_vars.mcf"
    if [[ ! -s "${OUTPUT_DIR}/surface_area_stat_vars.mcf" ]]; then
      rm -f "${OUTPUT_DIR}/surface_area_stat_vars.mcf"
    fi
  fi

  if [[ "${FILTER_UNDEFINED_PLACES}" -eq 1 ]]; then
    echo "[Pass B] Filtering out undefined places from ${OUTPUT_DIR}/surface_area.csv..."
    "${PYTHON_BIN}" "${SCRIPT_DIR}/filter_undefined_places.py" \
      --input_csv="${OUTPUT_DIR}/surface_area.csv" \
      --output_csv="${OUTPUT_DIR}/surface_area.csv" \
      --dropped_places_output="${COUNTERS_DIR}/dropped_undefined_places.txt" \
      --counters_output="${COUNTERS_DIR}/filter_undefined_places_counters.csv"
  fi
fi

echo "=================================================================="
echo "Gazetteer processing complete!"
echo "Outputs in: ${OUTPUT_DIR}"
echo "=================================================================="
