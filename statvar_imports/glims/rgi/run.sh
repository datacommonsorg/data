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
# Runs stat_var_processor.py on sanitized RGI v6.0 attribute CSVs to generate
# RandolphGlacierInventory_Area observations.
#
# Usage:
#   bash run.sh                 # Process input_files/cleaned/*_rgi60_*.csv
#   bash run.sh --offline       # Process locally without GCS or DC API calls
#   bash run.sh --test-data     # Verify test_data/rgi_area_input.csv fixtures

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

SV_PROCESSOR="${SV_PROCESSOR:-${SCRIPT_DIR}/../../../tools/statvar_importer/stat_var_processor.py}"
EXISTING_STATVAR_MCF="${EXISTING_STATVAR_MCF-gs://unresolved_mcf/scripts/statvar/stat_vars.mcf}"
PV_MAP="rgi_area_pvmap.csv"
CONFIG_FILE="rgi_area_metadata.csv"
REMAP_CSV="rgi_area_statvar_remap.csv"

OFFLINE=0
TEST_DATA=0
for arg in "$@"; do
  case "${arg}" in
    --offline)
      OFFLINE=1
      ;;
    --test-data)
      TEST_DATA=1
      ;;
    *)
      echo "ERROR: Unknown argument: ${arg}" >&2
      echo "Usage: bash run.sh [--offline] [--test-data]" >&2
      exit 1
      ;;
  esac
done

TMP_DIR=""
cleanup() {
  if [[ -n "${TMP_DIR}" && -d "${TMP_DIR}" ]]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

make_offline_config() {
  local target_cfg="$1"
  cp "${CONFIG_FILE}" "${target_cfg}"
  {
    echo "reconcile_nodes,0"
    echo "output_only_new_statvars,0"
    echo "generate_statvar_mcf,0"
    echo "generate_schema_mcf,0"
  } >> "${target_cfg}"
}

if [[ "${TEST_DATA}" -eq 1 ]]; then
  TMP_DIR="$(mktemp -d)"
  TEST_CFG="${TMP_DIR}/rgi_area_metadata_offline.csv"
  make_offline_config "${TEST_CFG}"

  echo "=================================================================="
  echo "Verifying stat_var_processor.py on test_data/rgi_area_input.csv..."
  echo "=================================================================="
  python3 "${SV_PROCESSOR}" \
    --input_data="test_data/rgi_area_input.csv" \
    --pv_map="${PV_MAP}" \
    --config_file="${TEST_CFG}" \
    --statvar_dcid_remap_csv="${REMAP_CSV}" \
    --existing_statvar_mcf="" \
    --output_path="${TMP_DIR}/rgi_area_output" \
    --output_counters="${TMP_DIR}/rgi_area_output_counters.csv"

  if grep -E '^"?([0-9]+:[A-Za-z0-9_]+_)?error[-_]' "${TMP_DIR}/rgi_area_output_counters.csv"; then
    echo "ERROR: stat_var_processor.py reported error counters on test_data!" >&2
    exit 1
  fi
  diff -u "test_data/rgi_area_output.csv" "${TMP_DIR}/rgi_area_output.csv"
  diff -u "test_data/rgi_area_output.tmcf" "${TMP_DIR}/rgi_area_output.tmcf"
  echo "SUCCESS: test_data/rgi_area_output.{csv,tmcf} matched byte-for-byte!"
  exit 0
fi

shopt -s nullglob
CLEANED_FILES=(input_files/cleaned/*_rgi60_*.csv)
shopt -u nullglob
if [[ ${#CLEANED_FILES[@]} -eq 0 ]]; then
  echo "ERROR: No *_rgi60_*.csv files found in input_files/cleaned/." >&2
  echo "Run download.py first." >&2
  exit 1
fi

ACTIVE_CONFIG="${CONFIG_FILE}"
ACTIVE_EXISTING_MCF="${EXISTING_STATVAR_MCF}"
if [[ "${OFFLINE}" -eq 1 ]]; then
  TMP_DIR="$(mktemp -d)"
  ACTIVE_CONFIG="${TMP_DIR}/rgi_area_metadata_offline.csv"
  make_offline_config "${ACTIVE_CONFIG}"
  ACTIVE_EXISTING_MCF=""
fi

rm -rf output counters
mkdir -p output counters

echo "=================================================================="
echo "Processing ${#CLEANED_FILES[@]} RGI v6.0 CSVs with stat_var_processor.py..."
echo "=================================================================="
python3 "${SV_PROCESSOR}" \
  --input_data="input_files/cleaned/*_rgi60_*.csv" \
  --pv_map="${PV_MAP}" \
  --config_file="${ACTIVE_CONFIG}" \
  --statvar_dcid_remap_csv="${REMAP_CSV}" \
  --existing_statvar_mcf="${ACTIVE_EXISTING_MCF}" \
  --output_path="output/rgi6_glaciers_area" \
  --output_counters="counters/rgi6_glaciers_area_counters.csv"

echo "Key StatVarProcessor counters:"
grep -E "error[-_]|dropped-svobs|dropped-invalid-|dropped-statvars-without-svobs|filter-dropped-svobs-pvs|output-svobs-csv-rows|generated-svobs|remapped-statvar-dcid|existing-statvars-from-mcf|dropped-output-statvars-mcf" \
  "counters/rgi6_glaciers_area_counters.csv" || true

echo "RandolphGlacierInventory_Area processing complete!"
