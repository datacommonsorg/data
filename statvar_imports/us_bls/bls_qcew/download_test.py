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
"""Unit tests for BLS QCEW download.py."""

import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

from statvar_imports.us_bls.bls_qcew import download


def _make_response(status_code: int,
                   url: str = '',
                   content: bytes = b'',
                   headers: dict[str, str] | None = None) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    resp.url = url
    resp.raw = io.BytesIO(content)
    if headers:
        resp.headers.update(headers)
    return resp


def _write_zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, 'w') as zf:
        for name, data in members.items():
            zf.writestr(name, data)


def _fake_download_factory(payloads: dict[str, dict[str, bytes] | bytes]):
    """Returns a fake download_util_script.download_file writing ZIP/raw bytes."""

    def _fake_download(url, output_folder, unzip, headers=None, **kwargs):
        del unzip, headers, kwargs
        filename = url.rsplit('/', 1)[-1]
        if filename not in payloads:
            return False
        dest = Path(output_folder) / filename
        payload = payloads[filename]
        if isinstance(payload, bytes):
            dest.write_bytes(payload)
        else:
            _write_zip(dest, payload)
        return True

    return _fake_download


class DownloadQcewTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.raw_dir = root / 'raw_files'
        self.extract_dir = root / 'input_files' / 'extracted'

    def _run_with_statuses(self,
                           statuses,
                           payloads,
                           get_responses=None,
                           **kwargs):
        """Runs download_qcew_files with mocked HEAD statuses and downloads."""

        def _fake_head(url, **head_kwargs):
            del head_kwargs
            filename = url.rsplit('/', 1)[-1]
            entry = statuses[filename]
            if isinstance(entry, list):
                entry = entry.pop(0)
            if isinstance(entry, Exception):
                raise entry
            if isinstance(entry, requests.Response):
                return entry
            return _make_response(entry, url)

        def _fake_get(url, **get_kwargs):
            del get_kwargs
            filename = url.rsplit('/', 1)[-1]
            if get_responses and filename in get_responses:
                entry = get_responses[filename]
                if isinstance(entry, Exception):
                    raise entry
                return entry
            return _make_response(500, url, b'error')

        fake_session = mock.MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.head.side_effect = _fake_head
        fake_session.get.side_effect = _fake_get

        with (
                mock.patch.object(download.requests,
                                  'Session',
                                  return_value=fake_session),
                mock.patch.object(
                    download.download_util_script,
                    'download_file',
                    side_effect=_fake_download_factory(payloads),
                ) as mock_dl,
                mock.patch.object(download.time, 'sleep'),
        ):
            result = download.download_qcew_files(
                raw_dir=self.raw_dir,
                extract_dir=self.extract_dir,
                retry_secs=0,
                **kwargs,
            )
            return result, fake_session, mock_dl

    def test_downloads_available_and_skips_optional_404(self):
        statuses = {
            '2026_qtrly_singlefile.zip': 200,
            '2026_annual_singlefile.zip': 404,
            '2027_qtrly_singlefile.zip': 404,
            '2027_annual_singlefile.zip': 404,
        }
        payloads = {
            '2026_qtrly_singlefile.zip': {
                '2026.q1-q4.singlefile.csv': b'area_fips,year\nUS000,2026\n',
            },
        }
        extracted, _, mock_dl = self._run_with_statuses(statuses,
                                                        payloads,
                                                        start_year=2026,
                                                        current_year=2027)

        expected_csv = (self.extract_dir / 'quarter' / '2026' /
                        '2026.q1-q4.singlefile.csv')
        self.assertEqual(extracted, [expected_csv])
        self.assertTrue(expected_csv.is_file())
        self.assertTrue((self.raw_dir / '2026_qtrly_singlefile.zip').is_file())
        self.assertFalse((self.extract_dir / 'annual').exists())
        mock_dl.assert_called_once()
        self.assertEqual(mock_dl.call_args.kwargs['headers'],
                         {'User-Agent': 'support@datacommons.org'})
        self.assertFalse(mock_dl.call_args.kwargs['unzip'])

    def test_downloads_both_quarterly_and_annual(self):
        statuses = {
            '2026_qtrly_singlefile.zip': 200,
            '2026_annual_singlefile.zip': 200,
        }
        payloads = {
            '2026_qtrly_singlefile.zip': {
                '2026.q1-q4.singlefile.csv': b'area_fips\nUS000\n',
            },
            '2026_annual_singlefile.zip': {
                '2026.annual.singlefile.csv': b'area_fips\nUS000\n',
            },
        }
        extracted, _, _ = self._run_with_statuses(statuses,
                                                  payloads,
                                                  start_year=2026,
                                                  end_year=2026,
                                                  current_year=2027)
        self.assertEqual(len(extracted), 2)
        self.assertTrue((self.extract_dir / 'annual' / '2026' /
                         '2026.annual.singlefile.csv').is_file())

    def test_required_quarterly_404_fails(self):
        statuses = {'2026_qtrly_singlefile.zip': 404}
        with self.assertRaisesRegex(RuntimeError, 'Required quarter 2026'):
            self._run_with_statuses(statuses, {},
                                    start_year=2026,
                                    end_year=2026,
                                    current_year=2027)

    def test_required_annual_404_fails(self):
        statuses = {
            '2026_qtrly_singlefile.zip': 200,
            '2026_annual_singlefile.zip': 404,
        }
        payloads = {
            '2026_qtrly_singlefile.zip': {
                '2026.q1-q4.singlefile.csv': b'area_fips\nUS000\n',
            },
        }
        with self.assertRaisesRegex(RuntimeError, 'Required annual 2026'):
            self._run_with_statuses(statuses,
                                    payloads,
                                    start_year=2026,
                                    end_year=2026,
                                    current_year=2028)
        # Earlier downloaded ZIP and the required-404 error artifact remain in
        # raw_dir for debugging, while extract_dir is never partially written.
        self.assertTrue((self.raw_dir / '2026_qtrly_singlefile.zip').is_file())
        err_file = self.raw_dir / '2026_annual_singlefile.zip.error.txt'
        self.assertTrue(err_file.is_file())
        self.assertIn('HTTP 404', err_file.read_text(encoding='utf-8'))
        self.assertFalse(self.extract_dir.exists())

    def test_head_403_fails_without_retry(self):
        statuses = {
            '2026_qtrly_singlefile.zip': [
                _make_response(403,
                               'https://data.bls.gov/2026_qtrly_singlefile.zip',
                               b'Access Denied',
                               headers={'Content-Type': 'text/html'}),
                200,
            ]
        }
        with self.assertRaises(requests.exceptions.HTTPError):
            self._run_with_statuses(statuses, {},
                                    start_year=2026,
                                    current_year=2026,
                                    retries=3)
        err_file = self.raw_dir / '2026_qtrly_singlefile.zip.error.txt'
        self.assertTrue(err_file.is_file())
        err_text = err_file.read_text(encoding='utf-8')
        self.assertIn('HTTP 403', err_text)
        self.assertIn('Access Denied', err_text)
        self.assertFalse(self.extract_dir.exists())

    def test_head_retries_transient_503_and_timeout(self):
        statuses = {
            '2026_qtrly_singlefile.zip': [
                requests.exceptions.Timeout('timed out'), 503, 200
            ],
            '2026_annual_singlefile.zip': 404,
        }
        payloads = {
            '2026_qtrly_singlefile.zip': {
                '2026.q1-q2.singlefile.csv': b'area_fips\nUS000\n',
            },
        }
        extracted, _, _ = self._run_with_statuses(statuses,
                                                  payloads,
                                                  start_year=2026,
                                                  current_year=2026,
                                                  retries=3)
        self.assertEqual(len(extracted), 1)

    def test_soft_404_html_rejected_and_existing_output_preserved(self):
        self.extract_dir.mkdir(parents=True)
        sentinel = self.extract_dir / 'keep.csv'
        sentinel.write_text('previous', encoding='utf-8')

        statuses = {'2026_qtrly_singlefile.zip': 200}
        payloads = {'2026_qtrly_singlefile.zip': b'<html>Not Found</html>'}
        with self.assertRaisesRegex(ValueError, 'Invalid Zip File'):
            self._run_with_statuses(statuses,
                                    payloads,
                                    start_year=2026,
                                    current_year=2026)
        # extract_dir stays atomic (previous extract preserved), while raw_dir
        # retains the corrupt HTML payload for failure diagnostics.
        self.assertEqual(sentinel.read_text(encoding='utf-8'), 'previous')
        corrupt_raw = self.raw_dir / '2026_qtrly_singlefile.zip'
        self.assertTrue(corrupt_raw.is_file())
        self.assertEqual(corrupt_raw.read_bytes(), b'<html>Not Found</html>')

    def test_download_file_failure_raises(self):
        statuses = {'2026_qtrly_singlefile.zip': 200}
        get_responses = {
            '2026_qtrly_singlefile.zip':
                _make_response(
                    403,
                    'https://data.bls.gov/cew/data/files/2026/csv/2026_qtrly_singlefile.zip',
                    b'<html>WAF blocked</html>',
                    headers={'Content-Type': 'text/html'},
                )
        }
        with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
            self._run_with_statuses(statuses, {},
                                    get_responses=get_responses,
                                    start_year=2026,
                                    current_year=2026)
        err_file = self.raw_dir / '2026_qtrly_singlefile.zip.error.txt'
        self.assertTrue(err_file.is_file())
        err_text = err_file.read_text(encoding='utf-8')
        self.assertIn('HTTP 403', err_text)
        self.assertIn('<html>WAF blocked</html>', err_text)
        self.assertFalse(self.extract_dir.exists())

    def test_zip_without_single_nonempty_csv_fails(self):
        statuses = {'2026_qtrly_singlefile.zip': 200}
        bad_archives = (
            {
                'readme.txt': b'hi'
            },
            {
                'empty.csv': b''
            },
            {
                'a.csv': b'1',
                'b.csv': b'2'
            },
        )
        for members in bad_archives:
            with self.subTest(members=list(members)):
                with self.assertRaisesRegex(ValueError,
                                            'Expected 1 non-empty CSV'):
                    self._run_with_statuses(
                        statuses,
                        {'2026_qtrly_singlefile.zip': members},
                        start_year=2026,
                        current_year=2026,
                    )
                self.assertTrue(
                    (self.raw_dir / '2026_qtrly_singlefile.zip').is_file())
                self.assertFalse(self.extract_dir.exists())

    def test_zero_archives_and_invalid_args_fail(self):
        statuses = {
            '2026_qtrly_singlefile.zip': 404,
            '2026_annual_singlefile.zip': 404,
        }
        with self.assertRaisesRegex(RuntimeError, 'No QCEW singlefile'):
            self._run_with_statuses(statuses, {},
                                    start_year=2026,
                                    current_year=2026)
        with self.assertRaisesRegex(ValueError, 'end_year'):
            download.download_qcew_files(start_year=2027,
                                         end_year=2026,
                                         raw_dir=self.raw_dir,
                                         extract_dir=self.extract_dir)
        with self.assertRaisesRegex(ValueError, 'retries'):
            download.download_qcew_files(start_year=2026,
                                         end_year=2026,
                                         retries=0,
                                         raw_dir=self.raw_dir,
                                         extract_dir=self.extract_dir)

    def test_replace_dir_restores_existing_on_failure(self):
        self.raw_dir.mkdir(parents=True)
        sentinel = self.raw_dir / 'keep.txt'
        sentinel.write_text('previous', encoding='utf-8')
        staged = self.raw_dir.parent / 'staged_new'
        staged.mkdir()
        (staged / 'new.txt').write_text('new', encoding='utf-8')

        real_replace = download.os.replace
        calls = {'count': 0}

        def flaky_replace(src, dst):
            calls['count'] += 1
            if calls['count'] == 2:
                raise OSError('simulated swap failure')
            return real_replace(src, dst)

        with mock.patch.object(download.os,
                               'replace',
                               side_effect=flaky_replace):
            with self.assertRaisesRegex(OSError, 'simulated swap failure'):
                download._replace_dir(staged, self.raw_dir)

        self.assertTrue(sentinel.exists())
        self.assertEqual(sentinel.read_text(encoding='utf-8'), 'previous')
        self.assertFalse(list(self.raw_dir.parent.glob('.raw_files_bak_*')))


if __name__ == '__main__':
    unittest.main()
