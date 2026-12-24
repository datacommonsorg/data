# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#          https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Tests for download_gdp.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import download_gdp  # pylint: disable=wrong-import-position
import download_util  # pylint: disable=wrong-import-position

_TEST_DATA_DIR = os.path.join(_SCRIPT_DIR, 'test_data')
_HEADLINE, _QUARTERLY = download_gdp.DATASETS
_GDP_CURRENT = '當期價格(新臺幣百萬元)、8.GDP'


def _xml(*observations) -> str:
    """Returns a DGBAS XML document with the given (item, period, freq, type,
    value) observations."""
    obs = ''.join(f'<Obs><Item>{item}</Item><TIME_PERIOD>{period}</TIME_PERIOD>'
                  f'<FREQ>{freq}</FREQ><TYPE>{type_}</TYPE>\n'
                  f'<Item_VALUE>{value}</Item_VALUE></Obs>\n'
                  for item, period, freq, type_, value in observations)
    return ('<?xml version="1.0" encoding="utf-8" ?>\n'
            '<DataSet Sender_NAME="test">\n' + obs + '</DataSet>\n')


class ProcessTest(unittest.TestCase):

    def test_process_matches_expected_files(self):
        # The fixtures also contain chained-volume, GNI, deflator and growth rate
        # items, which must be dropped.
        with tempfile.TemporaryDirectory() as tmp_dir:
            input_csv = os.path.join(tmp_dir, 'input.csv')
            download_gdp.process(_TEST_DATA_DIR, input_csv, download=False)
            with open(input_csv, encoding='utf-8') as f:
                actual_content = f.read()
            with open(os.path.join(_TEST_DATA_DIR, 'dgbas_gdp_input.csv'),
                      encoding='utf-8') as f:
                self.assertEqual(actual_content, f.read())

    def test_missing_source_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                download_gdp.process(tmp_dir,
                                     os.path.join(tmp_dir, 'input.csv'),
                                     download=False)


class ParseDatasetTest(unittest.TestCase):

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)

    def _parse(self, obs, dataset=_QUARTERLY):
        path = os.path.join(self._tmp_dir.name, 'test.xml')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(_xml(*obs))
        return download_gdp.parse_dataset(path, dataset)

    def _valid_obs(self):
        return [(_GDP_CURRENT, '2024Q1', 'Q', '原始值', '100')]

    def test_missing_values_are_skipped(self):
        obs = self._valid_obs() + [(_GDP_CURRENT, '2025Q1', 'Q', '原始值', '')]
        self.assertEqual({r.date for r in self._parse(obs)}, {'2024-03'})

    def test_label_punctuation_is_normalized(self):
        obs = [('當期價格（新臺幣百萬元）、8. GDP', '2024Q1', 'Q', '原始值', '100')]
        self.assertEqual(self._parse(obs), self._parse(self._valid_obs()))

    def test_unexpected_input_raises(self):
        cases = {
            'not a number': (_GDP_CURRENT, '2025Q1', 'Q', '原始值', 'x12'),
            'Conflicting values': (_GDP_CURRENT, '2024Q1', 'Q', '原始值', '101'),
            'Unexpected FREQ': (_GDP_CURRENT, '2025', 'Y', '原始值', '1'),
            'Unexpected quarterly TIME_PERIOD':
                (_GDP_CURRENT, '2025Q5', 'Q', '原始值', '1'),
        }
        for error, extra in cases.items():
            with self.subTest(error=error):
                with self.assertRaisesRegex(ValueError, error):
                    self._parse(self._valid_obs() + [extra])

    def test_missing_series_raises(self):
        for obs, dataset in [
            ([('連鎖實質值(2021為參考年_新臺幣百萬元)、8.GDP', '2024Q1', 'Q', '原始值', '1')],
             _QUARTERLY),
                # Same series in another unit (NT$ 100 millions).
            ([('當期價格(新臺幣億元)、8.GDP', '2024Q1', 'Q', '原始值', '1')], _QUARTERLY),
            ([('國內生產毛額GDP(名目值，百萬美元)', '2024', 'Y', '原始值', '1')], _HEADLINE),
        ]:
            with self.subTest(item=obs[0][0]):
                with self.assertRaisesRegex(ValueError,
                                            'labels may have changed'):
                    self._parse(obs, dataset)

    def test_wrong_root_raises(self):
        path = os.path.join(self._tmp_dir.name, 'test.xml')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('<html></html>')
        with self.assertRaisesRegex(ValueError, 'no <DataSet>'):
            download_gdp.parse_dataset(path, _QUARTERLY)


