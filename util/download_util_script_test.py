import datetime
import http.server
import os
import shutil
import threading
import types
import unittest
from unittest import mock
import zipfile

from absl import flags
import download_util_script
import requests
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError
from requests.exceptions import InvalidSchema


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


class DownloadScriptRedactionTest(unittest.TestCase):

    def setUp(self):
        self.temp_dir = "test_output_redaction"
        os.makedirs(self.temp_dir, exist_ok=True)
        self.addCleanup(download_util_script.redaction.clear_registered_secrets)

    def tearDown(self):
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

    @mock.patch('time.sleep')
    @mock.patch('requests.get')
    def test_retry_method_redacts_api_key_in_info_and_retry_logs(
            self, mock_get, unused_mock_sleep):
        token = 'synthetic-' + 'ndap-secret-' + '9876543210'
        secret_url = f'https://example.com/v1/openapi?API_Key={token}&ind=I1'

        first_resp = mock.MagicMock()
        first_resp.raise_for_status.side_effect = HTTPError(
            f'500 Server Error: for url: {secret_url}')
        second_resp = mock.MagicMock()
        second_resp.raise_for_status.return_value = None
        mock_get.side_effect = [first_resp, second_resp]

        with self.assertLogs('absl', level='INFO') as absl_logs:
            with self.assertLogs('retry.api', level='WARNING') as retry_logs:
                resp = download_util_script._retry_method(secret_url,
                                                          None,
                                                          tries=2,
                                                          delay=0,
                                                          backoff=1)

        self.assertIs(resp, second_resp)
        mock_get.assert_called_with(secret_url,
                                    headers=None,
                                    stream=True,
                                    timeout=30)
        joined_absl = '\n'.join(absl_logs.output)
        joined_retry = '\n'.join(retry_logs.output)
        self.assertNotIn(token, joined_absl)
        self.assertNotIn(token, joined_retry)
        self.assertIn('[REDACTED]', joined_absl)
        self.assertIn('[REDACTED]', joined_retry)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_api_key_on_error(self, mock_get, mock_head):
        token = 'synthetic-' + 'download-token-' + '12345678'
        secret_url = f'https://example.com/data.csv?API_Key={token}&pageno=1'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.raise_for_status.side_effect = HTTPError(
            f'403 Client Error: Forbidden for url: {secret_url}')
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.raise_for_status.side_effect = HTTPError(
            f'403 Client Error: Forbidden for url: {secret_url}')
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            result = download_util_script.download_file(secret_url,
                                                        self.temp_dir,
                                                        False,
                                                        tries=1)

        self.assertFalse(result)
        mock_head.assert_called_once_with(secret_url,
                                          headers=None,
                                          allow_redirects=True,
                                          timeout=10)
        mock_get.assert_called_once_with(secret_url,
                                         headers=None,
                                         stream=True,
                                         timeout=30)
        joined = '\n'.join(absl_logs.output)
        self.assertNotIn(token, joined)
        self.assertIn('[REDACTED]', joined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_api_key_on_success(self, mock_get,
                                                      mock_head):
        token = 'synthetic-' + 'download-ok-' + '87654321'
        secret_url = f'https://example.com/ok.csv?API_Key={token}&pageno=1'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'col\n1\n']
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            result = download_util_script.download_file(secret_url,
                                                        self.temp_dir,
                                                        False,
                                                        tries=1)

        self.assertTrue(result)
        mock_get.assert_called_once_with(secret_url,
                                         headers=None,
                                         stream=True,
                                         timeout=30)
        joined = '\n'.join(absl_logs.output)
        self.assertNotIn(token, joined)
        self.assertIn('[REDACTED]', joined)

    @mock.patch('time.sleep')
    @mock.patch('requests.get')
    def test_retry_method_redacts_exhausted_http_error_and_preserves_metadata(
            self, mock_get, unused_mock_sleep):
        token = 'synthetic-' + 'exhausted-secret-' + '44556677'
        secret_url = f'https://example.com/v1/openapi?API_Key={token}&ind=I1'
        mock_req = mock.MagicMock()
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 500
        mock_resp.raise_for_status.side_effect = HTTPError(
            f'500 Server Error for url: {secret_url}',
            response=mock_resp,
            request=mock_req,
        )
        mock_get.return_value = mock_resp

        with self.assertRaises(HTTPError) as ctx:
            download_util_script._retry_method(secret_url,
                                               None,
                                               tries=2,
                                               delay=0,
                                               backoff=1)

        self.assertNotIn(token, str(ctx.exception))
        self.assertIn('[REDACTED]', str(ctx.exception))
        self.assertIs(ctx.exception.response, mock_resp)
        self.assertIs(ctx.exception.request, mock_req)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)

    @mock.patch('requests.get')
    def test_retry_method_redacts_comma_secret_in_http_error(self, mock_get):
        secret_url = (
            'https://example.com/v1/openapi?API_Key=PartOne,PartTwo&ind=I1')
        mock_resp = mock.MagicMock()
        mock_resp.raise_for_status.side_effect = HTTPError(
            f'403 Forbidden for url: {secret_url}')
        mock_get.return_value = mock_resp

        with self.assertRaises(HTTPError) as ctx:
            download_util_script._retry_method(secret_url,
                                               None,
                                               tries=1,
                                               delay=0,
                                               backoff=1)

        self.assertNotIn('PartOne', str(ctx.exception))
        self.assertNotIn('PartTwo', str(ctx.exception))
        self.assertIn('[REDACTED]', str(ctx.exception))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_path_embedded_key_in_filename_logs(
            self, mock_get, mock_head):
        token = 'PathSecret' + 'Token987654321'
        secret_url = f'https://example.com/key/{token}'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'col\n1\n']
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            result = download_util_script.download_file(secret_url,
                                                        self.temp_dir,
                                                        False,
                                                        tries=1)

        self.assertTrue(result)
        joined = '\n'.join(absl_logs.output)
        self.assertNotIn(token, joined)
        self.assertIn('[REDACTED].xlsx', joined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_path_key_on_bad_zip_cleanup(
            self, mock_get, mock_head):
        token = 'ZipSecret' + 'Token11223344'
        secret_url = f'https://example.com/key/{token}.zip'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'not-a-zip']
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            result = download_util_script.download_file(secret_url,
                                                        self.temp_dir,
                                                        True,
                                                        tries=1)

        self.assertFalse(result)
        joined = '\n'.join(absl_logs.output)
        self.assertNotIn(token, joined)
        self.assertIn('[REDACTED]', joined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_firms_path_key_in_filename_logs(
            self, mock_get, mock_head):
        token = 'FirmsSecret' + 'Token55667788'
        secret_url = f'https://example.com/api/area/csv/{token}'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'col\n1\n']
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            result = download_util_script.download_file(secret_url,
                                                        self.temp_dir,
                                                        False,
                                                        tries=1)

        self.assertTrue(result)
        joined = '\n'.join(absl_logs.output)
        self.assertNotIn(token, joined)
        self.assertIn('[REDACTED].xlsx', joined)

    def test_parse_headers_invalid_does_not_echo_value(self):
        token = 'HeaderSecret' + 'Value999888'
        for raw in (f'X-Api-Key {token}', f'   : {token}'):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    download_util_script._parse_headers([raw])
                self.assertNotIn(token, str(ctx.exception))

    def _start_local_server(self, handler_cls):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler_cls)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_retry_method_redacts_comma_and_semicolon_keys_across_redirects(
            self):

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *unused_args):
                pass

            def do_GET(self):  # pylint: disable=invalid-name
                if self.path.startswith('/start'):
                    query = self.path.split('?', 1)[1]
                    self.send_response(302)
                    self.send_header('Location', f'/final?{query}')
                    self.end_headers()
                elif self.path.startswith('/rotate'):
                    self.send_response(302)
                    self.send_header('Location',
                                     '/final?API_Key=NewKeyA,NewKeyB&ind=I1')
                    self.end_headers()
                else:
                    self.send_response(403)
                    self.end_headers()

        port = self._start_local_server(_Handler)
        session = requests.Session()
        session.trust_env = False
        self.addCleanup(session.close)

        for path, leaked_tokens in (
            ('/start?API_Key=RedirOne,RedirTwo&ind=I1', ('RedirOne',
                                                         'RedirTwo')),
            ('/start?API_Key=RedirOne;RedirTwo&ind=I1', ('RedirOne',
                                                         'RedirTwo')),
            ('/rotate?API_Key=OrigOne,OrigTwo&ind=I1', ('OrigOne', 'OrigTwo',
                                                        'NewKeyA', 'NewKeyB')),
            ('/direct?API_Key=PrepOne PrepTwo,PrepThree&ind=I1',
             ('PrepOne', 'PrepTwo', 'PrepThree')),
        ):
            url = f'http://127.0.0.1:{port}{path}'
            with self.subTest(path=path):
                with self.assertLogs('absl', level='INFO') as absl_logs:
                    with self.assertRaises(HTTPError) as ctx:
                        download_util_script._retry_method(url,
                                                           None,
                                                           tries=1,
                                                           delay=0,
                                                           backoff=1,
                                                           session=session)
                combined = '\n'.join([str(ctx.exception), *absl_logs.output])
                for tok in leaked_tokens:
                    self.assertNotIn(tok, combined)
                self.assertIn('[REDACTED]', str(ctx.exception))

    def test_download_file_redacts_head_and_get_redirect_comma_keys(self):

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *unused_args):
                pass

            def do_HEAD(self):  # pylint: disable=invalid-name
                if self.path.startswith('/file'):
                    self.send_response(302)
                    self.send_header('Location',
                                     '/head-final?API_Key=HeadA,HeadB')
                    self.end_headers()
                else:
                    self.send_response(403)
                    self.end_headers()

            def do_GET(self):  # pylint: disable=invalid-name
                if self.path.startswith('/file'):
                    self.send_response(302)
                    self.send_header('Location',
                                     '/get-final?API_Key=GetNewA,GetNewB')
                    self.end_headers()
                else:
                    self.send_response(403)
                    self.end_headers()

        port = self._start_local_server(_Handler)
        session = requests.Session()
        session.trust_env = False
        self.addCleanup(session.close)
        url = f'http://127.0.0.1:{port}/file.csv?API_Key=StartA,StartB'

        with self.assertLogs('absl', level='INFO') as absl_logs:
            ok = download_util_script.download_file(url,
                                                    self.temp_dir,
                                                    False,
                                                    tries=1,
                                                    session=session)

        self.assertFalse(ok)
        joined = '\n'.join(absl_logs.output)
        for tok in ('StartA', 'StartB', 'HeadA', 'HeadB', 'GetNewA', 'GetNewB'):
            self.assertNotIn(tok, joined)
        self.assertIn('[REDACTED]', joined)

    def test_redact_url_text_handles_prepared_reordered_and_attached_urls(self):
        raw_url = 'HTTP://EXAMPLE.COM/a?API_Key=PrepOne PrepTwo,PrepThree&ind=I1'
        prep_url = requests.Request('GET', raw_url).prepare().url
        safe_url = download_util_script.redaction.redact_url(raw_url)
        scrubbed = download_util_script._redact_url_text(
            f'403 Client Error: Forbidden for url: {prep_url}',
            raw_url,
            safe_url,
        )
        for tok in ('PrepOne', 'PrepTwo', 'PrepThree'):
            self.assertNotIn(tok, scrubbed)
        self.assertIn('[REDACTED]', scrubbed)

        reordered_base = 'https://example.com/start?API_Key=ReordA,ReordB&ind=I1'
        scrubbed_reordered = download_util_script._redact_url_text(
            '403 for url: https://example.com/final?extra=1&API_Key=ReordA,ReordB',
            reordered_base,
            download_util_script.redaction.redact_url(reordered_base),
        )
        self.assertNotIn('ReordA', scrubbed_reordered)
        self.assertNotIn('ReordB', scrubbed_reordered)
        self.assertIn('[REDACTED]', scrubbed_reordered)

        hist_resp = requests.Response()
        hist_resp.headers['Location'] = '/hop?API_Key=HopA,HopB'
        final_resp = requests.Response()
        final_resp.url = 'https://example.com/final?API_Key=FinalA;FinalB'
        final_resp.history = [hist_resp]
        final_req = requests.Request(
            'GET', 'https://example.com/conn?API_Key=ConnA,ConnB').prepare()
        conn_err = RequestsConnectionError(
            'Max retries exceeded with url: /conn?API_Key=ConnA,ConnB '
            '(via /hop?API_Key=HopA,HopB -> '
            'https://example.com/final?API_Key=FinalA;FinalB)',
            request=final_req,
            response=final_resp,
        )
        redacted_exc = download_util_script._redact_request_exception(
            conn_err, reordered_base,
            download_util_script.redaction.redact_url(reordered_base))
        self.assertIsInstance(redacted_exc, RequestsConnectionError)
        self.assertIs(redacted_exc.response, final_resp)
        self.assertIs(redacted_exc.request, final_req)
        for tok in ('HopA', 'HopB', 'FinalA', 'FinalB', 'ConnA', 'ConnB'):
            self.assertNotIn(tok, str(redacted_exc))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_redacts_redirected_url_on_stream_error(
            self, mock_get, mock_head):
        orig_url = 'https://example.com/data.csv?API_Key=OrigA,OrigB'
        redir_url = 'https://example.com/cdn/data.csv?API_Key=StreamA,StreamB'

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.url = redir_url
        mock_get_resp.headers = {}
        mock_get_resp.iter_content.side_effect = RequestsConnectionError(
            f'Stream broke for url: {redir_url}')
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            ok = download_util_script.download_file(orig_url,
                                                    self.temp_dir,
                                                    False,
                                                    tries=1)

        self.assertFalse(ok)
        joined = '\n'.join(absl_logs.output)
        for tok in ('OrigA', 'OrigB', 'StreamA', 'StreamB'):
            self.assertNotIn(tok, joined)
        self.assertIn('[REDACTED]', joined)

    def test_redact_url_text_handles_userinfo_comma_across_path_change(self):
        raw_url = 'https://user:PassA,PassB@example.com/start?API_Key=KeyA,KeyB'
        scrubbed = download_util_script._redact_url_text(
            '401 for url: '
            'https://user:PassA,PassB@example.com/final?API_Key=KeyA,KeyB',
            raw_url,
            download_util_script.redaction.redact_url(raw_url),
        )
        for tok in ('PassA', 'PassB', 'KeyA', 'KeyB'):
            self.assertNotIn(tok, scrubbed)
        self.assertIn('[REDACTED]', scrubbed)

    def test_retry_and_download_no_prefix_shadowing_across_redirects(self):

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *unused_args):
                pass

            def _handle(self):
                if self.path.startswith('/very/long/starting/path-comma'):
                    self.send_response(302)
                    self.send_header('Location',
                                     '/b?API_Key=KeyAlpha,KeyBeta&ind=I1')
                    self.end_headers()
                elif self.path.startswith('/very/long/starting/path-semi'):
                    self.send_response(302)
                    self.send_header('Location',
                                     '/b?API_Key=KeyAlpha;KeyBeta&ind=I1')
                    self.end_headers()
                else:
                    self.send_response(500)
                    self.end_headers()

            def do_HEAD(self):  # pylint: disable=invalid-name
                self._handle()

            def do_GET(self):  # pylint: disable=invalid-name
                self._handle()

        port = self._start_local_server(_Handler)
        session = requests.Session()
        session.trust_env = False
        self.addCleanup(session.close)

        for start_path in (
                '/very/long/starting/path-comma?API_Key=KeyAlpha',
                '/very/long/starting/path-semi?API_Key=KeyAlpha',
        ):
            url = f'http://127.0.0.1:{port}{start_path}'
            with self.subTest(start_path=start_path):
                with self.assertLogs('absl', level='INFO') as absl_logs:
                    with self.assertLogs('retry.api',
                                         level='WARNING') as retry_logs:
                        with self.assertRaises(HTTPError) as ctx:
                            download_util_script._retry_method(url,
                                                               None,
                                                               tries=2,
                                                               delay=0,
                                                               backoff=1,
                                                               session=session)
                combined = '\n'.join(
                    [str(ctx.exception), *absl_logs.output, *retry_logs.output])
                self.assertNotIn('KeyAlpha', combined)
                self.assertNotIn('KeyBeta', combined)
                self.assertIn('API_Key=[REDACTED]&ind=I1', str(ctx.exception))
                self.assertIn('API_Key=[REDACTED]&ind=I1',
                              '\n'.join(retry_logs.output))

                with self.assertLogs('absl', level='INFO') as dl_logs:
                    ok = download_util_script.download_file(url,
                                                            self.temp_dir,
                                                            False,
                                                            tries=1,
                                                            session=session)
                self.assertFalse(ok)
                joined_dl = '\n'.join(dl_logs.output)
                self.assertNotIn('KeyAlpha', joined_dl)
                self.assertNotIn('KeyBeta', joined_dl)
                self.assertIn('API_Key=[REDACTED]&ind=I1', joined_dl)

    def test_redact_url_text_prefix_shadowing_and_boundaries(self):
        long_url = 'https://ex.com/very/long/path?API_Key=KeyAlpha'
        safe_long = download_util_script.redaction.redact_url(long_url)
        short_comma = 'https://ex.com/b?API_Key=KeyAlpha,KeyBeta'
        short_semi = 'https://ex.com/b?API_Key=KeyAlpha;KeyBeta'
        short_multi = 'https://ex.com/b?x=1&API_Key=KeyAlpha,KeyBeta&y=2'

        for text, extra, expected in (
            (f'403 for url: {short_comma}', [short_comma],
             '403 for url: https://ex.com/b?API_Key=[REDACTED]'),
            (f'403 for url: {short_semi}', [short_semi],
             '403 for url: https://ex.com/b?API_Key=[REDACTED]'),
            ('403 for url: https://ex.com/c?API_Key=KeyAlpha,KeyBeta',
             [short_comma], '403 for url: https://ex.com/c?API_Key=[REDACTED]'),
            ('403 for url: https://ex.com/c?z=9&API_Key=KeyAlpha,KeyBeta',
             [short_multi
             ], '403 for url: https://ex.com/c?z=9&API_Key=[REDACTED]'),
            ('403 for url: /very/long/path?API_Key=KeyAlpha,KeyBeta',
             [short_comma], '403 for url: /very/long/path?API_Key=[REDACTED]'),
            ('403 for url: https://ex.com/b?API_Key=KeyAlpha, retrying in 1s',
             [], '403 for url: https://ex.com/b?API_Key=[REDACTED], retrying '
             'in 1s'),
            ('403 for url: https://ex.com/very/long/path?API_Key=KeyAlpha#top',
             [],
             '403 for url: https://ex.com/very/long/path?API_Key=[REDACTED]#top'
            ),
            ('403 for url: https://ex.com/c?z=1&API_Key=KeyAlpha,KeyBeta, '
             'retrying', [short_multi],
             '403 for url: https://ex.com/c?z=1&API_Key=[REDACTED], retrying'),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    download_util_script._redact_url_text(text,
                                                          long_url,
                                                          safe_long,
                                                          extra_urls=extra),
                    expected,
                )

        # Fragments (full, reordered, and SPA hash-query) without shadowing.
        frag_long = 'https://ex.com/very/long/path#API_Key=FragA'
        frag_short = 'https://ex.com/b#tab=1&API_Key=FragA,FragB'
        frag_spa = 'https://ex.com/b#/view?tab=1&API_Key=FragA,FragB'
        for text, extra, expected in (
            ('err: https://ex.com/b#API_Key=FragA,FragB',
             ['https://ex.com/b#API_Key=FragA,FragB'
             ], 'err: https://ex.com/b#API_Key=[REDACTED]'),
            ('err: https://ex.com/c#API_Key=FragA,FragB.', [frag_short],
             'err: https://ex.com/c#API_Key=[REDACTED].'),
            ('err: https://ex.com/c#other=2&API_Key=FragA,FragB', [frag_short],
             'err: https://ex.com/c#other=2&API_Key=[REDACTED]'),
            ('err: https://ex.com/c#/view?other=2&API_Key=FragA,FragB',
             [frag_spa
             ], 'err: https://ex.com/c#/view?other=2&API_Key=[REDACTED]'),
        ):
            with self.subTest(frag_text=text):
                self.assertEqual(
                    download_util_script._redact_url_text(
                        text,
                        frag_long,
                        download_util_script.redaction.redact_url(frag_long),
                        extra_urls=extra,
                    ),
                    expected,
                )

        # Reordered query param ending in trailing sentence period.
        dot_url = 'https://ex.com/start?API_Key=KeyA,DotB&ind=I1'
        prefix_url = 'https://ex.com/very/long/start/path?API_Key=KeyA'
        self.assertEqual(
            download_util_script._redact_url_text(
                'Failed for url: https://ex.com/final?ind=I1&API_Key=KeyA,DotB.',
                prefix_url,
                download_util_script.redaction.redact_url(prefix_url),
                extra_urls=[dot_url],
            ),
            'Failed for url: https://ex.com/final?ind=I1&API_Key=[REDACTED].',
        )

        # Trailing-slash paths match continuations, while queries ending in '/'
        # still require a query boundary.
        slash_url = 'https://ex.com/key/SecretSlash/'
        nested_slash = 'https://ex.com/key/SecretSlash/key/InnerSecret'
        self.assertEqual(
            download_util_script._redact_url_text(
                '404 for url: https://ex.com/key/SecretSlash/report.csv',
                slash_url,
                download_util_script.redaction.redact_url(slash_url),
            ),
            '404 for url: https://ex.com/key/[REDACTED]/report.csv',
        )
        self.assertEqual(
            download_util_script._redact_url_text(
                f'404 for url: {nested_slash}',
                slash_url,
                download_util_script.redaction.redact_url(slash_url),
                extra_urls=[nested_slash],
            ),
            '404 for url: https://ex.com/key/[REDACTED]/key/[REDACTED]',
        )
        bare_path_url = 'https://ex.com/key/SecretBare'
        for suffix in ('/sub', '?x=1', '#top', '.'):
            with self.subTest(suffix=suffix):
                self.assertEqual(
                    download_util_script._redact_url_text(
                        f'{bare_path_url}{suffix}',
                        bare_path_url,
                        download_util_script.redaction.redact_url(
                            bare_path_url),
                    ),
                    f'https://ex.com/key/[REDACTED]{suffix}',
                )
        qslash_long = 'https://ex.com/very/long/path?API_Key=KeySlash/'
        qslash_short = 'https://ex.com/b?API_Key=KeySlash/Tail,Extra'
        self.assertEqual(
            download_util_script._redact_url_text(
                'https://ex.com/c?API_Key=KeySlash/Tail,Extra',
                qslash_long,
                download_util_script.redaction.redact_url(qslash_long),
                extra_urls=[qslash_short],
            ),
            'https://ex.com/c?API_Key=[REDACTED]',
        )

        # KeyA must not split KeyA.KeyB, KeyA,KeyB, or KeyA;KeyB.
        dot_comma_url = 'https://ex.com/b?API_Key=KeyA.KeyB,KeyC'
        self.assertEqual(
            download_util_script._redact_url_text(
                'https://ex.com/c?API_Key=KeyA.KeyB,KeyC',
                prefix_url,
                download_util_script.redaction.redact_url(prefix_url),
                extra_urls=[dot_comma_url],
            ),
            'https://ex.com/c?API_Key=[REDACTED]',
        )
        with mock.patch.object(download_util_script.redaction,
                               'redact_text',
                               side_effect=lambda s: s):
            for sep in ('.', ',', ';'):
                sample = f'https://ex.com/very/long/start/path?API_Key=KeyA{sep}KeyB'
                with self.subTest(sep=sep):
                    self.assertEqual(
                        download_util_script._redact_url_text(
                            sample,
                            prefix_url,
                            download_util_script.redaction.redact_url(
                                prefix_url),
                        ),
                        sample,
                    )

        # Non-secret URLs and parameters are never over-redacted.
        non_secret = 'https://ex.com/a?monkey=apple'
        self.assertEqual(
            download_util_script._redact_url_text(
                non_secret,
                non_secret,
                download_util_script.redaction.redact_url(non_secret),
            ),
            non_secret,
        )
        mixed = 'https://ex.com/a?API_Key=apple&monkey=apple'
        self.assertEqual(
            download_util_script._redact_url_text(
                mixed,
                mixed,
                download_util_script.redaction.redact_url(mixed),
            ),
            'https://ex.com/a?API_Key=[REDACTED]&monkey=apple',
        )
        self.assertEqual(
            download_util_script._redact_url_text(
                'https://ex.com/a?monkey=KeyA',
                prefix_url,
                download_util_script.redaction.redact_url(prefix_url),
            ),
            'https://ex.com/a?monkey=KeyA',
        )

    def test_invalid_schema_redirect_redacts_userinfo_and_query_tails(self):

        class _Handler(http.server.BaseHTTPRequestHandler):

            def log_message(self, *unused_args):
                pass

            def _handle(self):
                if self.path.startswith('/very/long/comma'):
                    target = ('ftp://user:PassA,PassB@example.com/file'
                              '?API_Key=KeyA,KeyB')
                else:
                    target = ('ftp://user:PassA;PassB@example.com/file'
                              '?API_Key=KeyA;KeyB')
                self.send_response(302)
                self.send_header('Location', target)
                self.end_headers()

            def do_HEAD(self):  # pylint: disable=invalid-name
                self._handle()

            def do_GET(self):  # pylint: disable=invalid-name
                self._handle()

        port = self._start_local_server(_Handler)
        session = requests.Session()
        session.trust_env = False
        self.addCleanup(session.close)

        for start_path in (
                '/very/long/comma?API_Key=KeyA',
                '/very/long/semi?API_Key=KeyA',
        ):
            url = f'http://127.0.0.1:{port}{start_path}'
            with self.subTest(start_path=start_path):
                with self.assertLogs('absl', level='INFO'):
                    with self.assertRaises(InvalidSchema) as ctx:
                        download_util_script._retry_method(url,
                                                           None,
                                                           tries=1,
                                                           delay=0,
                                                           backoff=1,
                                                           session=session)
                err_msg = str(ctx.exception)
                for tok in ('PassA', 'PassB', 'KeyA', 'KeyB'):
                    self.assertNotIn(tok, err_msg)
                self.assertIn(
                    'ftp://[REDACTED]@example.com/file?API_Key=[REDACTED]',
                    err_msg)

                with self.assertLogs('absl', level='INFO') as dl_logs:
                    ok = download_util_script.download_file(url,
                                                            self.temp_dir,
                                                            False,
                                                            tries=1,
                                                            session=session)
                self.assertFalse(ok)
                joined = '\n'.join(dl_logs.output)
                for tok in ('PassA', 'PassB', 'KeyA', 'KeyB'):
                    self.assertNotIn(tok, joined)
                self.assertIn(
                    'ftp://[REDACTED]@example.com/file?API_Key=[REDACTED]',
                    joined)

    def test_invalid_schema_double_quoted_and_populated_request(self):
        base_url = 'http://example.com/very/long/start?API_Key=KeyA'
        safe_base = download_util_script.redaction.redact_url(base_url)

        double_quoted_exc = InvalidSchema(
            'No connection adapters were found for '
            '"ftp://user:PassA,PassB@example.com/file?API_Key=KeyA,KeyB"')
        scrubbed_dq = download_util_script._redact_request_exception(
            double_quoted_exc, base_url, safe_base)
        self.assertIsInstance(scrubbed_dq, InvalidSchema)
        for tok in ('PassA', 'PassB', 'KeyA', 'KeyB'):
            self.assertNotIn(tok, str(scrubbed_dq))
        self.assertIn('ftp://[REDACTED]@example.com/file?API_Key=[REDACTED]',
                      str(scrubbed_dq))

        orig_req = requests.Request('GET', base_url).prepare()
        with_req_exc = InvalidSchema(
            "No connection adapters were found for "
            "'ftp://user:PassA,PassB@example.com/file?API_Key=KeyA;KeyB'",
            request=orig_req,
        )
        extracted = download_util_script._extract_exception_urls(with_req_exc)
        self.assertIn(base_url, extracted)
        self.assertIn(
            'ftp://user:PassA,PassB@example.com/file?API_Key=KeyA;KeyB',
            extracted)
        scrubbed_req = download_util_script._redact_request_exception(
            with_req_exc, base_url, safe_base)
        self.assertIs(scrubbed_req.request, orig_req)
        for tok in ('PassA', 'PassB', 'KeyA', 'KeyB'):
            self.assertNotIn(tok, str(scrubbed_req))
        self.assertIn('ftp://[REDACTED]@example.com/file?API_Key=[REDACTED]',
                      str(scrubbed_req))

        # repr() of a URL containing both single and double quotes escapes \'
        # inside single quotes; ensure the full quoted URL is still extracted.
        both_quotes_url = (
            'ftp://user:Pass\'A"B,PassC@example.com/file?API_Key=KeyA,KeyB')
        both_quotes_exc = InvalidSchema(
            f'No connection adapters were found for {both_quotes_url!r}')
        scrubbed_both = download_util_script._redact_request_exception(
            both_quotes_exc, base_url, safe_base)
        for tok in ('Pass', 'KeyA', 'KeyB'):
            self.assertNotIn(tok, str(scrubbed_both))
        self.assertIn('ftp://[REDACTED]@example.com/file?API_Key=[REDACTED]',
                      str(scrubbed_both))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_semicolon_params_match_on_disk_filename(
            self, mock_get, mock_head):
        cases = (
            ('https://example.com/files/report;v=1.csv', ()),
            ('https://example.com/files/report;v=1.csv?API_Key=SemiSecret123',
             ('SemiSecret123',)),
            ('https://example.com/key/PathSemiSecret123/report;v=1.csv',
             ('PathSemiSecret123',)),
            ('https://user:PassSemiSecret123@example.com/files/report;v=1.csv',
             ('user:PassSemiSecret123', 'PassSemiSecret123')),
        )
        for idx, (url, secrets) in enumerate(cases):
            out_dir = os.path.join(self.temp_dir, f'semi_{idx}')
            mock_head_resp = mock.MagicMock()
            mock_head_resp.headers = {}
            mock_head.return_value = mock_head_resp

            mock_get_resp = mock.MagicMock()
            mock_get_resp.iter_content.return_value = [b'col\n1\n']
            mock_get.return_value = mock_get_resp

            with self.subTest(url=url):
                with self.assertLogs('absl', level='INFO') as absl_logs:
                    ok = download_util_script.download_file(url,
                                                            out_dir,
                                                            False,
                                                            tries=1)
                self.assertTrue(ok)
                self.assertEqual(os.listdir(out_dir), ['report.xlsx'])
                joined = '\n'.join(absl_logs.output)
                self.assertIn(os.path.join(out_dir, 'report.xlsx'), joined)
                self.assertNotIn('report;v=1.csv.xlsx', joined)
                for secret in secrets:
                    self.assertNotIn(secret, joined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_semicolon_os_error_no_double_substitution(
            self, mock_get, mock_head):
        url = 'https://example.com/files/report;v=1'
        expected_path = os.path.join(self.temp_dir, 'report.xlsx')

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'col\n1\n']
        mock_get.return_value = mock_get_resp

        with mock.patch('builtins.open',
                        side_effect=PermissionError(
                            f"Permission denied: '{expected_path}'")):
            with self.assertLogs('absl', level='INFO') as absl_logs:
                ok = download_util_script.download_file(url,
                                                        self.temp_dir,
                                                        False,
                                                        tries=1)

        self.assertFalse(ok)
        joined = '\n'.join(absl_logs.output)
        self.assertIn(f"Permission denied: '{expected_path}'", joined)
        self.assertNotIn('report;v=1;v=1.xlsx', joined)
        self.assertNotIn('report;v=1.xlsx', joined)

        # Direct check: single-pass substitution prevents re-replacing inside a
        # replacement that contains raw_basename.
        self.assertEqual(
            download_util_script._redact_local_path_text(
                "Permission denied: '/tmp/report.xlsx' (report.xlsx, report)",
                '/tmp/report.xlsx',
                '/tmp/report;v=1.xlsx',
                'report.xlsx',
                'report;v=1.xlsx',
                'report',
                'report;v=1',
            ),
            "Permission denied: '/tmp/report;v=1.xlsx' "
            '(report;v=1.xlsx, report;v=1)',
        )

    def test_protocol_relative_redacted_userinfo_parsing(self):
        url = '//[REDACTED]@example.com/files/report;v=1.csv?a=1#frag'
        split_parts = download_util_script._split_redacted_url(url)
        self.assertEqual(split_parts.scheme, '')
        self.assertEqual(split_parts.netloc, '[REDACTED]@example.com')
        self.assertEqual(split_parts.path, '/files/report;v=1.csv')
        self.assertEqual(split_parts.query, 'a=1')
        self.assertEqual(split_parts.fragment, 'frag')

        parsed_parts = download_util_script._parse_redacted_url(url)
        self.assertEqual(parsed_parts.scheme, '')
        self.assertEqual(parsed_parts.netloc, '[REDACTED]@example.com')
        self.assertEqual(parsed_parts.path, '/files/report')
        self.assertEqual(parsed_parts.params, 'v=1.csv')
        self.assertEqual(parsed_parts.query, 'a=1')
        self.assertEqual(parsed_parts.fragment, 'frag')

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_invalid_output_folder_raises_value_error(
            self, mock_get, mock_head):
        for bad_folder in ('', '   ', None):
            with self.subTest(output_folder=bad_folder):
                with self.assertRaises(ValueError) as ctx:
                    download_util_script.download_file(
                        'https://example.com/file.csv', bad_folder, False)
                self.assertIn('Invalid output_folder specified',
                              str(ctx.exception))
        mock_head.assert_not_called()
        mock_get.assert_not_called()

        # URL validation still runs first and returns False.
        self.assertFalse(
            download_util_script.download_file('invalid_url', '', False))

        # Invalid IPv6 URLs still return False without leaking query secrets.
        with self.assertLogs('absl', level='ERROR') as absl_logs:
            self.assertFalse(
                download_util_script.download_file(
                    'https://[::1/file.csv?API_Key=SecretIpv6Token',
                    self.temp_dir, False))
        self.assertNotIn('SecretIpv6Token', '\n'.join(absl_logs.output))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_unexpected_error_cleans_up_and_raises_redacted(
            self, mock_get, mock_head):
        url = ('https://example.com/key/PathSecret123'
               '?API_Key=QuerySecret456')
        expected_path = os.path.join(self.temp_dir, 'PathSecret123.xlsx')

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        def _failing_chunks(chunk_size=8192):
            del chunk_size
            yield b'partial-data'
            raise KeyError(f'boom at {url} writing {expected_path}')

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.side_effect = _failing_chunks
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='INFO') as absl_logs:
            with self.assertRaises(RuntimeError) as ctx:
                download_util_script.download_file(url,
                                                   self.temp_dir,
                                                   False,
                                                   tries=1)

        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)
        self.assertFalse(os.path.exists(expected_path))
        combined = str(ctx.exception) + '\n' + '\n'.join(absl_logs.output)
        self.assertNotIn('PathSecret123', combined)
        self.assertNotIn('QuerySecret456', combined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_unexpected_error_cleanup_oserror_redacted(
            self, mock_get, mock_head):
        url = 'https://example.com/key/PathSecret789'
        expected_path = os.path.join(self.temp_dir, 'PathSecret789.xlsx')

        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        def _failing_chunks(chunk_size=8192):
            del chunk_size
            yield b'partial-data'
            raise KeyError('unexpected failure')

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.side_effect = _failing_chunks
        mock_get.return_value = mock_get_resp

        with mock.patch('os.remove',
                        side_effect=PermissionError(
                            f"cannot remove '{expected_path}'")):
            with self.assertLogs('absl', level='WARNING') as absl_logs:
                with self.assertRaises(RuntimeError) as ctx:
                    download_util_script.download_file(url,
                                                       self.temp_dir,
                                                       False,
                                                       tries=1)

        self.assertTrue(os.path.exists(expected_path))
        combined = str(ctx.exception) + '\n' + '\n'.join(absl_logs.output)
        self.assertNotIn('PathSecret789', combined)
        self.assertIn('Failed to delete partially downloaded file',
                      '\n'.join(absl_logs.output))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_non_string_url_returns_false_without_logging_raw(
            self, mock_get, mock_head):
        for bad_url in (None, 123,
                        b'https://example.com/a?API_Key=SecretBytes'):
            with self.subTest(url=type(bad_url).__name__):
                with self.assertLogs('absl', level='INFO') as absl_logs:
                    self.assertFalse(
                        download_util_script.download_file(
                            bad_url, self.temp_dir, False))
                combined = '\n'.join(absl_logs.output)
                self.assertIn('Invalid URL: expected a string', combined)
                self.assertNotIn('SecretBytes', combined)
        mock_head.assert_not_called()
        mock_get.assert_not_called()

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_unzip_invalid_zip_raises_custom_error_and_logs_unzipping_error(
            self, mock_get, mock_head):
        bad_zip_path = os.path.join(self.temp_dir, 'corrupt.zip')
        with open(bad_zip_path, 'wb') as f:
            f.write(b'not-a-zip')
        with self.assertRaises(download_util_script.InvalidZipFileError) as ctx:
            download_util_script.unzip_file(bad_zip_path, self.temp_dir)
        self.assertIsInstance(ctx.exception, ValueError)
        os.remove(bad_zip_path)

        expected_path = os.path.join(self.temp_dir, 'archive.zip')
        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.return_value = [b'not-a-zip']
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='ERROR') as absl_logs:
            self.assertFalse(
                download_util_script.download_file(
                    'https://example.com/archive.zip',
                    self.temp_dir,
                    True,
                    tries=1))
        combined = '\n'.join(absl_logs.output)
        self.assertIn('Unzipping error', combined)
        self.assertNotIn('Value error', combined)
        self.assertNotIn('network/HTTP error', combined)
        self.assertFalse(os.path.exists(expected_path))

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_non_unzip_value_error_logged_as_value_error(
            self, mock_get, mock_head):
        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.side_effect = ValueError('bad payload')
        mock_get.return_value = mock_get_resp

        with self.assertLogs('absl', level='ERROR') as absl_logs:
            self.assertFalse(
                download_util_script.download_file(
                    'https://example.com/data.csv',
                    self.temp_dir,
                    False,
                    tries=1))
        combined = '\n'.join(absl_logs.output)
        self.assertIn('Value error', combined)
        self.assertNotIn('Unzipping error', combined)
        self.assertNotIn('network/HTTP error', combined)

    @mock.patch('requests.head')
    @mock.patch('requests.get')
    def test_download_file_http_error_vs_os_error_log_classification(
            self, mock_get, mock_head):
        mock_head_resp = mock.MagicMock()
        mock_head_resp.headers = {}
        mock_head.return_value = mock_head_resp

        mock_get.side_effect = HTTPError('500 Server Error')
        with self.assertLogs('absl', level='ERROR') as absl_logs:
            self.assertFalse(
                download_util_script.download_file(
                    'https://example.com/data.csv',
                    self.temp_dir,
                    False,
                    tries=1,
                    delay=0))
        http_logs = '\n'.join(absl_logs.output)
        self.assertIn('network/HTTP error', http_logs)
        self.assertNotIn('File system error', http_logs)

        mock_get.side_effect = None
        mock_get_resp = mock.MagicMock()
        mock_get_resp.iter_content.side_effect = PermissionError('denied')
        mock_get.return_value = mock_get_resp
        with self.assertLogs('absl', level='ERROR') as absl_logs:
            self.assertFalse(
                download_util_script.download_file(
                    'https://example.com/data.csv',
                    self.temp_dir,
                    False,
                    tries=1,
                    delay=0))
        os_logs = '\n'.join(absl_logs.output)
        self.assertIn('File system error', os_logs)
        self.assertNotIn('network/HTTP error', os_logs)


if __name__ == '__main__':
    unittest.main()
