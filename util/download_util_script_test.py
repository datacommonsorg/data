import datetime
import logging
import os
import shutil
import tempfile
import traceback
import types
import unittest
from unittest import mock
import zipfile

from absl import flags
from absl import logging as absl_logging
import download_util_script
import requests
from requests.exceptions import HTTPError


class DownloadFileTest(unittest.TestCase):

    def setUp(self):
        self.temp_dir = "test_output"
        os.makedirs(self.temp_dir, exist_ok=True)

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_txt_file(self, mock_get, mock_head):
        download_url = "http://example.com/test.txt"
        file_content = b"This is a test file."

        # Configure mock for requests.head()
        mock_head_response = mock.MagicMock()
        mock_head_response.status_code = 200
        mock_head_response.headers = {
            'Last-Modified':
                datetime.datetime.now().strftime('%a, %d %b %Y %H:%M:%S GMT')
        }
        mock_head_response.raise_for_status.return_value = None
        mock_head.return_value = mock_head_response

        # Configure mock for requests.get()
        mock_get_response = mock.MagicMock()
        mock_get_response.status_code = 200
        mock_get_response.iter_content.return_value = [file_content]
        mock_get_response.raise_for_status.return_value = None
        mock_get.return_value = mock_get_response

        # Call the function under test
        result = download_util_script.download_file(download_url, self.temp_dir,
                                                    False)

        # Assertions
        self.assertTrue(
            result, "download_file should return True on successful download.")
        mock_head.assert_called_once_with(download_url,
                                          headers=None,
                                          allow_redirects=True,
                                          timeout=10)
        mock_get.assert_called_once_with(download_url,
                                         headers=None,
                                         stream=True,
                                         timeout=30)

        file_path = os.path.join(self.temp_dir, "test.txt")
        self.assertTrue(os.path.exists(file_path))
        with open(file_path, "rb") as f:
            self.assertEqual(f.read(), file_content)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_without_extension(self, mock_get, mock_head):
        download_url = "http://example.com/test"
        file_content = b"This is a test file without extension."

        # Configure mock for requests.head()
        mock_head_response = mock.MagicMock()
        mock_head_response.status_code = 200
        mock_head_response.headers = {
            'Last-Modified':
                datetime.datetime.now().strftime('%a, %d %b %Y %H:%M:%S GMT')
        }
        mock_head_response.raise_for_status.return_value = None
        mock_head.return_value = mock_head_response

        # Configure mock for requests.get()
        mock_get_response = mock.MagicMock()
        mock_get_response.status_code = 200
        mock_get_response.iter_content.return_value = [file_content]
        mock_get_response.raise_for_status.return_value = None
        mock_get.return_value = mock_get_response

        result = download_util_script.download_file(download_url, self.temp_dir,
                                                    False)

        self.assertTrue(
            result, "download_file should return True on successful download.")
        mock_head.assert_called_once_with(download_url,
                                          headers=None,
                                          allow_redirects=True,
                                          timeout=10)
        mock_get.assert_called_once_with(download_url,
                                         headers=None,
                                         stream=True,
                                         timeout=30)

        file_path = os.path.join(self.temp_dir,
                                 "test.xlsx")  # Script appends .xlsx
        self.assertTrue(os.path.exists(file_path))
        with open(file_path, "rb") as f:
            self.assertEqual(f.read(), file_content)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_invalid_url(self, mock_get, mock_head):
        download_url = "invalid_url"

        result = download_util_script.download_file(download_url, self.temp_dir,
                                                    False)

        self.assertFalse(
            result,
            "download_file should return False for an invalid URL format.")
        # Assert that neither head nor get were called as validation should occur first
        mock_head.assert_not_called()
        mock_get.assert_not_called()
        # Ensure no files were created in the output directory
        self.assertFalse(os.listdir(self.temp_dir))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_failure(self, mock_get, mock_head):
        download_url = "http://example.com/error"

        # Configure mock for requests.head() to simulate failure
        mock_head_response = mock.MagicMock()
        mock_head_response.status_code = 404
        mock_head_response.raise_for_status.side_effect = HTTPError(
            "404 Client Error: Not Found for url: " + download_url)
        mock_head.return_value = mock_head_response

        # Configure mock for requests.get() to simulate failure
        mock_get_response = mock.MagicMock()
        mock_get_response.status_code = 404
        mock_get_response.raise_for_status.side_effect = HTTPError(
            "404 Client Error: Not Found for url: " + download_url)
        mock_get.return_value = mock_get_response

        # Pass tries=1 to download_file to disable retries for this test case
        result = download_util_script.download_file(download_url,
                                                    self.temp_dir,
                                                    False,
                                                    tries=1)

        self.assertFalse(
            result, "download_file should return False on download failure.")
        # Assert that both head and get were attempted
        mock_head.assert_called_once_with(download_url,
                                          headers=None,
                                          allow_redirects=True,
                                          timeout=10)
        # requests.get should now only be called once because tries=1
        mock_get.assert_called_once_with(download_url,
                                         headers=None,
                                         stream=True,
                                         timeout=30)
        # Ensure no files (even partially downloaded ones) were left behind
        self.assertFalse(os.listdir(self.temp_dir))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_and_unzip_file(self, mock_get, mock_head):
        download_url = "http://example.com/test.zip"
        # Create a dummy zip file in memory
        zip_content = self._create_test_zip_file_content()

        mock_head_response = mock.MagicMock()
        mock_head_response.status_code = 200
        mock_head_response.headers = {
            'Last-Modified':
                datetime.datetime.now().strftime('%a, %d %b %Y %H:%M:%S GMT')
        }
        mock_head_response.raise_for_status.return_value = None
        mock_head.return_value = mock_head_response

        mock_get_response = mock.MagicMock()
        mock_get_response.status_code = 200
        mock_get_response.iter_content.return_value = [zip_content]
        mock_get_response.raise_for_status.return_value = None
        mock_get.return_value = mock_get_response

        result = download_util_script.download_file(download_url, self.temp_dir,
                                                    True)

        self.assertTrue(
            result,
            "download_file should return True on successful download and unzip."
        )
        self.assertTrue(os.path.exists(os.path.join(
            self.temp_dir, "test.zip")))  # The downloaded zip
        self.assertTrue(
            os.path.exists(os.path.join(self.temp_dir,
                                        "test_file.txt")))  # The unzipped file
        with open(os.path.join(self.temp_dir, "test_file.txt"), "r") as f:
            self.assertEqual(f.read(), "test content")

    def _create_test_zip_file_content(self):
        # Create a in-memory zip file
        # Using BytesIO to simulate file in memory without writing to disk
        from io import BytesIO
        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED,
                             False) as zf:
            zf.writestr("test_file.txt", "test content")
        return zip_buffer.getvalue()