class DownloadTest(unittest.TestCase):

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_dir.cleanup)
        self._api_url = download_gdp._DATASET_API.format(nid=_QUARTERLY.nid)
        self.addCleanup(download_util._PREFILLED_RESPONSE.clear)

    def test_resolve_url_from_metadata(self):
        new_url = 'https://ws.dgbas.gov.tw/001/Upload/new/na8102a6q.xml'
        download_util.set_test_url_download_response(self._api_url, {}, {
            'result': {
                'distribution': [{
                    'resourceFormat': 'CSV',
                    'resourceDownloadUrl': 'https://example.com/a.csv'
                }, {
                    'resourceFormat': 'XML',
                    'resourceDownloadUrl': new_url
                }]
            }
        })
        self.assertEqual(download_gdp.resolve_download_url(_QUARTERLY), new_url)

    def test_resolve_url_falls_back(self):
        for response in [None, {}, {'result': {'distribution': []}}]:
            with self.subTest(response=response):
                download_util.set_test_url_download_response(
                    self._api_url, {}, response)
                self.assertEqual(download_gdp.resolve_download_url(_QUARTERLY),
                                 _QUARTERLY.fallback_url)
        with mock.patch.object(download_util,
                               'request_url',
                               side_effect=ConnectionError('down')):
            self.assertEqual(download_gdp.resolve_download_url(_QUARTERLY),
                             _QUARTERLY.fallback_url)

    def _download(self, content):

        def fake_download(url, output_file, **kwargs):
            del url, kwargs
            if content is None:
                return None
            with open(output_file, 'w', encoding='utf-8') as f:
                f.write(content)
            return output_file

        with mock.patch.object(download_gdp,
                               'resolve_download_url',
                               return_value=_QUARTERLY.fallback_url):
            with mock.patch.object(download_util,
                                   'download_file_from_url',
                                   side_effect=fake_download):
                return download_gdp.download_dataset(_QUARTERLY,
                                                     self._tmp_dir.name)

    def test_download_saves_source_unchanged(self):
        content = _xml((_GDP_CURRENT, '2024Q1', 'Q', '原始值', '1'))
        path = self._download(content)
        self.assertEqual(os.path.basename(path), 'dgbas_nid6801.xml')
        with open(path, encoding='utf-8') as f:
            self.assertEqual(f.read(), content)

    def test_failed_download_keeps_old_file(self):
        old = os.path.join(self._tmp_dir.name, 'dgbas_nid6801.xml')
        with open(old, 'w', encoding='utf-8') as f:
            f.write('old')
        for content, error in [(None, RuntimeError),
                               ('<html>error</html>', ValueError),
                               ('not xml', ValueError),
                               (_xml(('renamed', '2024Q1', 'Q', '原始值', '1')),
                                ValueError)]:
            with self.subTest(content=content):
                with self.assertRaises(error):
                    self._download(content)
                self.assertEqual(os.listdir(self._tmp_dir.name),
                                 ['dgbas_nid6801.xml'])
                with open(old, encoding='utf-8') as f:
                    self.assertEqual(f.read(), 'old')

    def test_download_retries_request_errors(self):
        timeout = requests.exceptions.ReadTimeout('slow')
        for responses, succeeds in [([timeout, 'file'], True),
                                    ([timeout] * 3, False), ([None], False)]:
            with self.subTest(responses=responses):
                with mock.patch.object(
                        download_util,
                        'download_file_from_url',
                        side_effect=responses) as download, mock.patch.object(
                            download_gdp.time, 'sleep'):
                    if succeeds:
                        download_gdp._download_file('https://url', 'file')
                    else:
                        with self.assertRaises(RuntimeError):
                            download_gdp._download_file('https://url', 'file')
                    self.assertEqual(download.call_count, len(responses))


if __name__ == '__main__':
    unittest.main()
