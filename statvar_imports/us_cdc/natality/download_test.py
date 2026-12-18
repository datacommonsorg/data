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
"""Hermetic unit tests for download.py of the CDC Wonder Natality import."""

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
                        'downloadPath': tmp_dir,
                    })

    def test_chrome_driver_quits_on_cdp_failure(self):
        """Verifies create_chrome_driver calls driver.quit() if CDP setup fails."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.object(download.webdriver, 'Chrome') as mock_chrome:
                mock_driver = MagicMock()
                mock_driver.execute_cdp_cmd.side_effect = RuntimeError(
                    'CDP error')
                mock_chrome.return_value = mock_driver

                with self.assertRaisesRegex(RuntimeError, 'CDP error'):
                    download.create_chrome_driver(tmp_dir, headless=True)
                mock_driver.quit.assert_called_once()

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
                download.download_natality_dataset(
                    mock_driver,
                    geo_level='state',
                    download_tmp_dir=tmp_dl_dir,
                    dest_path=dest_file,
                    timeout=0.1,
                )

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_success(self, _):
        """Verifies successful download atomically copies file to destination."""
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

            simulated_file = os.path.join(tmp_dl_dir, 'downloaded.tsv')
            with open(simulated_file, 'w', encoding='utf-8') as f:
                f.write(
                    '"Notes"\t"State"\t"Year"\tBirths\n\t"01"\t"2024"\t50000\n')

            with patch('os.remove', side_effect=lambda p: None):
                byte_size = download.download_natality_dataset(
                    mock_driver,
                    geo_level='state',
                    download_tmp_dir=tmp_dl_dir,
                    dest_path=dest_file,
                    timeout=5,
                )

            self.assertTrue(os.path.exists(dest_file))
            self.assertGreater(byte_size, 0)
            self.assertFalse(os.path.exists(f'{dest_file}.tmp'))

    def test_download_historical_baseline_picks_latest_snapshot(self):
        """Verifies download_historical_baseline selects latest dated snapshot."""
        state_uris = [
            'gs://unresolved_mcf/cdc/wonder/natality/states/20220101/cleaned_95-02.csv',
            'gs://unresolved_mcf/cdc/wonder/natality/states/20231215/cleaned_95-02.csv',
            'gs://unresolved_mcf/cdc/wonder/natality/states/20231215/cleaned_16-22.csv',
        ]
        county_uris = [
            'gs://unresolved_mcf/cdc/wonder/natality/county/20231215/cleaned_95-02.csv',
        ]

        def fake_get_matching(pattern):
            if '/states/' in pattern:
                return state_uris
            if '/county/' in pattern:
                return county_uris
            return []

        def fake_copy(src, dst):
            with open(dst, 'w', encoding='utf-8') as fout:
                fout.write('Year,Geo,StatVar,Quantity,Unit\n')
            return dst

        with tempfile.TemporaryDirectory() as tmp_hist:
            with patch.object(download.file_util,
                              'file_get_matching',
                              side_effect=fake_get_matching), \
                    patch.object(download.file_util,
                                 'file_copy',
                                 side_effect=fake_copy) as mock_copy:
                count = download.download_historical_baseline(tmp_hist)

            self.assertEqual(count, 3)
            self.assertEqual(mock_copy.call_count, 3)
            self.assertTrue(
                os.path.exists(
                    os.path.join(tmp_hist, 'states', 'cleaned_95-02.csv')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(tmp_hist, 'states', 'cleaned_16-22.csv')))
            self.assertTrue(
                os.path.exists(
                    os.path.join(tmp_hist, 'county', 'cleaned_95-02.csv')))

    def test_download_historical_baseline_raises_when_missing(self):
        """Verifies RuntimeError is raised when no GCS snapshot is found."""
        with tempfile.TemporaryDirectory() as tmp_hist:
            with patch.object(download.file_util,
                              'file_get_matching',
                              return_value=[]):
                with self.assertRaisesRegex(RuntimeError,
                                            'No dated historical baseline'):
                    download.download_historical_baseline(tmp_hist)

    @patch.object(download, 'download_historical_baseline', return_value=8)
    @patch.object(download, 'create_chrome_driver')
    @patch.object(download,
                  'get_available_live_years',
                  return_value=['2023', '2024', '2025'])
    @patch.object(download, 'download_natality_dataset')
    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_all_retries_and_raises_on_exhaustion(
            self, mock_sleep, mock_download, mock_years, mock_driver,
            mock_baseline):
        """Verifies download_all retries with backoff and raises RuntimeError."""
        mock_download.side_effect = RuntimeError('Download connection error')
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            hist_dir = os.path.join(tmp_dir, 'historical')
            with self.assertRaisesRegex(RuntimeError,
                                        'Could not download state'):
                download.download_all(raw_dir,
                                      hist_dir,
                                      max_retries=3,
                                      timeout=1)
            self.assertEqual(mock_download.call_count, 3)
            self.assertEqual(mock_sleep.call_count, 2)

    @patch.object(download, 'download_historical_baseline', return_value=8)
    @patch.object(download, 'create_chrome_driver')
    @patch.object(download,
                  'get_available_live_years',
                  return_value=['2023', '2024', '2025'])
    @patch.object(download, 'download_natality_dataset')
    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_all_does_not_retry_permanent_error(
            self, mock_sleep, mock_download, mock_years, mock_driver,
            mock_baseline):
        """Verifies PermanentDownloadError propagates immediately without retries."""
        mock_download.side_effect = download.PermanentDownloadError(
            'CDC WONDER error: Your request returned too much data.')
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            hist_dir = os.path.join(tmp_dir, 'historical')
            with self.assertRaisesRegex(download.PermanentDownloadError,
                                        'too much data'):
                download.download_all(raw_dir,
                                      hist_dir,
                                      max_retries=3,
                                      timeout=1)
            self.assertEqual(mock_download.call_count, 1)
            self.assertEqual(mock_sleep.call_count, 0)

    @patch.object(download, 'download_historical_baseline', return_value=8)
    @patch.object(download, 'create_chrome_driver')
    @patch.object(download,
                  'get_available_live_years',
                  return_value=['2023', '2024', '2025'])
    @patch.object(download, 'download_natality_dataset')
    def test_download_all_clears_stale_raw_tsvs_and_queries_all_slices(
            self, mock_download, mock_years, mock_driver, mock_baseline):
        """Verifies stale raw TSVs are cleared and state/county chunks are queried."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            hist_dir = os.path.join(tmp_dir, 'historical')
            os.makedirs(raw_dir, exist_ok=True)
            stale_file = os.path.join(raw_dir, 'state_raw.tsv')
            with open(stale_file, 'w', encoding='utf-8') as f:
                f.write('stale data\n')

            download.download_all(raw_dir, hist_dir, max_retries=1, timeout=1)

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

    @patch.object(download.time, 'sleep', return_value=None)
    def test_download_natality_dataset_missing_measure_checkbox_raises(self, _):
        """Verifies RuntimeError when an optional measure checkbox is missing."""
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
                download.download_natality_dataset(
                    mock_driver,
                    geo_level='state',
                    download_tmp_dir=tmp_dl_dir,
                    dest_path=dest_file,
                    timeout=1,
                )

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
        for val in ['*All*', '2021', '2022', '2027', '2023', '2024']:
            opt = MagicMock()
            opt.get_attribute.return_value = val
            mock_options.append(opt)
        mock_select_el.find_elements.return_value = mock_options
        mock_driver.find_elements.side_effect = [
            [],  # action-I Agree
            [mock_select_el],  # V_D149.V20
        ]

        years = download.get_available_live_years(mock_driver, min_year=2023)
        self.assertEqual(years, ['2023', '2024', '2027'])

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
    def test_download_natality_dataset_fails_fast_on_wonder_error(self, _):
        """Verifies RuntimeError is raised immediately on ERR_INVALID_RESPONSE."""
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
        mock_driver.current_url = (
            'https://wonder.cdc.gov/controller/datarequest/D149')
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
                        years=['2023', '2024', '2025'],
                    )

    def test_check_for_wonder_error_too_much_data(self):
        """Verifies WONDER Message HTML page with 'too much data' fails fast."""
        mock_driver = MagicMock()
        mock_body = MagicMock()
        mock_body.text = (
            'WONDER Message\n'
            'Your request returned too much data. Please simplify your filters.\n'
        )
        mock_driver.find_element.return_value = mock_body
        mock_driver.execute_script.return_value = 'complete'
        mock_driver.current_url = (
            'https://wonder.cdc.gov/controller/datarequest/D149')
        mock_driver.title = 'WONDER Message'

        with tempfile.TemporaryDirectory() as tmp_dl_dir:
            err = download._check_for_wonder_error(mock_driver, tmp_dl_dir)
            self.assertIn('too much data', err)


if __name__ == '__main__':
    unittest.main()