class DownloadScriptHeadersTest(unittest.TestCase):

    def _parse_cli_flags(self, argv: list[str]) -> flags.FlagValues:
        local_flags = flags.FlagValues()
        flag_proxy = types.SimpleNamespace(
            DEFINE_string=lambda *a, **kw: flags.DEFINE_string(
                *a, flag_values=local_flags, **kw),
            DEFINE_bool=lambda *a, **kw: flags.DEFINE_bool(
                *a, flag_values=local_flags, **kw),
            DEFINE_integer=lambda *a, **kw: flags.DEFINE_integer(
                *a, flag_values=local_flags, **kw),
            DEFINE_multi_string=lambda *a, **kw: flags.DEFINE_multi_string(
                *a, flag_values=local_flags, **kw),
        )
        with mock.patch.object(download_util_script, 'flags', flag_proxy):
            download_util_script._define_flags()
        local_flags(['download_util_script.py', *argv])
        return local_flags

    def test_parse_headers_empty_returns_none(self):
        self.assertIsNone(download_util_script._parse_headers([]))

    def test_parse_headers_valid_cases(self):
        self.assertEqual(
            download_util_script._parse_headers(['User-Agent: TestBot/1.0']),
            {'User-Agent': 'TestBot/1.0'})
        self.assertEqual(
            download_util_script._parse_headers([
                '  Referer :  https://example.com:8443/path?a=1  ',
                'Accept: text/html;q=0.9',
            ]), {
                'Referer': 'https://example.com:8443/path?a=1',
                'Accept': 'text/html;q=0.9',
            })

    def test_parse_headers_duplicate_last_wins(self):
        self.assertEqual(
            download_util_script._parse_headers([
                'User-Agent: First/1.0',
                'User-Agent: Second/2.0',
            ]), {'User-Agent': 'Second/2.0'})

    def test_parse_headers_invalid_raises_value_error(self):
        for raw in ('MissingColon', '', ': value', '   : value'):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    download_util_script._parse_headers([raw])

    @mock.patch.object(download_util_script, 'download_file', return_value=True)
    def test_main_passes_parsed_headers(self, mock_download):
        parsed_flags = self._parse_cli_flags([
            '--download_url=https://example.com/data.csv',
            '--output_folder=out',
            '--header=User-Agent: TestBot/1.0 (a, b)',
            '--header=Accept: text/csv;q=0.9',
        ])
        with mock.patch.object(download_util_script, 'FLAGS', parsed_flags):
            download_util_script.main(['download_util_script.py'])

        mock_download.assert_called_once_with(
            'https://example.com/data.csv', 'out', False, {
                'User-Agent': 'TestBot/1.0 (a, b)',
                'Accept': 'text/csv;q=0.9',
            }, 3, 5, 2)

    @mock.patch.object(download_util_script, 'download_file', return_value=True)
    def test_main_passes_none_when_no_headers(self, mock_download):
        parsed_flags = self._parse_cli_flags([
            '--download_url=https://example.com/data.csv',
            '--output_folder=out',
        ])
        with mock.patch.object(download_util_script, 'FLAGS', parsed_flags):
            download_util_script.main(['download_util_script.py'])

        mock_download.assert_called_once_with('https://example.com/data.csv',
                                              'out', False, None, 3, 5, 2)

    @mock.patch.object(download_util_script, 'download_file')
    def test_main_exits_nonzero_on_invalid_header(self, mock_download):
        parsed_flags = self._parse_cli_flags([
            '--download_url=https://example.com/data.csv',
            '--output_folder=out',
            '--header=NoColon',
        ])
        with mock.patch.object(download_util_script, 'FLAGS', parsed_flags):
            with self.assertRaises(SystemExit) as ctx:
                download_util_script.main(['download_util_script.py'])

        self.assertEqual(ctx.exception.code, 1)
        mock_download.assert_not_called()

    @mock.patch.object(download_util_script, 'download_file')
    def test_main_exits_nonzero_on_empty_url(self, mock_download):
        parsed_flags = self._parse_cli_flags(
            ['--download_url=', '--output_folder=out'])
        with mock.patch.object(download_util_script, 'FLAGS', parsed_flags):
            with self.assertLogs('absl', level='ERROR') as logs:
                with self.assertRaises(SystemExit) as ctx:
                    download_util_script.main(['download_util_script.py'])

        self.assertEqual(logs.output,
                         ['ERROR:absl:--download_url is required. Exiting.'])
        self.assertEqual(ctx.exception.code, 1)
        mock_download.assert_not_called()

    def test_parse_headers_invalid_does_not_echo_value(self):
        for raw in ('X-Api-Key FakeHeaderValue', '  : FakeHeaderValue'):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    download_util_script._parse_headers([raw])
                self.assertNotIn('FakeHeaderValue', str(ctx.exception))


