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
"""Unit tests for probe_source_url.py."""

import importlib.util
from pathlib import Path
import unittest

_MODULE_PATH = Path(__file__).with_name('probe_source_url.py')
_SPEC = importlib.util.spec_from_file_location('probe_source_url', _MODULE_PATH)
probe_source_url = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe_source_url)


class ProbeSourceUrlTest(unittest.TestCase):

    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            probe_source_url._check_public_host('file:///etc/passwd')

    def test_rejects_localhost_and_internal_suffixes(self):
        for url in (
                'http://localhost:8080/data.csv',
                'https://metadata.google.internal/computeMetadata/v1/',
                'http://printer.local/status',
        ):
            with self.assertRaises(ValueError):
                probe_source_url._check_public_host(url)

    def test_expects_data_payload(self):
        self.assertTrue(
            probe_source_url._expects_data_payload(
                'https://example.org/files/data_2025.CSV'))
        self.assertTrue(
            probe_source_url._expects_data_payload(
                'https://example.org/files/archive.zip?download=1'))
        self.assertFalse(
            probe_source_url._expects_data_payload(
                'https://example.org/datasets/overview'))


if __name__ == '__main__':
    unittest.main()
