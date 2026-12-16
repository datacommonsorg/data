import datetime
import os
import shutil
import types
import unittest
from unittest import mock
import zipfile

from absl import flags
import download_util_script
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


if __name__ == '__main__':
    unittest.main()
