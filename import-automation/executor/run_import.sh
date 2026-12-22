#!/bin/bash
# Copyright 2025 Google LLC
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
# Script to run an import from the manifest.json.
#
# Prerequisites:
# 1. Install the following: gcloud, docker
# 2. Run 'glcoud auth login'
#
# Usage:
# ./run_import.sh <manifest.json> [Options]
# See USAGE below for options or run './run_import.sh -h'
#
#
# Example:
# ./run_import.sh ../../scripts/us_fed/treasury_constant_maturity_rates/manifest.json
#
GCP_PROJECT=${GCP_PROJECT:-"datcom-ci"}
REGION="us-central1"
GCS_BUCKET=${GCS_BUCKET:-"datcom-import-test"}
GCS_MOUNT_PATH="/tmp/gcs"
SCRIPT_DIR=$(realpath $(dirname $0))
DATA_REPO=$(realpath $(dirname $0)/../../)
DEFAULT_CPU=8
DEFAULT_MEMORY=32Gi
DEFAULT_DISK=100
RUN_MODE="executor"
DOCKER_IMAGE="dc-import-executor"
MACHINE_TYPE=${MACHINE_TYPE:-"n2-standard-8"}
CONFIG="$SCRIPT_DIR/config_override_test.json"
CONFIG_OVERRIDE=""
TMP_DIR=${TMP_DIR:-"/tmp"}
NOTES_FILE=${NOTES_FILE:-"notes.txt"}
USAGE="$(basename $0) <import-name> [Options]
Script to run an import through cloud batch, docker, or locally.
Options:
  -executor    Run the import executor directly with the local repo.
  -batch       Run import as a cloud batch job.
  -docker      Run import locally through docker.
  -d <image-name>  Build a docker image with name and run the docker.
  -i <import-name> Run the import for <import-name> in the manifest.json.
  -p <project> GCP project. Default: $GCP_PROJECT
  -region <region>  Region. Default: $REGION
  -a <reg>     Arifact registry: Default:gcr.io/$GCP_PROJECT
  -b <bucket>  GCS bucket to be mounted in the job. Default:$GCS_BUCKET
  -repo <dir>  Data repo directory. Default:$DATA_REPO
  -cpu <N>       Number of CPUs for the job. Default:$DEFAULT_CPU
  -mem <M>       Memory in GB. Default:$DEFAULT_MEMORY
  -machine <typ> Machine type for cloud batch jobs. Default:$MACHINE_TYPE
                 Refer to https://cloud.google.com/compute/docs/general-purpose-machines#n4_series for more machine types.
  -disk <G>     Disk in Gb. Default: $DEFAULT_DISK
  -config <json> JSON file with import executor configs. Default: $CONFIG
  -cfg <config>=<value> Config values for jobs used as overrides.
               See the following for supported config options:
               https://github.com/datacommonsorg/data/blob/master/import-automation/executor/app/configs.py#L32
  -l <version> Update import's latest_version.txt to given version.
  -note '<msg>'  Add a message when updating latest version, recorded in GCS $NOTES_FILE
  -h           Show this help message.


To run an import locally:
  ./run_import.sh <manifest.json>
  For example:
    ./run_import.sh ../../scripts/us_fed/treasury_constant_maturity_rates/manifest.json
  It picks the import name from the manifest.

To run an import locally within a locally built docker container:
  ./run_import.sh -d dc-test-executor -docker <manifest.json>

  This uses the resource settings for cpu, memory from the manifest.json.
  This can be overridden with the flags above.

To run an import locally with prod docker image:
  ./run_import.sh -d prod -docker <manifest.json>

To run an import on cloud batch using a locally build docker image:
  ./run_import.sh -d dc-test-executor-$USER -batch <manifest.json>

To run an import on cloud batch with prod docker image:
  ./run_import.sh -batch <manifest.json>

"

function echo_log {
  echo "[I $(date +%Y-%m-%d:%H%M%S)]: $@" >> $LOG
}

function echo_fatal {
  echo "[FATAL: $(date +%Y-%m-%d:%H%M%S)]: $@" >> $LOG
  echo "Logs in $LOG"
  exit 1
}

