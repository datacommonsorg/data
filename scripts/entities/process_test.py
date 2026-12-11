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
"""Unit tests for scripts/entities/process.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..',
                                          '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.entities import process


class TestEntitiesProcess(unittest.TestCase):

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.test_dir = self._tmp_dir.name
        self.fake_script_path = os.path.join(self.test_dir, 'process.py')

    def tearDown(self):
        self._tmp_dir.cleanup()

    def test_process_provenance_converts_textproto_and_skips_provisional_nodes(
            self):
        version_dir = os.path.join(self.test_dir, 'Provenance', '2026-12-01')
        nested_dir = os.path.join(version_dir, 'nested')
        os.makedirs(nested_dir)

        sources_textproto = os.path.join(version_dir,
                                         'dataset_sources.textproto')
        with open(sources_textproto, 'w', encoding='utf-8') as f:
            f.write("""
dataset_source: {
  name: "Test Source"
  url: "https://example.com"
  datasets: [
    {
      name: "Test Dataset"
      url: "https://example.com/dataset"
    }
  ]
}
""")

        import_textproto = os.path.join(nested_dir, 'test_import.textproto')
        with open(import_textproto, 'w', encoding='utf-8') as f:
            f.write("""
import: {
  import_name: "TestImport"
  dataset_name: "Test Dataset"
  provenance_description: "Test provenance"
  category: STATS
}
""")

        existing_mcf = os.path.join(version_dir, 'existing.mcf')
        existing_content = 'Node: dcid:dc/base/Existing\ntypeOf: dcid:Provenance\n'
        with open(existing_mcf, 'w', encoding='utf-8') as f:
            f.write(existing_content)

        with (
                mock.patch.object(process, '__file__', self.fake_script_path),
                mock.patch.object(process.generate_provisional_nodes,
                                  'generate_provisional_nodes') as mock_gen,
        ):
            ret = process.process('Provenance', '2026-12-01')

        self.assertEqual(ret, 0)
        mock_gen.assert_not_called()

        sources_mcf = os.path.join(version_dir, 'dataset_sources.mcf')
        self.assertTrue(os.path.exists(sources_mcf))
        with open(sources_mcf, 'r', encoding='utf-8') as f:
            sources_out = f.read()
        self.assertIn('Node: dcid:dc/s/TestSource', sources_out)
        self.assertIn('Node: dcid:dc/d/TestSource_TestDataset', sources_out)

        import_mcf = os.path.join(nested_dir, 'test_import.mcf')
        self.assertTrue(os.path.exists(import_mcf))
        with open(import_mcf, 'r', encoding='utf-8') as f:
            import_out = f.read()
        self.assertIn('Node: dcid:dc/base/TestImport', import_out)
        self.assertIn('source: dcid:dc/s/TestSource', import_out)
        self.assertIn('isPartOf: dcid:dc/d/TestSource_TestDataset', import_out)
        self.assertIn('typeOf: dcid:Provenance', import_out)

        with open(existing_mcf, 'r', encoding='utf-8') as f:
            self.assertEqual(f.read(), existing_content)
        self.assertFalse(
            os.path.exists(os.path.join(self.test_dir,
                                        'provisional_nodes.mcf')))

    def test_process_schema_runs_provisional_nodes_and_skips_manifest_to_mcf(
            self):
        custom_output = os.path.join(self.test_dir, 'out')
        expected_local_path = os.path.abspath(
            os.path.join(self.test_dir, 'Schema', '2026-12-01'))

        with (
                mock.patch.object(process, '__file__', self.fake_script_path),
                mock.patch.object(process.manifest_to_mcf, 'process_directory')
                as mock_manifest,
                mock.patch.object(process.generate_provisional_nodes,
                                  'generate_provisional_nodes') as mock_gen,
        ):
            ret = process.process('Schema',
                                  '2026-12-01',
                                  output_dir=custom_output)

        self.assertEqual(ret, 0)
        mock_manifest.assert_not_called()
        mock_gen.assert_called_once_with(expected_local_path,
                                         output_dir=custom_output)

    def test_process_schema_default_output_dir(self):
        expected_local_path = os.path.abspath(
            os.path.join(self.test_dir, 'Schema', '2026-12-01'))
        expected_output_dir = os.path.abspath(self.test_dir)

        with (
                mock.patch.object(process, '__file__', self.fake_script_path),
                mock.patch.object(process.manifest_to_mcf, 'process_directory')
                as mock_manifest,
                mock.patch.object(process.generate_provisional_nodes,
                                  'generate_provisional_nodes') as mock_gen,
        ):
            ret = process.process('Schema', '2026-12-01')

        self.assertEqual(ret, 0)
        mock_manifest.assert_not_called()
        mock_gen.assert_called_once_with(expected_local_path,
                                         output_dir=expected_output_dir)


if __name__ == '__main__':
    unittest.main()