class DownloadErrorsAndRedactionTest(unittest.TestCase):

    _URL = 'https://example.com/data.csv?API_Key=FakeValue123&page=1'
    _SAFE_URL = 'https://example.com/data.csv?API_Key=[REDACTED]&page=1'

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp_dir)
        self.addCleanup(absl_logging.set_verbosity,
                        absl_logging.get_verbosity())
        absl_logging.set_verbosity(absl_logging.INFO)
        self.mock_head = self._patch('requests.head')
        self.mock_head.return_value.headers = {}
        self.mock_get = self._patch('requests.get')
        self.mock_get.return_value.iter_content.return_value = [b'a,b\n']
        self._patch('time.sleep')

    def _patch(self, target: str) -> mock.MagicMock:
        patcher = mock.patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _download(self, url: str, unzip: bool = False) -> tuple[bool, str]:
        """Returns the download_file() result and everything it logged."""
        with self.assertLogs(level='INFO') as logs:
            result = download_util_script.download_file(url,
                                                        self.temp_dir,
                                                        unzip,
                                                        tries=2)
        return result, '\n'.join(logs.output)

    def test_success_logs_redacted_url_and_requests_raw_url(self):
        result, logs = self._download(self._URL)

        self.assertTrue(result)
        self.assertEqual(self.mock_get.call_args.args, (self._URL,))
        self.assertIn(self._SAFE_URL, logs)
        self.assertNotIn('FakeValue123', logs)

    def test_http_error_is_redacted_in_all_logs(self):
        error = HTTPError(f'403 Client Error: Forbidden for url: {self._URL}')
        self.mock_head.return_value.raise_for_status.side_effect = error
        self.mock_get.return_value.raise_for_status.side_effect = error

        result, logs = self._download(self._URL)

        self.assertFalse(result)
        self.assertEqual(self.mock_get.call_count, 2)
        self.assertIn('Direct HEAD request failed', logs)
        self.assertIn('retry.api', logs)
        self.assertIn('network/HTTP error', logs)
        self.assertNotIn('File system error', logs)
        self.assertNotIn('FakeValue123', logs)

    def test_retry_logger_redacts_other_callers(self):
        with self.assertLogs('retry.api', level='WARNING') as logs:
            logging.getLogger('retry.api').warning('Failed: %s', self._URL)

        self.assertIn(self._SAFE_URL, logs.output[0])
        self.assertNotIn('FakeValue123', logs.output[0])

    def test_retry_method_error_keeps_type_response_and_request(self):
        response = requests.Response()
        request = requests.Request('GET', self._URL).prepare()
        self.mock_get.side_effect = HTTPError(
            f'500 Server Error for url: {self._URL}',
            response=response,
            request=request)

        with self.assertRaises(HTTPError) as ctx:
            download_util_script._retry_method(self._URL, None, 1, 0, 1)

        self.assertEqual(str(ctx.exception),
                         f'500 Server Error for url: {self._SAFE_URL}')
        self.assertIs(ctx.exception.response, response)
        self.assertIs(ctx.exception.request, request)
        self.assertNotIn('FakeValue123',
                         ''.join(traceback.format_exception(ctx.exception)))

    def test_unparsable_last_modified_header_is_redacted(self):
        self.mock_head.return_value.headers = {'Last-Modified': self._URL}

        result, logs = self._download('https://example.com/data.csv')

        self.assertTrue(result)
        self.assertIn('Could not parse Last-Modified header', logs)
        self.assertNotIn('FakeValue123', logs)

    def test_path_embedded_value_is_redacted_in_file_names(self):
        for path in ('/key/FakePathValue', '//key/FakePathValue',
                     '/api/area/csv/FakePathValue'):
            with self.subTest(path=path):
                result, logs = self._download(f'https://example.com{path}')

                self.assertTrue(result)
                self.assertTrue(
                    os.path.exists(
                        os.path.join(self.temp_dir, 'FakePathValue.xlsx')))
                self.assertIn('[REDACTED].xlsx', logs)
                self.assertNotIn('FakePathValue', logs)
                os.remove(os.path.join(self.temp_dir, 'FakePathValue.xlsx'))

    def test_short_file_name_does_not_corrupt_error_text(self):
        self.mock_get.return_value.iter_content.side_effect = ValueError(
            'a bad value at a chunk')

        result, logs = self._download('https://example.com/key/a')

        self.assertFalse(result)
        self.assertIn('Value error', logs)
        self.assertIn('a bad value at a chunk', logs)

    def test_invalid_zip_is_reported_redacted_and_deleted(self):
        result, logs = self._download('https://example.com/key/FakeZip.zip',
                                      unzip=True)

        self.assertFalse(result)
        self.assertIn('Unzipping error', logs)
        self.assertNotIn('FakeZip', logs)
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_unzip_file_raises_invalid_zip_file_error(self):
        path = os.path.join(self.temp_dir, 'corrupt.zip')
        with open(path, 'wb') as f:
            f.write(b'not-a-zip')

        with self.assertRaises(download_util_script.InvalidZipFileError) as ctx:
            download_util_script.unzip_file(path, self.temp_dir)
        self.assertIsInstance(ctx.exception.__cause__, zipfile.BadZipFile)

        with self.assertRaises(download_util_script.InvalidZipFileError) as ctx:
            download_util_script.unzip_file(path, self.temp_dir, '[REDACTED]')
        self.assertEqual(str(ctx.exception), 'Invalid Zip File: [REDACTED]')
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_file_system_error_redacts_file_path(self):
        path = os.path.join(self.temp_dir, 'FakePathValue.xlsx')
        with mock.patch('builtins.open',
                        side_effect=PermissionError(13, 'Permission denied',
                                                    path)):
            result, logs = self._download(
                'https://example.com/key/FakePathValue')

        self.assertFalse(result)
        self.assertIn('File system error', logs)
        self.assertIn('Permission denied', logs)
        self.assertNotIn('FakePathValue', logs)

    def test_unexpected_error_deletes_file_and_raises_redacted(self):
        self.mock_get.return_value.iter_content.side_effect = KeyError(
            self._URL)

        with self.assertLogs(level='INFO') as logs:
            with self.assertRaises(RuntimeError) as ctx:
                download_util_script.download_file(self._URL, self.temp_dir,
                                                   False)

        self.assertNotIn('FakeValue123', '\n'.join(logs.output))
        self.assertNotIn('FakeValue123',
                         ''.join(traceback.format_exception(ctx.exception)))
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_failed_cleanup_is_logged_in_both_error_handlers(self):
        with mock.patch('os.remove', side_effect=PermissionError('denied')):
            self.mock_get.return_value.iter_content.side_effect = OSError(
                'disk full')
            result, logs = self._download('https://example.com/handled.csv')
            self.assertFalse(result)
            self.assertIn('Failed to delete', logs)

            self.mock_get.return_value.iter_content.side_effect = KeyError('x')
            with self.assertLogs(level='WARNING') as unexpected_logs:
                with self.assertRaises(RuntimeError):
                    download_util_script.download_file(
                        'https://example.com/unexpected.csv', self.temp_dir,
                        False)
            self.assertIn('Failed to delete', '\n'.join(unexpected_logs.output))

    def test_invalid_urls_return_false_without_requests(self):
        for url in (None, 123, b'https://example.com/?API_Key=FakeValue123',
                    'https://[::1/data.csv?API_Key=FakeValue123'):
            with self.subTest(url=url):
                result, logs = self._download(url)

                self.assertFalse(result)
                self.assertIn('Invalid URL', logs)
                self.assertNotIn('FakeValue123', logs)
        self.mock_head.assert_not_called()
        self.mock_get.assert_not_called()

    def test_invalid_output_folder_raises_value_error(self):
        for folder in ('', '   ', None):
            with self.subTest(folder=folder):
                with self.assertRaisesRegex(ValueError,
                                            'Invalid output_folder'):
                    download_util_script.download_file(self._URL, folder, False)
        self.mock_head.assert_not_called()
        self.mock_get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