function run_cmd {
  local cmd="$*"
  [[ -n "$DRY_RUN" ]] && echo_log "Command: $cmd" && return

  echo_log "Running command: $cmd"
  local start_time=$(date +%s)
  "$@" >> "$LOG" 2>&1
  local st=$?
  local end_time=$(date +%s)
  [[ "$st" == "0" ]] || echo_fatal "Failed to run command: $cmd"
  echo_log "Completed $cmd, status:$st, time:$(( $end_time - $start_time ))s"
  return $st
}

function parse_options {
  CMD="$0 $@ ($PWD)"
  while (( $# > 0 )); do
    case $1 in
      -p) shift; GCP_PROJECT="$1";;
      -e*) RUN_MODE="executor";;
      -do*) RUN_MODE="docker";;
      -ba*) RUN_MODE="batch";;
      -reg*) shift; REGION="$1";;
      -a) shift; ARTIFACT_REGISTRY="$1";;
      -b) shift; GCS_BUCKET="$1";;
      -re*)
        shift
        if [[ -z "$1" || ! -d "$1" ]]; then
          echo "Error: -repo requires a valid directory" >&2
          exit 1
        fi
        DATA_REPO=$(realpath "$1")
        ;;
      -cp*) shift; CPU="$1";;
      -me*) shift; MEMORY="$1";;
      -ma*) shift; MACHINE_TYPE="$1";;
      -i) shift; IMPORT_NAME="$1";;
      -d) shift; DOCKER_IMAGE="$1";;
      -dr*) DRY_RUN="1";;
      -o) shift; OUTPUT_DIR="$1";;
      -c*) shift; CONFIG_OVERRIDE="$CONFIG_OVERRIDE, $1";;
      -l) shift; IMPORT_VERSION="$1";;
      -no*) shift; NOTE="$1";;
      -h) echo "$USAGE" >&2; exit 1;;
      -x) set -x;;
      *) MANIFEST="$1";;
    esac
    shift
  done
  [[ -z "$MANIFEST" ]] && echo_fatal "No manifest specified. $USAGE"
  ARTIFACT_REGISTRY=${ARTIFACT_REGISTRY:-"gcr.io/$GCP_PROJECT"}

  LOG=${LOG:-"$TMP_DIR/run-import-$(date +%Y%m%d).log"}
  [[ -f "$LOG" ]] && ( for i in {1..10}; do echo "" >> $LOG; done )
  START_TS=$(date +%s)
  echo_log "Starting run_import: $CMD"

  # Stream logs to console in the background
  tail -f $LOG &
}

# Initialize gcloud credentials
function setup_gcloud {
  if [[ ! -f $HOME/.config/gcloud/application_default_credentials.json ]]; then
    echo_log "Setting up gcloud credentials..."
    run_cmd gcloud auth application-default login
  fi
}

# Returns the value of a parameter from an override or json dictionary or
# default
function get_param_value_json {
  local param="$1"; shift
  local override="$1"; shift
  local json="$1"; shift
  local default="$1"; shift

  # Use override value
  [[ -n "$override" ]] && echo "$override" && return

  # Get value from JSON
  value=$(grep "\"$param\"" <<< "$json" | head -1 | \
    sed -e "s/.*\"$param\" *: *//;s/\" *//;s/ *\".*$//;s/[},].*$//")

  # Return value or default
  echo ${value:-"$default"}
}

# Load import name and resources from a manifest file
function load_manifest {
  local manifest_file="$1"; shift
  if [ ! -f "$manifest_file" ]; then
    echo_fatal "Unable to find file '$manifest_file'"
  fi
  MANIFEST=$(cat "$manifest_file")
  local manifest_dir
  manifest_dir=$(realpath "$(dirname "$manifest_file")")
  if [[ -z "$DATA_REPO" || "$manifest_dir" != "$DATA_REPO/"* ]]; then
    echo_fatal "Manifest '$manifest_file' is not under DATA_REPO '$DATA_REPO'"
  fi
  IMPORT_DIR="${manifest_dir#"$DATA_REPO"/}"
  if [[ -n "$IMPORT_NAME" ]]; then
    grep -q "$IMPORT_NAME" "$manifest_file" || echo_fatal "Import $IMPORT_NAME not present in $manifest_file"
  fi
  IMPORT_NAME=$(get_param_value_json "import_name" "$IMPORT_NAME" "$MANIFEST" "")
  CPU=$(get_param_value_json "cpu" "$CPU" "$MANIFEST" "$DEFAULT_CPU")
  MEMORY=$(get_param_value_json "memory" "$MEMORY" "$MANIFEST" "$DEFAULT_MEMORY")
  DISK=$(get_param_value_json "disk" "$DISK" "$MANIFEST" "$DEFAULT_DISK")

  echo_log "Loaded manifest for $IMPORT_DIR:$IMPORT_NAME"
}

