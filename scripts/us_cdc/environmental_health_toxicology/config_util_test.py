# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
import os
import sys
import tempfile
import unittest

_MODULE_DIR = os.path.dirname(__file__)
sys.path.insert(0, _MODULE_DIR)

try:
    from . import config_util
except ImportError:
    import config_util


class TestConfigUtil(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_loads_relative_config_from_module_dir(self):
        cfg_path = os.path.join(self.tmpdir.name, "custom_configs.json")
        expected = [{"import_name": "CDCPM25", "files": []}]
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(expected, f)

        result = config_util.load_configs("custom_configs.json",
                                          "CDCPM25",
                                          module_dir=self.tmpdir.name)
        self.assertEqual(result, expected)

    def test_falls_back_to_local_import_configs_when_import_missing(self):
        primary_path = os.path.join(self.tmpdir.name, "remote_configs.json")
        local_path = os.path.join(self.tmpdir.name, "import_configs.json")
        with open(primary_path, "w", encoding="utf-8") as f:
            json.dump([{"import_name": "OTHER_IMPORT", "files": []}], f)
        local_cfg = [{"import_name": "CDCPM25", "files": [{"url": "x"}]}]
        with open(local_path, "w", encoding="utf-8") as f:
            json.dump(local_cfg, f)

        result = config_util.load_configs(primary_path,
                                          "CDCPM25",
                                          module_dir=self.tmpdir.name)
        self.assertEqual(result, local_cfg)


if __name__ == "__main__":
    unittest.main()
