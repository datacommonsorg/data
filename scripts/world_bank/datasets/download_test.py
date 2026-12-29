import io
import json
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import requests

from scripts.world_bank.datasets import download


def _make_zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _make_response(
    status_code: int = 200,
    content: bytes = b'',
    url:
    str = 'https://api.worldbank.org/v2/en/indicator/TEST?downloadformat=csv'
) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status_code
    resp._content = content
    resp.url = url
    return resp


class DownloadTest(unittest.TestCase):

    def test_create_config_for_series(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            statvars = os.path.join(tmpdir, 'statvars.csv')
            config = os.path.join(tmpdir, 'config.json')
            with open(statvars, 'w', encoding='utf-8') as f:
                f.write('seriescode,unit,StatVar\n')
                f.write('NY.GDP.MKTP.CD,,worldBank/NY_GDP_MKTP_CD\n')
                f.write('SP.POP.TOTL,,worldBank/SP_POP_TOTL\n')

            result = download.create_config_for_series(statvars, config)
            self.assertEqual(len(result), 2)
            self.assertEqual(
                result[0], {
                    'URL':
                    'https://api.worldbank.org/v2/en/indicator/NY.GDP.MKTP.CD?downloadformat=csv',
                    'is_downloaded': False,
                })
            with open(config, 'r', encoding='utf-8') as f:
                saved = json.load(f)
            self.assertEqual(saved, result)

    def test_process_config_downloads_valid_zip_and_preserves_url_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            url = 'https://api.worldbank.org/v2/en/indicator/NY.GDP.MKTP.CD?downloadformat=csv'
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump([{'URL': url, 'is_downloaded': False}], f)

            zip_bytes = _make_zip_bytes({
                'Metadata_Indicator_API_NY.GDP.MKTP.CD_DS2_en_csv_v2_1.csv':
                b'meta',
                'API_NY.GDP.MKTP.CD_DS2_en_csv_v2_1.csv':
                b'Country Code,Indicator Code,2024\nUSA,NY.GDP.MKTP.CD,100\n',
            })
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(200, zip_bytes, url)

            updated = download.process_config(config_path,
                                              output_dir=output_dir,
                                              session=session)
            self.assertEqual(updated, [{
                'URL': url,
                'is_downloaded': True,
                'status': 'downloaded',
            }])
            extracted = os.path.join(output_dir,
                                     'API_NY.GDP.MKTP.CD_DS2_en_csv_v2_1.csv')
            self.assertTrue(os.path.exists(extracted))
            self.assertFalse(os.path.exists(f'{extracted}.tmp'))
            session.get.assert_called_once_with(
                url, timeout=download._REQUEST_TIMEOUT)

    def test_process_config_handles_metadata_only_zip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            url = 'https://api.worldbank.org/v2/en/indicator/SH.DTH.OCVD.ZS?downloadformat=csv'
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump([{'URL': url, 'is_downloaded': False}], f)

            zip_bytes = _make_zip_bytes({
                'Metadata_Indicator_API_SH.DTH.OCVD.ZS_DS2_en_csv_v2_1.csv':
                b'meta',
            })
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(200, zip_bytes, url)

            updated = download.process_config(config_path,
                                              output_dir=output_dir,
                                              session=session)
            self.assertEqual(updated, [{
                'URL': url,
                'is_downloaded': True,
                'status': 'no_data_csv',
            }])
            self.assertEqual(os.listdir(output_dir), [])

    @mock.patch.object(download.time, 'sleep', return_value=None)
    def test_non_zip_http_200_retries_and_marks_failed(self, mock_sleep):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            url = 'https://api.worldbank.org/v2/en/indicator/BAD?downloadformat=csv'
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump([{'URL': url, 'is_downloaded': False}], f)

            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(
                200, b'<html>502 Bad Gateway</html>', url)

            updated = download.process_config(config_path,
                                              output_dir=output_dir,
                                              session=session)
            self.assertFalse(updated[0]['is_downloaded'])
            self.assertIn('not a valid zip', updated[0]['error'])
            self.assertEqual(session.get.call_count, download._MAX_RETRIES)
            self.assertEqual(mock_sleep.call_count, download._MAX_RETRIES - 1)

    @mock.patch.object(download.time, 'sleep', return_value=None)
    def test_transient_502_recovers_on_retry(self, mock_sleep):
        url = 'https://api.worldbank.org/v2/en/indicator/SP.POP.TOTL?downloadformat=csv'
        valid_zip = _make_zip_bytes(
            {'API_SP.POP.TOTL_DS2_en_csv_v2_1.csv': b'data'})
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(502, b'Bad Gateway', url),
            requests.exceptions.Timeout('timed out'),
            _make_response(200, valid_zip, url),
        ]

        resp = download.download_url(session, url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @mock.patch.object(download.time, 'sleep', return_value=None)
    def test_permanent_404_does_not_retry(self, mock_sleep):
        url = 'https://api.worldbank.org/v2/en/indicator/MISSING?downloadformat=csv'
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(404, b'Not Found', url)

        with self.assertRaises(requests.exceptions.HTTPError):
            download.download_url(session, url)
        self.assertEqual(session.get.call_count, 1)
        mock_sleep.assert_not_called()

    def test_resume_handles_legacy_lowercase_url_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            done_url = 'https://api.worldbank.org/v2/en/indicator/DONE?downloadformat=csv'
            todo_url = 'https://api.worldbank.org/v2/en/indicator/TODO?downloadformat=csv'
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump([
                    {
                        'url': done_url,
                        'is_downloaded': True
                    },
                    {
                        'URL': todo_url,
                        'is_downloaded': False
                    },
                ], f)

            zip_bytes = _make_zip_bytes(
                {'API_TODO_DS2_en_csv_v2_1.csv': b'data'})
            session = mock.MagicMock(spec=requests.Session)
            session.get.return_value = _make_response(200, zip_bytes, todo_url)

            updated = download.process_config(config_path,
                                              output_dir=output_dir,
                                              session=session)
            self.assertEqual(updated[0], {
                'URL': done_url,
                'is_downloaded': True
            })
            self.assertEqual(updated[1]['URL'], todo_url)
            self.assertTrue(updated[1]['is_downloaded'])
            session.get.assert_called_once_with(
                todo_url, timeout=download._REQUEST_TIMEOUT)

    @mock.patch.object(download.time, 'sleep', return_value=None)
    def test_main_raises_runtime_error_on_incomplete_download(
            self, mock_sleep):
        del mock_sleep
        with tempfile.TemporaryDirectory() as tmpdir:
            target_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            url = 'https://api.worldbank.org/v2/en/indicator/FAIL?downloadformat=csv'
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump([{'URL': url, 'is_downloaded': False}], f)

            with (mock.patch.object(download, '_TARGET_FOLDER', target_dir),
                  mock.patch.object(download, '_CONFIG_FILE', config_path),
                  mock.patch.object(download.requests, 'Session') as
                  mock_sess_cls):
                mock_sess_cls.return_value.get.return_value = _make_response(
                    502, b'Bad Gateway', url)
                with self.assertRaisesRegex(RuntimeError,
                                            'Failed to download 1 of 1'):
                    download.main([])


if __name__ == '__main__':
    unittest.main()