# Build a docker image locally if needed
function build_docker {
  if [[ "$DOCKER_IMAGE" == "dc-import-executor" ]] || [[ "$DOCKER_IMAGE" == "prod" ]]; then
    DOCKER_IMAGE="dc-import-executor"
    DOCKER_REMOTE="gcr.io/datcom-ci/$DOCKER_IMAGE"
    echo_log "Reusing latest $DOCKER_IMAGE"
    return
  fi
  # Skip docker build if running locally
  [[ "$RUN_MODE" == "executor" ]] && return
  echo_log "Building docker image $ARTIFACT_REGISTRY:$DOCKER_IMAGE from $DATA_REPO..."
  cwd="$PWD"
  cd $SCRIPT_DIR
  export DOCKER_BUILDKIT=1
  img=$DOCKER_IMAGE
  [[ "$RUN_MODE" != "docker" ]] && img="$ARTIFACT_REGISTRY/$DOCKER_IMAGE"
  run_cmd docker buildx build --build-context data=$DATA_REPO \
    --build-arg build_type=local --build-arg CACHE_BUSTER=$(date +%s) -f Dockerfile . \
    -t $img

  if [[ "$RUN_MODE" != "docker" ]]; then
    echo_log "Pushing docker image $img..."
    run_cmd docker push $img:latest
    DOCKER_REMOTE="$img"
  fi
  cd $cwd
}

