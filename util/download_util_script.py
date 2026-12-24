# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 20 ('License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#           https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# How to run the script to download the files:
# python3 download_util_script.py --download_url="<url>" --unzip=<True if files have to be unzipped.>

import datetime
import logging as stdlib_logging
import os
import sys
from urllib.parse import urlparse
import zipfile

from absl import app
from absl import flags
from absl import logging
import requests
from retry import retry

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
if _MODULE_DIR not in sys.path:
    sys.path.append(_MODULE_DIR)

if __package__:
    from . import redaction
else:
    import redaction

FLAGS = flags.FLAGS

# The retry library logs each failed attempt's exception on its own logger.
stdlib_logging.getLogger('retry.api').addFilter(
    redaction.SecretRedactingFilter())


class InvalidZipFileError(ValueError):
    """Raised when a file is not a valid zip file."""


def _redact_request_exception(
    exc: requests.exceptions.RequestException
) -> requests.exceptions.RequestException:
    """Returns exc with a redacted message, keeping type, response, request."""
    message = redaction.redact_text(str(exc))
    if message == str(exc):
        return exc
    try:
        return type(exc)(message, response=exc.response, request=exc.request)
    except TypeError:  # Subclass with a different constructor signature.
        return requests.exceptions.RequestException(message,
                                                    response=exc.response,
                                                    request=exc.request)


def _format_error(exc: Exception, file_path: str | None,
                  safe_path: str | None) -> str:
    """Returns the redacted error text, showing file_path as safe_path."""
    message = str(exc)
    if file_path and safe_path:
        message = message.replace(file_path, safe_path)
    return redaction.redact_text(message)


def _remove_partial_file(file_path: str | None, safe_path: str | None) -> None:
    """Deletes a partial or corrupted download, logging any failure to do so."""
    if not file_path or not os.path.exists(file_path):
        return
    logging.info(
        f"Deleting partially downloaded or corrupted file: '{safe_path}'.")
    try:
        os.remove(file_path)
    except OSError as e:
        logging.warning(f"Failed to delete '{safe_path}': "
                        f"{_format_error(e, file_path, safe_path)}")


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string('download_url', None, 'URL of the file to download')
    flags.DEFINE_string('output_folder', None,
                        'Folder to save the downloaded file')
    flags.DEFINE_bool('unzip', False,
                      'Unzip the downloaded file if it is a zip file')
    flags.DEFINE_integer('retry_tries', 3,
                         'Number of times to retry a download.')
    flags.DEFINE_integer('retry_delay', 5,
                         'Initial delay in seconds between retries.')
    flags.DEFINE_integer(
        'retry_backoff', 2,
        'Backoff factor for retry delay (e.g., 2 means delay doubles each time).'
    )
    flags.DEFINE_multi_string(
        'header', [],
        'HTTP header in "Name: Value" format. Can be repeated. Do not pass secrets.'
    )


def _parse_headers(raw_headers: list[str]) -> dict[str, str] | None:
    """Parses 'Name: Value' header strings into a dict, or None if empty."""
    if not raw_headers:
        return None
    headers: dict[str, str] = {}
    for item in raw_headers:
        if ':' not in item:
            raise ValueError(
                'Invalid header: expected "Name: Value" (missing ":").')
        name, value = item.split(':', 1)
        name = name.strip()
        if not name:
            raise ValueError('Invalid header: header name cannot be empty.')
        headers[name] = value.strip()
    return headers


