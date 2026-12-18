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
"""
Import executor entrypoint.
"""
import dataclasses
import json
import logging
import os
import sys
import time

REPO_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_DIR not in sys.path:
    sys.path.append(REPO_DIR)
_UTIL_DIR = os.path.join(REPO_DIR, 'util')
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

from absl import app
from absl import flags
from app import configs
from app.executor import import_executor
from app.executor import manifest_utils
from app.executor.import_executor import ImportStage
from app.executor.import_executor import ImportStatus
from app.service import file_uploader
from google.cloud import secretmanager
import log_util

from util import redaction

_FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('import_name', '', 'Absoluate import name.')
    flags.DEFINE_string('import_config', '{}', 'Import executor configuration.')
    flags.DEFINE_boolean(
        'enable_cloud_logging', True,
        'Enable Google Cloud Logging for proper severity levels in GCP.')


def _override_configs(import_name: str, import_dir: str,
                      config: configs.ExecutorConfig,
                      import_config: str) -> configs.ExecutorConfig:
    """
    Overrides import configs in the following order:
    Values from latter configs will overwrite the values from the former configs.
      - Base config (configs.py)
      - Local config (config_override.json)
      - Cloud config (secret manager)
      - Manifest config (manifest.json)
      - User config (command line)
    """
    _register_config_secrets(config)
    user_config = json.loads(import_config)
    redaction.register_secrets_from_mapping(user_config)
    # Use user provided config for further config processing.
    config = dataclasses.replace(config, **user_config)
    _register_config_secrets(config)

    local_config = {}
    if config.config_override_file:
        override_file = os.path.join(REPO_DIR, config.config_override_file)
        logging.info(
            f'Reading import config from override file {override_file}')
        with open(override_file, "r") as f:
            local_config = json.load(f)
            redaction.register_secrets_from_mapping(local_config)
            config = dataclasses.replace(config,
                                         **local_config.get("configs", {}))
            _register_config_secrets(config)

    cloud_config = {}
    if config.import_config_secret:
        version_id = 'latest'
        secret_id = f"projects/{config.gcp_project_id}/secrets/{config.import_config_secret}/versions/{version_id}"
        logging.info(f'Reading import config from secret {secret_id}')
        secret_value = secretmanager.SecretManagerServiceClient(
        ).access_secret_version(name=secret_id).payload.data.decode("UTF-8")
        cloud_config = json.loads(secret_value)
        redaction.register_secrets_from_mapping(cloud_config)
        config = dataclasses.replace(config, **cloud_config.get("configs", {}))
        _register_config_secrets(config)

    manifest_path = os.path.join(config.local_repo_dir, import_dir,
                                 config.manifest_filename)
    logging.info('Overriding config from manifest %s', manifest_path)
    manifest_config = manifest_utils.parse_manifest(manifest_path)
    logging.info(f'Import manifest:'
                 f' {json.dumps(redaction.redact_dict(manifest_config))}')
    import_spec = manifest_utils.get_import_spec(manifest_config, import_name)
    if import_spec:
        override_spec = import_spec.get("config_override", {})
        redaction.register_secrets_from_mapping(override_spec)
        config = dataclasses.replace(config, **override_spec)
        _register_config_secrets(config)

    config = dataclasses.replace(config, **user_config)
    _register_config_secrets(config)
    return config


def _register_config_secrets(config: configs.ExecutorConfig) -> None:
    """Registers runtime secrets from ExecutorConfig and process environment."""
    redaction.register_secrets(config.dc_api_key, config.autopush_dc_api_key)
    redaction.register_secrets_from_mapping(config.user_script_env)
    redaction.register_secrets_from_cli_args(config.user_script_args)
    redaction.register_secrets_from_mapping(os.environ)


def run_import_job(absolute_import_name: str, import_config: str):
    """
    Invokes import update workflow.
    """
    redaction.register_secrets_from_mapping(os.environ)
    logging.info(f'Running import {absolute_import_name}')
    start_time = time.time()
    import_dir, import_name = absolute_import_name.split(':', 1)
    base_config = configs.ExecutorConfig()
    config = _override_configs(import_name, import_dir, base_config,
                               import_config)
    _register_config_secrets(config)
    if config.use_autopush_dc_api:
        os.environ['DC_API_KEY'] = config.autopush_dc_api_key
        os.environ['DC_API_ROOT'] = 'https://autopush.api.datacommons.org'
    else:
        os.environ['DC_API_KEY'] = config.dc_api_key
        os.environ['DC_API_ROOT'] = 'https://api.datacommons.org'
    executor = import_executor.ImportExecutor(
        uploader=file_uploader.GCSFileUploader(
            project_id=config.gcs_project_id,
            bucket_name=config.storage_prod_bucket_name),
        config=config,
        local_repo_dir=config.local_repo_dir)
    import_executor.log_import_status(import_name, ImportStage.INIT,
                                      ImportStatus.SUCCESS)
    result = executor.execute_imports_on_update(absolute_import_name)
    import_executor.log_import_status(import_name, ImportStage.FINISH,
                                      result.status)
    logging.info(f'Import result: {result}')
    elapsed_time_secs = int(time.time() - start_time)
    message = (f"Import Job [{absolute_import_name}] completed with status= "
               f"[{result.status}] in [{elapsed_time_secs}] seconds.)")
    logging.info(message)
    if result.status != ImportStatus.SUCCESS:
        return 1
    return 0


def main(_):
    log_util.configure_logging(_FLAGS.enable_cloud_logging)
    return run_import_job(_FLAGS.import_name, _FLAGS.import_config)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
