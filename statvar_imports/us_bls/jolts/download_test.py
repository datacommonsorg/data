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
"""Unit tests for the BLS JOLTS download script."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_bls.jolts import download


class DownloadTest(unittest.TestCase):

    def test_download_all_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target_dir = os.path.join(tmpdir, 'nested', 'input_files')
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=b'series_id\tyear\n') as req:
                written = download.download_all(target_dir)

            self.assertEqual(len(written), 7)
            self.assertEqual(req.call_count, 7)
            for call in req.call_args_list:
                self.assertEqual(call.kwargs['headers'],
                                 {'User-Agent': 'support@datacommons.org'})
                self.assertEqual(call.kwargs['method'], 'GET')
                self.assertEqual(call.kwargs['output'], 'bytes')
            for path in written:
                self.assertTrue(os.path.exists(path))
                with open(path, 'rb') as f:
                    self.assertEqual(f.read(), b'series_id\tyear\n')
            self.assertEqual(
                len([
                    n for n in os.listdir(target_dir) if n.startswith('.tmp_')
                ]),
                0,
            )

    def test_download_file_none_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, 'out.csv')
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaises(RuntimeError):
                    download.download_file('https://example.com/jt.series',
                                           out_path)
            self.assertFalse(os.path.exists(out_path))

    def test_download_file_empty_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, 'out.csv')
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=b''):
                with self.assertRaises(RuntimeError):
                    download.download_file('https://example.com/jt.series',
                                           out_path)
            self.assertFalse(os.path.exists(out_path))


if __name__ == '__main__':
    unittest.main()