def _retry_method(url: str,
                  headers: dict,
                  tries: int,
                  delay: int,
                  backoff: int,
                  session: requests.Session = None) -> requests.Response:
    """
    Attempts to make a GET request to a URL with retries.

    Args:
        url: The URL to request.
        headers: Optional dictionary of HTTP headers to send with the request.
        tries: Number of times to retry.
        delay: Initial delay between retries.
        backoff: Backoff factor for retry delay.
        session: Optional persistent requests.Session to reuse connections.

    Returns:
        A requests.Response object if the request is successful.

    Raises:
        requests.exceptions.RequestException: If the request fails after all retries.
    """

    @retry(tries=tries,
           delay=delay,
           backoff=backoff,
           exceptions=(requests.exceptions.ConnectionError,
                       requests.exceptions.Timeout,
                       requests.exceptions.HTTPError))
    def _perform_request(url: str,
                         headers: dict,
                         method: str = 'GET') -> requests.Response:
        logging.info(
            f"Attempting {method} request to: {redaction.redact_url(url)}")
        req_lib = session if session is not None else requests
        try:
            if method == 'HEAD':
                response = req_lib.head(url,
                                        headers=headers,
                                        allow_redirects=True,
                                        timeout=10)
            else:  # Default to GET
                response = req_lib.get(url,
                                       headers=headers,
                                       stream=True,
                                       timeout=30)
            response.raise_for_status(
            )  # Raise HTTPError for bad responses (4xx or 5xx)
            return response
        except requests.exceptions.RequestException as e:
            # `from None` keeps the raw URL out of chained tracebacks.
            raise _redact_request_exception(e) from None

    return _perform_request(url, headers)


def unzip_file(file_path: str,
               output_folder: str,
               display_path: str | None = None) -> None:
    """
    Unzips a zip file to the specified output_folder.

    Args:
        file_path: The path to the zip file.
        output_folder: The folder where the contents will be extracted.
        display_path: Redacted file_path to show in logs and errors, if needed.

    Raises:
        InvalidZipFileError: If file_path is not a valid zip file.
    """
    safe_path = display_path or file_path
    try:
        with zipfile.ZipFile(file_path, 'r') as zip_ref:
            zip_ref.extractall(output_folder)
        logging.info(f"File unzipped to: {output_folder}")

    except zipfile.BadZipFile as e:
        logging.error(
            f"Error unzipping file '{safe_path}': Not a valid zip file or corrupted. "
            f"Error: {_format_error(e, file_path, safe_path)}")
        # Drop the original error when file_path is redacted, so an uncaught
        # traceback cannot show it.
        raise InvalidZipFileError(f"Invalid Zip File: {safe_path}") from (
            None if safe_path != file_path else e)
    except OSError as e:
        logging.error(f"OS error during unzipping file '{safe_path}': "
                      f"{_format_error(e, file_path, safe_path)}")
        raise  # Re-raise original OSError to propagate
    except Exception as e:
        logging.error(
            f"An unexpected error occurred while unzipping file '{safe_path}': "
            f"{_format_error(e, file_path, safe_path)}")
        raise  # Re-raise any other unexpected exception


