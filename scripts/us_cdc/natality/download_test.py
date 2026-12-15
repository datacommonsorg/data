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
"""Tests for download.py of the CDC Natality import automation."""

import itertools
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

try:
    from . import download
except ImportError:
    _SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
    if _SCRIPT_PATH not in sys.path:
        sys.path.append(_SCRIPT_PATH)
    import download


class DownloadTest(unittest.TestCase):

    def test_chrome_options_configuration(self):
        """Verifies Chrome options include headless, sandbox, and download prefs."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(download.webdriver, 'Chrome') as mock_chrome:
                mock_driver = MagicMock()
                mock_chrome.return_value = mock_driver

                download.create_chrome_driver(tmp_dir, headless=True)
                mock_chrome.assert_called_once()
                call_kwargs = mock_chrome.call_args[1]
                options = call_kwargs['options']
                self.assertIn('--headless=new', options.arguments)
                self.assertIn('--no-sandbox', options.arguments)
                self.assertIn('--disable-dev-shm-usage', options.arguments)
                mock_driver.execute_cdp_cmd.assert_called_once_with(
                    'Page.setDownloadBehavior', {
                        'behavior': 'allow',
                        'downloadPath': tmp_dir
                    })

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_timeout(self, _):
        """Verifies TimeoutError is raised when file download does not complete."""
        mock_driver = MagicMock()
        mock_element = MagicMock()
        mock_element.tag_name = 'select'
        mock_option = MagicMock()
        mock_element.find_elements.return_value = [mock_option]
        mock_driver.find_element.return_value = mock_element
        mock_driver.find_elements.return_value = [mock_element]

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_file = os.path.join(tmp_dl_dir, 'out.tsv')
            with self.assertRaises(TimeoutError):
                download.download_natality_dataset(mock_driver,
                                                   geo_level='state',
                                                   download_tmp_dir=tmp_dl_dir,
                                                   dest_path=dest_file,
                                                   timeout=0.1)

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_success(self, _):
        """Verifies successful download copies file to destination path."""
        mock_driver = MagicMock()
        mock_element = MagicMock()
        mock_element.tag_name = 'select'
        mock_option = MagicMock()
        mock_element.find_elements.return_value = [mock_option]
        mock_driver.find_element.return_value = mock_element
        mock_driver.find_elements.return_value = [mock_element]

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_dir = os.path.join(tmp_dl_dir, 'dest')
            dest_file = os.path.join(dest_dir, 'state_raw.tsv')

            # Create mock downloaded file in download directory
            simulated_file = os.path.join(tmp_dl_dir, 'downloaded.tsv')
            with open(simulated_file, 'w', encoding='utf-8') as f:
                f.write(
                    '"Notes"\t"State"\t"Year"\tBirths\n\t"01"\t"2024"\t50000\n')

            # Patch os.remove to prevent removing the simulated downloaded file
            with patch('os.remove', side_effect=lambda p: None):
                download.download_natality_dataset(mock_driver,
                                                   geo_level='state',
                                                   download_tmp_dir=tmp_dl_dir,
                                                   dest_path=dest_file,
                                                   timeout=5)

            self.assertTrue(os.path.exists(dest_file))
            self.assertGreater(os.path.getsize(dest_file), 0)

    @patch.object(download.subprocess, 'run')
    @patch.object(download.shutil, 'which', return_value='/usr/bin/gcloud')
    def test_download_historical_baseline(self, mock_which, mock_run):
        """Verifies download_historical_baseline queries snapshots and calls gcloud cp."""
        mock_res_ls = MagicMock()
        mock_res_ls.stdout = 'gs://unresolved_mcf/cdc/wonder/natality/states/20231215/\n'
        mock_res_cp = MagicMock()
        mock_run.side_effect = [
            mock_res_ls, mock_res_cp, mock_res_ls, mock_res_cp
        ]

        with tempfile.TemporaryDirectory() as tmp_out:
            download.download_historical_baseline(tmp_out)
            self.assertEqual(mock_run.call_count, 4)

    @patch.object(download.shutil, 'which', return_value='/usr/bin/gcloud')
    def test_download_historical_baseline_idempotent_prefix(self, mock_which):
        """Verifies idempotent prefixing in download_historical_baseline."""
        mock_res_ls = MagicMock()
        mock_res_ls.stdout = 'gs://unresolved_mcf/cdc/wonder/natality/states/20231215/\n'

        def fake_run(cmd, **kwargs):
            if 'ls' in cmd:
                return mock_res_ls
            if 'cp' in cmd:
                dest_dir = cmd[-1]
                with open(os.path.join(dest_dir, 'state_baseline.csv'),
                          'w') as f:
                    f.write('Year,Geo,StatVar,Quantity,Unit\n')
                return MagicMock()
            return MagicMock()

        with tempfile.TemporaryDirectory() as tmp_out:
            with patch.object(download.subprocess, 'run', side_effect=fake_run):
                download.download_historical_baseline(tmp_out)
            self.assertTrue(
                os.path.exists(os.path.join(tmp_out, 'state_baseline.csv')))
            self.assertFalse(
                os.path.exists(os.path.join(tmp_out,
                                            'state_state_baseline.csv')))

    @patch.object(download.shutil, 'which', return_value=None)
    @patch.object(download.logging, 'fatal')
    def test_download_historical_baseline_missing_gcloud(
            self, mock_fatal, mock_which):
        """Verifies fatal error when gcloud CLI is missing."""
        with tempfile.TemporaryDirectory() as tmp_out:
            download.download_historical_baseline(tmp_out)
            mock_fatal.assert_called_once()
            self.assertIn('gcloud CLI not found', mock_fatal.call_args[0][0])

    @patch.object(download, 'download_historical_baseline')
    @patch.object(download, 'create_chrome_driver')
    @patch.object(download,
                  'get_available_live_years',
                  return_value=['2023', '2024', '2025'])
    @patch.object(download, 'download_natality_dataset')
    @patch.object(download.logging, 'fatal')
    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_all_retries_and_fatal_failure(self, mock_sleep,
                                                    mock_fatal, mock_download,
                                                    mock_years, mock_driver,
                                                    mock_baseline):
        """Verifies download_all retries up to max_retries without sleeping after final attempt."""
        mock_download.side_effect = RuntimeError('Download connection error')
        with tempfile.TemporaryDirectory() as tmp_out:
            download.download_all(tmp_out, max_retries=3, timeout=1)
            self.assertEqual(mock_download.call_count, 3)
            self.assertEqual(mock_sleep.call_count, 2)
            mock_fatal.assert_called_once()

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_missing_measure_checkbox_raises(self, _):
        """Verifies RuntimeError is raised when an optional measure checkbox is missing."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        mock_option = MagicMock()
        mock_select_el.find_elements.return_value = [mock_option]

        def fake_find_element(by, value):
            if by == download.By.ID and value in download._OPTIONAL_MEASURES:
                raise RuntimeError(f'Element {value} not found')
            return mock_select_el

        mock_driver.find_element.side_effect = fake_find_element
        mock_driver.find_elements.return_value = [mock_select_el]

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_file = os.path.join(tmp_dl_dir, 'out.tsv')
            with self.assertRaises(RuntimeError):
                download.download_natality_dataset(mock_driver,
                                                   geo_level='state',
                                                   download_tmp_dir=tmp_dl_dir,
                                                   dest_path=dest_file,
                                                   timeout=1)

    @patch.object(download, 'download_historical_baseline')
    @patch.object(download, 'create_chrome_driver')
    @patch.object(download,
                  'get_available_live_years',
                  return_value=['2023', '2024', '2025'])
    @patch.object(download, 'download_natality_dataset')
    def test_download_all_queries_all_demographic_slices(
            self, mock_download, mock_years, mock_driver, mock_baseline):
        """Verifies download_all queries state in 5-year chunks and county per-year."""
        with tempfile.TemporaryDirectory() as tmp_out:
            download.download_all(tmp_out, max_retries=1, timeout=1)
            num_demo_slices = len(download._DEMOGRAPHIC_SLICES) - 1
            # State: 1 total + 6 slices * 1 chunk (2023-2025) = 7
            # County: 1 total + 6 slices * 3 per-year chunks = 19
            expected_calls = (1 + num_demo_slices * 1) + (1 +
                                                          num_demo_slices * 3)
            self.assertEqual(mock_download.call_count, expected_calls)

            county_edu_calls = [
                call for call in mock_download.call_args_list
                if call.args[1] == 'county' and
                call.kwargs.get('group_by_3') == 'D149.V5'
            ]
            self.assertEqual([c.kwargs['years'] for c in county_edu_calls],
                             [['2023'], ['2024'], ['2025']])
            self.assertEqual(
                [os.path.basename(c.args[3]) for c in county_edu_calls], [
                    'county_education_2023_raw.tsv',
                    'county_education_2024_raw.tsv',
                    'county_education_2025_raw.tsv',
                ])

            state_edu_calls = [
                call for call in mock_download.call_args_list
                if call.args[1] == 'state' and
                call.kwargs.get('group_by_3') == 'D149.V5'
            ]
            self.assertEqual(len(state_edu_calls), 1)
            self.assertEqual(state_edu_calls[0].kwargs['years'],
                             ['2023', '2024', '2025'])
            self.assertEqual(os.path.basename(state_edu_calls[0].args[3]),
                             'state_education_2023_2025_raw.tsv')

    def test_chunk_years(self):
        """Verifies _chunk_years splits lists into bounded consecutive chunks."""
        self.assertEqual(download._chunk_years(['2023', '2024', '2025'], 1),
                         [['2023'], ['2024'], ['2025']])
        self.assertEqual(
            download._chunk_years(
                ['2023', '2024', '2025', '2026', '2027', '2028'], 5),
            [['2023', '2024', '2025', '2026', '2027'], ['2028']])
        with self.assertRaises(ValueError):
            download._chunk_years(['2023'], 0)

    @patch.object(download.time, 'sleep', return_value=None)
    def test_get_available_live_years(self, _):
        """Verifies get_available_live_years extracts sorted years >= min_year."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        mock_options = []
        for val in ['*All*', '2021', '2022', '2025', '2023', '2024']:
            opt = MagicMock()
            opt.get_attribute.return_value = val
            mock_options.append(opt)
        mock_select_el.find_elements.return_value = mock_options
        mock_driver.find_elements.side_effect = [
            [],  # action-I Agree
            [mock_select_el],  # V_D149.V20
        ]

        years = download.get_available_live_years(mock_driver, min_year=2023)
        self.assertEqual(years, ['2023', '2024', '2025'])

    @patch.object(download.time, 'sleep', return_value=None)
    def test_get_available_live_years_empty_raises(self, _):
        """Verifies RuntimeError when no years >= min_year are available."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        opt = MagicMock()
        opt.get_attribute.return_value = '2022'
        mock_select_el.find_elements.return_value = [opt]
        mock_driver.find_elements.side_effect = [[], [mock_select_el]]

        with self.assertRaises(RuntimeError):
            download.get_available_live_years(mock_driver, min_year=2023)

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_sorts_fallback_years(self, _):
        """Verifies years=None fallback sorts DOM options numerically before slicing."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        mock_option = MagicMock()
        mock_select_el.find_elements.return_value = [mock_option]

        mock_year_select_el = MagicMock()
        mock_year_select_el.tag_name = 'select'
        mock_year_select_el.get_attribute.return_value = 'true'
        year_options = []
        for val in ['*All*', '2025', '2023', '2024']:
            opt = MagicMock()
            opt.get_attribute.return_value = val
            year_options.append(opt)

        mock_year_select = MagicMock()
        mock_year_select.options = year_options
        real_select = download.Select

        def fake_select(el):
            if el is mock_year_select_el:
                return mock_year_select
            return real_select(el)

        def fake_find_elements(by, value):
            if value == 'action-I Agree':
                return []
            if value == 'V_D149.V20':
                return [mock_year_select_el]
            return [mock_select_el]

        mock_driver.find_element.return_value = mock_select_el
        mock_driver.find_elements.side_effect = fake_find_elements

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_file = os.path.join(tmp_dl_dir, 'county_edu.tsv')
            simulated_file = os.path.join(tmp_dl_dir, 'downloaded.tsv')
            with open(simulated_file, 'w', encoding='utf-8') as f:
                f.write('"Notes"\t"County"\t"Year"\tBirths\n')
            with patch.object(download, 'Select', side_effect=fake_select), \
                    patch('os.remove', side_effect=lambda p: None):
                download.download_natality_dataset(mock_driver,
                                                   geo_level='county',
                                                   download_tmp_dir=tmp_dl_dir,
                                                   dest_path=dest_file,
                                                   timeout=5,
                                                   group_by_3='D149.V5',
                                                   years=None)
            mock_year_select.select_by_value.assert_called_once_with('2025')

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_fails_fast_on_wonder_error(self, _):
        """Verifies RuntimeError is raised immediately on CDC WONDER ERR_INVALID_RESPONSE."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        mock_option = MagicMock()
        mock_select_el.find_elements.return_value = [mock_option]
        mock_body = MagicMock()
        mock_body.text = 'This site can’t be reached\nERR_INVALID_RESPONSE'

        def fake_find_element(by, value):
            if by == download.By.TAG_NAME and value == 'body':
                return mock_body
            return mock_select_el

        mock_driver.find_element.side_effect = fake_find_element
        mock_driver.find_elements.return_value = [mock_select_el]
        mock_driver.execute_script.side_effect = (
            lambda script, *args: 'complete'
            if 'document.readyState' in script else None)
        mock_driver.current_url = 'https://wonder.cdc.gov/controller/datarequest/D149'
        mock_driver.title = 'wonder.cdc.gov'

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_file = os.path.join(tmp_dl_dir, 'out.tsv')
            with patch.object(download.time,
                              'time',
                              side_effect=itertools.count(start=0.0, step=6.0)):
                with self.assertRaisesRegex(RuntimeError,
                                            'ERR_INVALID_RESPONSE'):
                    download.download_natality_dataset(
                        mock_driver,
                        geo_level='county',
                        download_tmp_dir=tmp_dl_dir,
                        dest_path=dest_file,
                        timeout=180,
                        group_by_3='D149.V5',
                        years=['2023', '2024', '2025'])

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_fails_fast_on_wonder_message_too_much_data(
            self, _):
        """Verifies WONDER Message HTML page with 'too much data' raises RuntimeError immediately."""
        mock_driver = MagicMock()
        mock_select_el = MagicMock()
        mock_select_el.tag_name = 'select'
        mock_option = MagicMock()
        mock_select_el.find_elements.return_value = [mock_option]
        mock_body = MagicMock()
        mock_body.text = (
            'WONDER Message\n'
            'Your request returned too much data. Please simplify your filters and try again.\n'
            'Some problems are intermittent, please try your request again later.'
        )

        def fake_find_element(by, value):
            if by == download.By.TAG_NAME and value == 'body':
                return mock_body
            return mock_select_el

        mock_driver.find_element.side_effect = fake_find_element
        mock_driver.find_elements.return_value = [mock_select_el]
        mock_driver.execute_script.side_effect = (
            lambda script, *args: 'complete'
            if 'document.readyState' in script else None)
        mock_driver.current_url = 'https://wonder.cdc.gov/controller/datarequest/D149'
        mock_driver.title = 'WONDER Message'

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            dest_file = os.path.join(tmp_dl_dir, 'out.tsv')
            with patch.object(download.time,
                              'time',
                              side_effect=itertools.count(start=0.0, step=6.0)):
                with self.assertRaisesRegex(
                        RuntimeError,
                        'CDC WONDER error: Your request returned too much data'
                ):
                    download.download_natality_dataset(
                        mock_driver,
                        geo_level='county',
                        download_tmp_dir=tmp_dl_dir,
                        dest_path=dest_file,
                        timeout=180,
                        group_by_3='D149.V5',
                        years=['2023', '2024', '2025'])

    def test_check_for_wonder_error_generic_wonder_message(self):
        """Verifies generic WONDER Message HTML page without 'too much data' still fails fast."""
        mock_driver = MagicMock()
        mock_body = MagicMock()
        mock_body.text = 'WONDER Message\nTemporary server error.'
        mock_driver.find_element.return_value = mock_body
        mock_driver.execute_script.return_value = 'complete'
        mock_driver.current_url = 'https://wonder.cdc.gov/controller/datarequest/D149'
        mock_driver.title = 'WONDER Message'

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            err = download._check_for_wonder_error(mock_driver, tmp_dl_dir)
            self.assertEqual(
                err,
                'CDC WONDER returned a WONDER Message error page instead of an export.'
            )


if __name__ == '__main__':
    unittest.main()
