# Copyright 2020 Google LLC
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
Local import executor. Run '. run_local_executor.sh --help' for usage.

The local executor runs an import from a local checkout of the repository and
produces the data files of an import specified by its absolute import name of
the form <path to the directory containing the manifest>:<import name>.
"""

import dataclasses
import json
import os

from absl import app
from absl import flags
from app import configs
from app.executor import import_executor
from app.executor import import_target
from app.service import file_uploader

_IMPORT_NAME_FORM = '''
<path to the directory containing the manifest>:<import name>
'''.strip()

_DEFAULT_REPO_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        name='import_name',
        default=None,
        help=('Absolute import name of the import to execute of the form '
              f'{_IMPORT_NAME_FORM}.'),
        short_name='i')
    flags.DEFINE_string(name='output_dir',
                        default='.',
                        help='Path to the output directory.',
                        short_name='o')
    flags.mark_flag_as_required('import_name')
    flags.register_validator('import_name',
                             import_target.is_absolute_import_name,
                             message=('--import_name must be of the form '
                                      f'{_IMPORT_NAME_FORM}.'))
    flags.DEFINE_string('config_override', "config_override_test.json",
                        'Config file with overridden parameters.')
    flags.DEFINE_string('repo_dir', _DEFAULT_REPO_DIR, 'Local repo directory.')


def _override_configs(filename: str,
                      config: configs.ExecutorConfig) -> configs.ExecutorConfig:
    # Read configs from the local file.
    d = json.load(open(filename))

    # Update config with any fields and values provided in the local file.
    # In case of any errors, the line below will raise an Exception which will
    # report the problem which shoud be fixed in the local config json file.
    return dataclasses.replace(config, **d["configs"])


def main(_):
    """Runs the local executor."""
    config = configs.ExecutorConfig(user_script_env=os.environ)
    config = _override_configs(FLAGS.config_override, config)
    executor = import_executor.ImportExecutor(
        uploader=file_uploader.LocalFileUploader(output_dir=FLAGS.output_dir),
        config=config,
        local_repo_dir=FLAGS.repo_dir)
    results = executor.execute_imports_on_update(FLAGS.import_name)
    print(results)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