def download_file(url: str,
                  output_folder: str,
                  unzip: bool,
                  headers: dict = None,
                  tries: int = 3,
                  delay: int = 5,
                  backoff: int = 2,
                  session: requests.Session = None) -> bool:
    """
    Downloads file from the URL and saves it to a specified folder.
    The function returns True on success, False on failure.
    Includes logic to check file timestamp against server's Last-Modified header,
    re-downloading only if the local file is stale.

    Args:
        url: URL of the file to download.
        output_folder: The local folder to save the downloaded files.
        unzip: If True, attempts to unzip the downloaded file if it's a zip file.
        headers: Optional dictionary of HTTP headers to send with the request.
        tries: Number of retry attempts.
        delay: Initial delay for retries.
        backoff: Backoff factor for retries.
        session: Optional persistent requests.Session to reuse connections.

    Returns:
        bool: True if the download (and optional unzip) was successful, False
            for an invalid URL or a request, unzip, or file system error.

    Raises:
        ValueError: If output_folder is not a non-empty string.
        RuntimeError: If an unexpected error occurs.
    """
    if not isinstance(url, str):
        logging.error(
            f"Invalid URL: expected a string, got {type(url).__name__}.")
        return False
    safe_url = redaction.redact_url(url)
    logging.info(f"Attempting to download from: {safe_url}")

    # --- URL scheme validation: Crucial for handling MissingSchema error ---
    try:
        parsed_url = urlparse(url)
    except ValueError:  # For example, a malformed IPv6 host.
        parsed_url = None
    if not parsed_url or not parsed_url.scheme or not parsed_url.netloc:
        logging.error(f"Invalid URL format or missing scheme for '{safe_url}'. "
                      "Please ensure URL starts with 'http://' or 'https://'.")
        return False
    # --- End URL scheme validation ---

    # --- Output folder validation: Ensure it's not an empty string ---
    if not isinstance(output_folder, str) or not output_folder.strip():
        raise ValueError(
            f"Invalid output_folder specified: {output_folder!r}. "
            "Output path cannot be empty or consist only of whitespace.")
    # --- End Output folder validation ---

    file_path = None  # Initialize file_path for cleanup in except block
    safe_file_path = None  # file_path as shown in logs

    try:
        file_name = os.path.basename(parsed_url.path)
        # The last path segment can be a credential, as in '/key/<value>'. Keep
        # a single leading '/' so redact_url() does not read '//' as a host.
        safe_file_name = os.path.basename(
            redaction.redact_url('/' + parsed_url.path.lstrip('/')))
        server_last_modified_timestamp = None

        # Perform a HEAD request to get headers (Content-Type, Last-Modified)
        req_lib = session if session is not None else requests
        try:
            temp_head_response = req_lib.head(url,
                                              headers=headers,
                                              allow_redirects=True,
                                              timeout=10)
            temp_head_response.raise_for_status()
            last_modified_header = temp_head_response.headers.get(
                'Last-Modified')
        except requests.exceptions.RequestException as e:
            logging.warning(
                f"Direct HEAD request failed for '{safe_url}' (cannot get Last-Modified): {redaction.redact_text(str(e))}"
            )
            last_modified_header = None

        if last_modified_header:
            try:
                server_last_modified_timestamp = datetime.datetime.strptime(
                    last_modified_header,
                    '%a, %d %b %Y %H:%M:%S %Z').timestamp()
                logging.debug(
                    f"Server Last-Modified: {last_modified_header} (Unix: {server_last_modified_timestamp})"
                )
            except ValueError:
                logging.warning(
                    f"Could not parse Last-Modified header from '{safe_url}': '{redaction.redact_text(last_modified_header)}'"
                )

        # --- Filename inference logic ---
        if not file_name:
            default_file_name = "downloaded_file"
            logging.warning(
                f"Unable to infer filename from URL '{safe_url}'. Using a default name: '{default_file_name}'."
            )
            file_name = safe_file_name = default_file_name
        else:
            if '.' not in file_name and not unzip:
                file_name = file_name + '.xlsx'
                safe_file_name = safe_file_name + '.xlsx'
                logging.info(
                    f"Appended '.xlsx' extension. Final inferred filename: {safe_file_name}"
                )

        file_path = os.path.join(output_folder, file_name)
        safe_file_path = os.path.join(output_folder, safe_file_name)

        # Ensure output folder exists
        os.makedirs(output_folder, exist_ok=True)
        logging.info(f"Output folder '{output_folder}' ensured to exist.")

        # --- File Staleness Check ---
        if os.path.exists(file_path):
            local_file_timestamp = os.path.getmtime(file_path)
            logging.info(
                f"File already exists at {safe_file_path}.URL is {safe_url} .Local last modified: {datetime.datetime.fromtimestamp(local_file_timestamp)}"
            )

            if server_last_modified_timestamp:
                if local_file_timestamp >= server_last_modified_timestamp - 1:
                    logging.info(
                        "Local file is up-to-date (or newer) compared to server. Skipping download."
                    )
                    if unzip and (file_name.endswith('.zip') or
                                  file_name.endswith('.ashx')):
                        # Call unzip_file. Its internal exception handling will propagate.
                        unzip_file(file_path, output_folder, safe_file_path)
                        logging.info(
                            f"Existing zip file '{safe_file_path}' from URL '{safe_url}' successfully unzipped."
                        )
                    return True  # File is up-to-date, no download needed
                else:
                    logging.info(
                        f"Local file is older than server's version. Re-downloading '{safe_file_name}'."
                    )
            else:
                logging.warning(
                    f"Server did not provide 'Last-Modified' header for '{safe_url}'. Cannot check staleness. "
                    "Skipping download of existing file without clear reason.")
                if unzip and (file_name.endswith('.zip') or
                              file_name.endswith('.ashx')):
                    # Call unzip_file. Its internal exception handling will propagate.
                    unzip_file(file_path, output_folder, safe_file_path)
                    logging.info("Existing zip file successfully unzipped.")
                return True  # Treat as up-to-date if no server timestamp for comparison

        # --- Proceed with download if file doesn't exist or is stale ---
        response = _retry_method(url,
                                 headers,
                                 tries,
                                 delay,
                                 backoff,
                                 session=session)

        with open(file_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        logging.info(
            f"File successfully downloaded to: {safe_file_path} and the url is '{safe_url}'"
        )

        if unzip and (file_name.endswith('.zip') or
                      file_name.endswith('.ashx')):
            # Call unzip_file. Its internal exception handling will propagate.
            unzip_file(file_path, output_folder, safe_file_path)
            logging.info("Downloaded zip file successfully unzipped.")

        logging.info(
            f"Download and processing for {safe_url} completed successfully.")
        return True

    # --- Catch specific exceptions related to requests, unzipping, or OS errors ---
    except (requests.exceptions.RequestException, ValueError, OSError) as e:
        error = _format_error(e, file_path, safe_file_path)
        if isinstance(e, InvalidZipFileError):
            logging.error(
                f"Processing failed: Unzipping error for '{safe_file_path}'. Error: {error}"
            )
        # RequestException subclasses OSError, so it has to be checked first.
        elif isinstance(e, requests.exceptions.RequestException):
            logging.error(
                f"Download failed for '{safe_url}' due to network/HTTP error: {error}"
            )
        elif isinstance(e, OSError):
            logging.error(
                f"Processing failed: File system error for '{safe_url}'. Error: {error}"
            )
        else:
            logging.error(
                f"Processing failed: Value error for '{safe_url}'. Error: {error}"
            )
        _remove_partial_file(file_path, safe_file_path)
        return False

    # --- Catch any other unexpected Python errors ---
    except Exception as e:
        error = (f"An unexpected error occurred for URL '{safe_url}': "
                 f"{_format_error(e, file_path, safe_file_path)}")
        logging.error(error)
        _remove_partial_file(file_path, safe_file_path)
        # `from None` keeps the raw URL out of chained tracebacks.
        raise RuntimeError(error) from None


def main(_):
    logging.set_verbosity(logging.INFO)
    logging.info("Script execution started...")
    url = FLAGS.download_url
    output_folder = FLAGS.output_folder
    unzip = FLAGS.unzip
    retry_tries = FLAGS.retry_tries
    retry_delay = FLAGS.retry_delay
    retry_backoff = FLAGS.retry_backoff

    if not url:
        logging.error("--download_url is required. Exiting.")
        sys.exit(1)

    try:
        headers = _parse_headers(FLAGS.header)
    except ValueError as e:
        logging.error(f"Invalid --header flag: {e}")
        sys.exit(1)

    if not download_file(url, output_folder, unzip, headers, retry_tries,
                         retry_delay, retry_backoff):
        logging.error(
            "File download or processing failed. Check logs for details.")
        sys.exit(1)
    else:
        logging.info("Script processing completed successfully.")


if __name__ == '__main__':
    _define_flags()
    flags.mark_flag_as_required('download_url')

    flags.mark_flag_as_required('output_folder')

    app.run(main)
