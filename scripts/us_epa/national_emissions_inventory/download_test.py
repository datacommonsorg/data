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

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _MODULE_DIR)

import download


def _fake_7z_extract(cmd, check=True):
    """Emulates `7z x <archive> -o<dest> -y` using Python's zipfile module."""
    del check
    archive_path = cmd[2]
    dest_dir = cmd[3][2:]  # strip '-o'
    with zipfile.ZipFile(archive_path, 'r') as zf:
        zf.extractall(dest_dir)
    return subprocess.CompletedProcess(cmd, 0)


class DownloadTest(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.download_dir = os.path.join(self.temp_dir, 'input_files')
        self.progress_file = os.path.join(self.temp_dir, 'in_progress.json')
        os.makedirs(self.download_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.temp_dir)

    def test_extract_nested_zips_flattens_and_removes_inner_zips(self):
        extract_dir = os.path.join(self.download_dir,
                                   '2023nei_nonroad_byregion')
        os.makedirs(extract_dir, exist_ok=True)

        inner_zip_1 = os.path.join(extract_dir, 'eis_report_38222_r1.zip')
        inner_zip_2 = os.path.join(extract_dir, 'eis_report_38223_r2.zip')
        with zipfile.ZipFile(inner_zip_1, 'w') as zf:
            zf.writestr('esg_cty_scc_38222.csv', 'col1\n1\n')
        with zipfile.ZipFile(inner_zip_2, 'w') as zf:
            zf.writestr('esg_cty_scc_38223.csv', 'col1\n2\n')

        with mock.patch('download.subprocess.run',
                        side_effect=_fake_7z_extract) as mock_run:
            download.extract_nested_zips(extract_dir)

        self.assertEqual(mock_run.call_count, 2)
        extracted_files = sorted(os.listdir(extract_dir))
        self.assertEqual(extracted_files,
                         ['esg_cty_scc_38222.csv', 'esg_cty_scc_38223.csv'])

    def test_download_and_unzip_extracts_nested_zip_end_to_end(self):
        # Build an outer zip containing a nested zip containing a CSV
        inner_zip_path = os.path.join(self.temp_dir, 'eis_report_38211.zip')
        with zipfile.ZipFile(inner_zip_path, 'w') as zf:
            zf.writestr('emis_sum_proc_38211.csv', 'fips code\n1001\n')

        outer_zip_path = os.path.join(
            self.temp_dir, '2023nei_facility_process_byregion_21jul2026.zip')
        with zipfile.ZipFile(outer_zip_path, 'w') as zf:
            zf.write(inner_zip_path, arcname='eis_report_38211.zip')

        with open(outer_zip_path, 'rb') as f:
            outer_bytes = f.read()

        fake_resp = mock.MagicMock()
        fake_resp.status_code = 200
        fake_resp.iter_content.return_value = [outer_bytes]
        fake_resp.raise_for_status.return_value = None
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        fake_session = mock.MagicMock()
        fake_session.get.return_value = fake_resp
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = False

        config_item = {
            'url': 'https://gaftp.epa.gov/air/nei/2023/data_summaries/'
                   '2023nei_facility_process_byregion_21jul2026.zip',
            'folder': '2023nei_facility_process_byregion',
        }

        with mock.patch.object(download, 'DOWNLOAD_PATH', self.download_dir), \
             mock.patch.object(download, 'PROGRESS_FILE', self.progress_file), \
             mock.patch('download._create_session', return_value=fake_session), \
             mock.patch('download.subprocess.run', side_effect=_fake_7z_extract):
            result = download.download_and_unzip(config_item)

        self.assertIn('Successfully processed', result)
        fake_session.get.assert_called_once_with(
            config_item['url'],
            timeout=download.REQUEST_TIMEOUT,
            stream=True,
        )
        extract_dir = os.path.join(self.download_dir,
                                   '2023nei_facility_process_byregion')
        self.assertEqual(os.listdir(extract_dir), ['emis_sum_proc_38211.csv'])
        with open(self.progress_file, 'r') as f:
            saved = json.load(f)
        self.assertEqual(saved, [config_item['url']])

    def test_create_session_configures_retries(self):
        session = download._create_session()
        try:
            adapter = session.get_adapter('https://gaftp.epa.gov/')
            self.assertEqual(adapter.max_retries.total, download.MAX_RETRIES)
            self.assertEqual(adapter.max_retries.backoff_factor,
                             download.RETRY_BACKOFF_FACTOR)
            self.assertEqual(tuple(adapter.max_retries.status_forcelist),
                             download.RETRY_STATUS_CODES)
        finally:
            session.close()

    def test_download_and_unzip_raises_on_http_error(self):
        config_item = {
            'url': 'https://gaftp.epa.gov/air/nei/2023/bad.zip',
            'folder': '2023nei_bad',
        }
        fake_session = mock.MagicMock()
        fake_session.get.side_effect = requests.exceptions.HTTPError('404')
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = False
        with mock.patch.object(download, 'DOWNLOAD_PATH', self.download_dir), \
             mock.patch.object(download, 'PROGRESS_FILE', self.progress_file), \
             mock.patch('download._create_session', return_value=fake_session):
            with self.assertRaises(requests.exceptions.HTTPError):
                download.download_and_unzip(config_item)

    def test_main_raises_runtime_error_when_any_download_fails(self):
        fake_config = [{
            'url': 'https://gaftp.epa.gov/air/nei/2023/fail.zip',
            'folder': '2023nei_fail',
        }]
        with mock.patch.object(download, 'DOWNLOAD_PATH', self.download_dir), \
             mock.patch.object(download, 'PROGRESS_FILE', self.progress_file), \
             mock.patch.object(download, 'DOWNLOAD_CONFIG', fake_config), \
             mock.patch('download.download_and_unzip',
                        side_effect=requests.exceptions.ConnectionError(
                            'timeout')):
            with self.assertRaises(RuntimeError):
                download.main()

    def test_save_progress_thread_safe(self):
        urls = [f'https://example.com/file_{i}.zip' for i in range(20)]
        with mock.patch.object(download, 'PROGRESS_FILE', self.progress_file):
            threads = [
                threading.Thread(target=download.save_progress, args=(u,))
                for u in urls
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        with open(self.progress_file, 'r') as f:
            saved = json.load(f)
        self.assertEqual(saved, sorted(urls))


if __name__ == '__main__':
    unittest.main()