# Get the latest import output from GCS
function get_latest_gcs_import_output {
  echo_log "Looking for import files on GCS at $GCS_BUCKET/$IMPORT_DIR/$IMPORT_NAME..."
  STAGING_VERSION=$(gcloud storage cat gs://$GCS_BUCKET/$IMPORT_DIR/$IMPORT_NAME/staging_version.txt)
  if [[ -n "$STAGING_VERSION" ]]; then
    echo_log "staging_version.txt: $STAGING_VERSION"
    run_cmd gcloud storage ls --long --recursive gs://$GCS_BUCKET/$IMPORT_DIR/$IMPORT_NAME/$STAGING_VERSION
    echo_log "View latest import files at: https://pantheon.corp.google.com/storage/browser/$GCS_BUCKET/$IMPORT_DIR/$IMPORT_NAME/$STAGING_VERSION"
  else
    echo_log "No files on GCS at $GCS_BUCKET/$IMPORT_DIR/$IMPORT_NAME"
  fi
}

# Add import version notes on GCS
function add_import_version_notes {
  local version="$1"; shift;
  local notes="$1"; shift
  local import_name="$1"; shift
  local import_dir="$1"; shift

  import_name=${import_name:-"$IMPORT_NAME"}
  import_dir=${import_dir:-"$IMPORT_DIR"}

  # Check if the version exists
  gcs_ver_dir="gs://$GCS_BUCKET/$import_dir/$import_name/$version"
  echo_log "Looking for import version: $gcs_ver_dir"
  dir=$(gcloud storage ls "$gcs_ver_dir")
  [[ -z "$dir" ]] && echo_fatal "Unable to find latest version dir $gcs_ver_dir"

  # fetch any existing notes
  tmp_note_file="$TMP_DIR/import-note-$import_name.txt"
  gcloud storage cat "$gcs_ver_dir/$NOTES_FILE" > $tmp_note_file 2>/dev/null

  # Update notes on GCS
  new_notes="[$(date +%Y-%m-%d:%H:%M:%S)]: Update by $USER, Note: $notes"
  echo_log "Adding note to $gcs_ver_dir/$NOTES_FILE: $new_notes"
  echo "$new_notes" >> $tmp_note_file

  run_cmd gcloud storage cp $tmp_note_file $gcs_ver_dir/$NOTES_FILE
}

# Get the config overrides for import executor
function get_import_config {
  # Create an import config file based on default configs.
  # Drop any references to local files for cloud jobs
  options="gcp_project_id:$GCP_PROJECT gcs_project_id:$GCP_PROJECT storage_prod_bucket_name:$GCS_BUCKET"
  config_file=${config_file:-"$TMP_DIR/config-overrides-$IMPORT_NAME.json"}
  ignore_params="/tmp"
  [[ "$RUN_MODE" == "executor" ]] && ignore_params="NONE"
  [[ -f "$CONFIG" ]] && grep -v "$ignore_params" $CONFIG > $config_file

  # Get config overrides from manifest if any
  manifest_overrides=$(echo "$MANIFEST" | jq -r ".import_specifications[] | select(.import_name == \"$IMPORT_NAME\") | .config_override" | \
                       grep ":" | sed -e 's/ *: */:/g;s/"//g')

  # Add all config overrides to the config
  config_vals=$(echo "$manifest_overrides" "$CONFIG_OVERRIDE" "$options" | \
                sed -e 's/ *: */:/;s/"//g;s/,//g')
  if [[ -n "$IMPORT_VERSION" ]]; then
    config_vals="$config_vals import_version_override:$IMPORT_VERSION"
  fi
  ver_override=$(grep -o "import_version_override:[^ ]*" <<< "$config_vals")
  if [[ -n "$ver_override" ]]; then
    IMPORT_VERSION=$(cut -d: -f2 <<< "$ver_override")
    get_latest_gcs_import_output
    # Add config to update version.
    add_import_version_notes "$IMPORT_VERSION" "Updating latest $IMPORT_NAME from: $STAGING_VERSION to: $IMPORT_VERSION, $NOTE"
  fi
  for c_v in $config_vals; do
    param=$(cut -d: -f1 <<< "$c_v")
    val=$(cut -d: -f2- <<< "$c_v")

    # Check if param is valid and listed in config.py
    is_param_valid=$(grep "\<$param\>" $SCRIPT_DIR/app/configs.py)
    [[ -z "$is_param_valid" ]] && echo_fatal "Unknown import config: '$param':$val"

    # Add double quotes for value if not a bool or int
    is_quoted_val=$(egrep -vi "true|false|^[0-9\.]+$" <<< $val)
    [[ -n "$is_quoted_val" ]] && val=\'$val\'

    # Add the param to import config
    sed -i "s|^ *   }|    , \"$param\": $val\n&|;s/'/\"/g;" $config_file
  done

  jq -e 'type == "object"' "$config_file" > /dev/null || echo_fatal "Invalid JSON in config file: $config_file"
  IMPORT_CONFIG_JSON=$(jq -c '.configs // {}' "$config_file")
  BATCH_IMPORT_CONFIG_JSON=$(jq -c '(.configs // {}) + {"invoke_import_validation": false, "invoke_differ_tool": false}' "$config_file")
  SKIP_VALIDATION=$(jq -r '((.configs // {}).invoke_import_validation | if . == null then true else . end | tostring | ascii_downcase) == "false"' "$config_file")
  SKIP_GCS_UPLOAD=$(jq -r '((.configs // {}).skip_gcs_upload | if . == null then false else . end | tostring | ascii_downcase) == "true"' "$config_file")
  if [[ "$SKIP_VALIDATION" == "true" || "$SKIP_GCS_UPLOAD" == "true" ]]; then
    RUN_SEPARATE_VALIDATOR="false"
    EXECUTOR_IMPORT_CONFIG_JSON="$IMPORT_CONFIG_JSON"
  else
    RUN_SEPARATE_VALIDATOR="true"
    EXECUTOR_IMPORT_CONFIG_JSON="$BATCH_IMPORT_CONFIG_JSON"
  fi
  IMPORT_CONFIG=$(echo "$IMPORT_CONFIG_JSON" | sed -e 's/"/\\"/g')
  IMPORT_CONFIG_FILE=$config_file
  echo_log "Using import config: $IMPORT_CONFIG_JSON"
  if [[ "$RUN_SEPARATE_VALIDATOR" == "true" ]]; then
    echo_log "Executor import config (inline validation disabled): $EXECUTOR_IMPORT_CONFIG_JSON"
  fi
}

# Add a unit to the value if it doesn't have it.
function add_value_unit {
  local val="$1"; shift
  local unit="$1"; shift

  has_unit=$(egrep "[^0-9\.]" <<< "$val")
  [[ -z "$has_unit" ]] && val="${val}${unit}"
  echo "$val"
}

# Run an import locally
function run_import_executor {
  echo_log "Running $IMPORT_DIR:$IMPORT_NAME locally..."
  OUTPUT_DIR=${OUTPUT_DIR:-$TMP_DIR/$IMPORT_NAME}
  mkdir -p $OUTPUT_DIR

  # Setup local files
  if [[ ! -f "$TMP_DIR/import-tool/import-tool.jar" ]]; then
    mkdir -p $TMP_DIR/import-tool
    run_cmd wget "https://storage.googleapis.com/datacommons_public/import_tools/import-tool.jar" \
      -O $TMP_DIR/import-tool/import-tool.jar
  fi

  get_import_config

  run_cmd $SCRIPT_DIR/run_local_executor.sh \
    --import_name=$IMPORT_DIR:$IMPORT_NAME \
    --output_dir=$OUTPUT_DIR \
    --config_override=$IMPORT_CONFIG_FILE \
    --repo_dir=$DATA_REPO

  echo_log "Completed local run for import $IMPORT_DIR:$IMPORT_NAME"
  echo_log "Output files in $OUTPUT_DIR"
}

# Run an import locally through docker
function run_import_docker {
  echo_log "Running $IMPORT_DIR:$IMPORT_NAME on docker locally..."
  # Pull docker image if remote
  if [[ -n "$DOCKER_REMOTE" ]]; then
    img=$DOCKER_REMOTE
    run_cmd docker pull $DOCKER_REMOTE:latest
  else
    img=$DOCKER_IMAGE
  fi

  # Run the import within docker container
  export GCLOUD_CONFIG_DIR=$HOME/.config/gcloud
  get_import_config
  run_cmd docker run --mount type=bind,source=$GCLOUD_CONFIG_DIR,target=/root/.config/gcloud \
    --cpus=$CPU --memory=$(add_value_unit $MEMORY "G") $img \
    --import_name=$IMPORT_DIR:$IMPORT_NAME \
    --import_config="$EXECUTOR_IMPORT_CONFIG_JSON"

  if [[ "$RUN_SEPARATE_VALIDATOR" == "true" ]]; then
    echo_log "Running validator (BQ differ) for $IMPORT_DIR:$IMPORT_NAME on docker locally..."
    run_cmd docker run --mount type=bind,source=$GCLOUD_CONFIG_DIR,target=/root/.config/gcloud \
      --cpus=$CPU --memory=$(add_value_unit $MEMORY "G") \
      --entrypoint python $img \
      /data/import-automation/validator/main.py \
      --import_name=$IMPORT_DIR:$IMPORT_NAME \
      --import_config="$IMPORT_CONFIG_JSON" \
      --run_bq_differ
  fi

  echo_log "Completed docker run for $IMPORT_DIR:$IMPORT_NAME"
  echo_log "To view logs, see 'docker ps -a; docker log <container>'"

  get_latest_gcs_import_output
}


# Generate the json config for cloud batch job
function get_cloud_batch_config {
  local batch_config_file="$1"

  cpu_milli=$(($CPU * 1000))
  memory_mib=$(( $(grep -o "[0-9]*" <<< $MEMORY) * 1024 ))
  disk_gib=$(( 10#$(grep -o "[0-9]*" <<< "${DISK:-$(($memory_mib / 1000 * 5))}" | head -1) ))

  batch_config_file=${batch_config_file:-"$TMP_DIR/cloud-batch-config-$IMPORT_NAME.json"}
  get_import_config

  local runnables_json
  if [[ "$RUN_SEPARATE_VALIDATOR" == "true" ]]; then
    runnables_json=$(jq -n \
      --arg image "${DOCKER_REMOTE}:latest" \
      --arg import_name "${IMPORT_DIR}:${IMPORT_NAME}" \
      --arg exec_config "${EXECUTOR_IMPORT_CONFIG_JSON}" \
      --arg val_config "${IMPORT_CONFIG_JSON}" \
      '[
        {
          "container": {
            "imageUri": $image,
            "commands": [
              "--import_name=\($import_name)",
              "--import_config=\($exec_config)"
            ]
          }
        },
        {
          "container": {
            "imageUri": $image,
            "entrypoint": "python",
            "commands": [
              "/data/import-automation/validator/main.py",
              "--import_name=\($import_name)",
              "--import_config=\($val_config)",
              "--run_bq_differ"
            ]
          }
        }
      ]')
  else
    runnables_json=$(jq -n \
      --arg image "${DOCKER_REMOTE}:latest" \
      --arg import_name "${IMPORT_DIR}:${IMPORT_NAME}" \
      --arg exec_config "${EXECUTOR_IMPORT_CONFIG_JSON}" \
      '[
        {
          "container": {
            "imageUri": $image,
            "commands": [
              "--import_name=\($import_name)",
              "--import_config=\($exec_config)"
            ]
          }
        }
      ]')
  fi

  jq -n \
    --argjson runnables "$runnables_json" \
    --argjson cpu_milli "${cpu_milli}" \
    --argjson memory_mib "${memory_mib}" \
    --arg gcs_bucket "${GCS_BUCKET}" \
    --arg gcs_mount_path "${GCS_MOUNT_PATH}" \
    --arg machine_type "${MACHINE_TYPE}" \
    --argjson disk_gib "${disk_gib}" \
    '
    # Volume mountOptions UID/GID must match non-root USER in import-automation/executor/Dockerfile.
    {
      "taskGroups": [
        {
          "taskSpec": {
            "runnables": $runnables,
            "computeResource": {
              "cpuMilli": $cpu_milli,
              "memoryMib": $memory_mib
            },
            "volumes": [
              {
                "gcs": {
                  "remotePath": $gcs_bucket
                },
                "mountPath": $gcs_mount_path,
                "mountOptions": [
                  "-o",
                  "allow_other",
                  "--uid=10001",
                  "--gid=10001"
                ]
              }
            ]
          },
          "taskCount": 1,
          "parallelism": 1
        }
      ],
      "allocationPolicy": {
        "instances": [
          {
            "policy": {
              "machineType": $machine_type,
              "provisioningModel": "STANDARD",
              "bootDisk": {
                "image": "projects/debian-cloud/global/images/family/debian-12",
                "size_gb": $disk_gib
              }
            },
            "installOpsAgent": true
          }
        ]
      },
      "logsPolicy": {
        "destination": "CLOUD_LOGGING"
      }
    }' > "$batch_config_file"
  echo "$batch_config_file"
}

# Run an import as a cloud batch job
function run_import_batch {
  echo_log "Running import $IMPORT_NAME as a cloud batch job..."

  sanitized_name=$(echo "${IMPORT_NAME,,}" | tr -s '_' '-')
  # Keep total <= 60 chars (Cloud Batch limit is 63) while keeping user and timestamp.
  local suffix="-${USER}-$(date +%Y%m%d-%H%M%S)"
  local prefix="${sanitized_name:0:$((60 - ${#suffix}))}"
  JOB_NAME="${prefix%-}${suffix}"
  batch_config=$(get_cloud_batch_config)
  echo_log "Using cloud batch config $batch_config: $(cat $batch_config)"
  run_cmd gcloud batch jobs submit "${JOB_NAME}" \
    --project "${GCP_PROJECT}" \
    --location "${REGION}" \
    --config=$batch_config

  if [ $? -eq 0 ]; then
    echo_log "Batch job submitted successfully for import $JOB_NAME"
  else
    echo_log "ERROR: Job submission failed for $JOB_NAME"
  fi

  run_cmd gcloud --project="$GCP_PROJECT" batch jobs describe --location="$REGION" "$JOB_NAME"
  echo_log "To view the jobs status, run the command:
gcloud --project=$GCP_PROJECT batch jobs describe --location=$REGION $JOB_NAME"
}

# Return if script is being sourced
(return 0 2>/dev/null) && return

# Kill all child tasks on exit
trap "trap - SIGTERM && kill -- -$$" SIGINT SIGTERM EXIT

parse_options "$@"
setup_gcloud
load_manifest "$MANIFEST"
build_docker "$DOCKER_IMAGE"
if [[ "$RUN_MODE" == "executor" ]]; then
  run_import_executor
fi
if [[ "$RUN_MODE" == "docker" ]]; then
  run_import_docker
fi
if [[ "$RUN_MODE" == "batch" ]]; then
  run_import_batch
fi

END_TS=$(date +%s)
echo_log "Completed: $CMD, time:$(( $END_TS - $START_TS ))s
Logs in $LOG"
