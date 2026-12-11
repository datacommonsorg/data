#!/bin/bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INPUT_DIR="${SCRIPT_DIR}/input_files"
CACHE_DIR="${SCRIPT_DIR}/cache"
CSV_SRC_URI="gs://unresolved_mcf/opendataforafrica/egypt_census/input_files/*.csv"
STATVAR_MCF_SRC_URI="gs://unresolved_mcf/scripts/statvar/stat_vars.mcf"
STATVAR_MCF_DEST="${CACHE_DIR}/stat_vars.mcf"

TMP_INPUT_DIR=""
TMP_STATVAR_MCF=""
cleanup() {
  if [[ -n "${TMP_INPUT_DIR}" && -d "${TMP_INPUT_DIR}" ]]; then
    rm -rf "${TMP_INPUT_DIR}"
  fi
  if [[ -n "${TMP_STATVAR_MCF}" && -f "${TMP_STATVAR_MCF}" ]]; then
    rm -f "${TMP_STATVAR_MCF}"
  fi
}
trap cleanup EXIT

rm -rf "${INPUT_DIR}" "${SCRIPT_DIR}/output" "${SCRIPT_DIR}/counters" "${CACHE_DIR}"
mkdir -p "${INPUT_DIR}" "${SCRIPT_DIR}/output" "${SCRIPT_DIR}/counters" "${CACHE_DIR}"

echo "[download.sh] Downloading staged CSVs from ${CSV_SRC_URI} -> ${INPUT_DIR}/"
TMP_INPUT_DIR="$(mktemp -d "${CACHE_DIR}/input_files.XXXXXX")"
gcloud storage cp --verbosity=error "${CSV_SRC_URI}" "${TMP_INPUT_DIR}/"
csv_count=0
shopt -s nullglob
for f in "${TMP_INPUT_DIR}"/*.csv; do
  mv -f "${f}" "${INPUT_DIR}/$(basename "${f}")"
  csv_count=$((csv_count + 1))
done
shopt -u nullglob
rm -rf "${TMP_INPUT_DIR}"
TMP_INPUT_DIR=""
if [[ "${csv_count}" -eq 0 ]]; then
  echo "[download.sh] ERROR: No CSV files downloaded from ${CSV_SRC_URI}" >&2
  exit 1
fi
echo "[download.sh] SUCCESS: Downloaded ${csv_count} CSV files from ${CSV_SRC_URI} into ${INPUT_DIR}/"

echo "[download.sh] Downloading existing StatVar MCF from ${STATVAR_MCF_SRC_URI} -> ${STATVAR_MCF_DEST}"
TMP_STATVAR_MCF="$(mktemp "${CACHE_DIR}/stat_vars.mcf.XXXXXX")"
gcloud storage cp --verbosity=error "${STATVAR_MCF_SRC_URI}" "${TMP_STATVAR_MCF}"
mv -f "${TMP_STATVAR_MCF}" "${STATVAR_MCF_DEST}"
TMP_STATVAR_MCF=""
mcf_bytes="$(wc -c < "${STATVAR_MCF_DEST}" | tr -d ' ')"
echo "[download.sh] SUCCESS: Downloaded ${STATVAR_MCF_SRC_URI} (${mcf_bytes} bytes) to ${STATVAR_MCF_DEST}"
