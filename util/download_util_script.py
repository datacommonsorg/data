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

from collections.abc import Callable, Iterable, Mapping
import datetime
import logging as stdlib_logging
import os
import re
import sys
from urllib.parse import ParseResult
from urllib.parse import SplitResult
from urllib.parse import urlparse
from urllib.parse import urlsplit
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

_RETRY_LOGGER = stdlib_logging.getLogger('retry.api')

# Matches single- or double-quoted scheme:// URLs in exception messages without
# splitting on commas/semicolons, handling backslash escapes (e.g. from repr()
# when a URL contains both quote types) in linear time.
_QUOTED_URL_RE = re.compile(
    r"'([a-zA-Z][a-zA-Z0-9+.-]{0,31}://(?:\\[^\s]|[^'\\\s])+)'"
    r'|"([a-zA-Z][a-zA-Z0-9+.-]{0,31}://(?:\\[^\s]|[^"\\\s])+)"')

# Trailing token boundary: optional sentence punctuation followed by whitespace,
# closing/quoting delimiters, or end-of-string (so "KeyA,DotB." matches, while
# "KeyA" never splits "KeyA.KeyB", "KeyA,KeyB", or "KeyA;KeyB").
_TOKEN_END_RE = r'(?:[.:!?,;]*(?:[\s"\'<>)\]}]|$))'
_NETLOC_LEADING_RE = r'(?:^|(?<=//)|(?<=[\s"\'<>(\[{=]))'


def _ensure_retry_logger_redacted() -> stdlib_logging.Logger:
    """Attaches SecretRedactingFilter to retry.api's logger idempotently."""
    if not any(
            isinstance(f, redaction.SecretRedactingFilter)
            for f in _RETRY_LOGGER.filters):
        _RETRY_LOGGER.filters.insert(0, redaction.SecretRedactingFilter())
    return _RETRY_LOGGER


def _expand_url_variants(url: str) -> list[str]:
    """Returns url plus requests' requoted and prepared URL variants."""
    variants: list[str] = []
    if not isinstance(url, str) or not url:
        return variants
    variants.append(url)
    try:
        requoted = requests.utils.requote_uri(url)
    except ValueError:
        requoted = None
    if isinstance(requoted, str) and requoted and requoted not in variants:
        variants.append(requoted)
    try:
        prepared = requests.PreparedRequest()
        prepared.prepare_url(url, None)
    except (ValueError, requests.exceptions.RequestException):
        prepared_url = None
    else:
        prepared_url = prepared.url
    if (isinstance(prepared_url, str) and prepared_url and
            prepared_url not in variants):
        variants.append(prepared_url)
    return variants


def _extract_response_urls(response: object,
                           *,
                           include_history: bool = False) -> list[str]:
    """Collects string URLs attached to a requests.Response-like object."""
    urls: list[str] = []
    if response is None:
        return urls
    resp_url = getattr(response, 'url', None)
    if isinstance(resp_url, str) and resp_url:
        urls.append(resp_url)
    resp_req = getattr(response, 'request', None)
    req_url = getattr(resp_req, 'url', None) if resp_req is not None else None
    if isinstance(req_url, str) and req_url:
        urls.append(req_url)
    headers = getattr(response, 'headers', None)
    if isinstance(headers, Mapping):
        location = headers.get('Location')
        if location is None:
            location = headers.get('location')
        if isinstance(location, str) and location:
            urls.append(location)
    if include_history:
        history = getattr(response, 'history', None)
        if isinstance(history, (list, tuple)):
            for hist_resp in history:
                urls.extend(
                    _extract_response_urls(hist_resp, include_history=False))
    return urls


def _extract_exception_urls(exc: BaseException) -> list[str]:
    """Collects string URLs attached to or quoted in an exception."""
    urls: list[str] = []
    request = getattr(exc, 'request', None)
    req_url = getattr(request, 'url', None) if request is not None else None
    if isinstance(req_url, str) and req_url:
        urls.append(req_url)
    response = getattr(exc, 'response', None)
    if response is not None:
        urls.extend(_extract_response_urls(response, include_history=True))
    message = str(exc)
    if '://' in message:
        for match in _QUOTED_URL_RE.finditer(message):
            quoted_url = match.group(1) or match.group(2)
            if quoted_url:
                urls.append(quoted_url)
    return urls


def _parse_url_with_redacted_userinfo(
    url: str,
    parser: Callable[[str], ParseResult | SplitResult],
) -> ParseResult | SplitResult:
    """Calls urlsplit/urlparse, tolerating '[REDACTED]@' on Python 3.13+."""
    try:
        return parser(url)
    except ValueError:
        token = f'{redaction.REDACTED}@'
        if token not in url:
            raise
        if url.startswith('//'):
            auth_start = 2
        else:
            scheme_idx = url.find('://')
            if scheme_idx == -1:
                raise
            auth_start = scheme_idx + 3
        auth_end = len(url)
        for delim in ('/', '?', '#'):
            pos = url.find(delim, auth_start)
            if pos != -1:
                auth_end = min(auth_end, pos)
        authority = url[auth_start:auth_end]
        if token not in authority:
            raise
        placeholder = 'redacted-userinfo'
        while placeholder in authority:
            placeholder += '0'
        patched = (f'{url[:auth_start]}'
                   f'{authority.replace(token, placeholder + "@")}'
                   f'{url[auth_end:]}')
        parts = parser(patched)
        return parts._replace(
            netloc=parts.netloc.replace(f'{placeholder}@', token))


def _split_redacted_url(url: str) -> SplitResult:
    """Calls urlsplit, tolerating '[REDACTED]@' userinfo on Python 3.13+."""
    return _parse_url_with_redacted_userinfo(url, urlsplit)


def _parse_redacted_url(url: str) -> ParseResult:
    """Calls urlparse, tolerating '[REDACTED]@' userinfo on Python 3.13+."""
    return _parse_url_with_redacted_userinfo(url, urlparse)


def _trailing_boundary(structural: str = '') -> str:
    """Returns a lookahead matching structural continuations or token end."""
    if structural:
        return rf'(?=[{re.escape(structural)}]|{_TOKEN_END_RE})'
    return rf'(?={_TOKEN_END_RE})'


def _full_url_boundary(raw_url: str) -> str:
    """Returns the trailing boundary lookahead for a full URL candidate."""
    before_frag, has_hash, frag_text = raw_url.partition('#')
    if has_hash:
        return _trailing_boundary('&' if frag_text else '')
    _, has_qmark, query_text = before_frag.partition('?')
    if has_qmark:
        return _trailing_boundary('&#' if query_text else '#')
    if raw_url.endswith('/'):
        return ''
    return _trailing_boundary('/?#')


def _extract_fragment_params(fragment: str) -> str | None:
    """Returns the '&'-delimited parameter portion of a URL fragment."""
    eq_idx = fragment.find('=')
    if eq_idx == -1:
        return None
    q_idx = fragment.find('?')
    if q_idx != -1 and q_idx < eq_idx:
        return fragment[q_idx + 1:]
    return fragment


def _collect_param_segments(
    raw_params: str,
    safe_params: str,
    dest: dict[str, tuple[str, str]],
    boundary: str,
) -> None:
    """Collects changed '&'-delimited key=value pairs into dest."""
    raw_segs = raw_params.split('&')
    safe_segs = safe_params.split('&')
    if len(raw_segs) != len(safe_segs):
        return
    for raw_seg, safe_seg in zip(raw_segs, safe_segs):
        if (raw_seg and raw_seg != safe_seg and '=' in raw_seg and
                raw_seg not in dest):
            dest[raw_seg] = (safe_seg, boundary)


def _apply_tier_replacements(
    text: str,
    entries: Mapping[str, tuple[str, str]],
    *,
    leading_assertion: str = '',
) -> str:
    """Replaces raw keys in a single longest-first pass with boundaries."""
    if not entries:
        return text
    alternatives = '|'.join(
        f'{re.escape(raw)}{boundary}' for raw, (_, boundary) in sorted(
            entries.items(), key=lambda item: len(item[0]), reverse=True))
    pattern = re.compile(f'{leading_assertion}(?:{alternatives})'
                         if leading_assertion else alternatives)
    return pattern.sub(lambda match: entries[match.group(0)][0], text)


def _redact_url_text(
        text: str,
        url: str,
        safe_url: str,
        extra_urls: Iterable[str] = (),
) -> str:
    """Scrubs raw/normalized/extra URLs (when redacted) and other secrets."""
    candidates: dict[str, str] = {}
    all_raw = ([url, *extra_urls]
               if isinstance(url, str) and url else list(extra_urls))
    for raw in all_raw:
        for variant in _expand_url_variants(raw):
            if variant in candidates:
                continue
            redacted = (safe_url
                        if variant == url else redaction.redact_url(variant))
            if isinstance(redacted, str) and redacted != variant:
                candidates[variant] = redacted

    full_urls: dict[str, tuple[str, str]] = {}
    targets: dict[str, tuple[str, str]] = {}
    queries: dict[str, tuple[str, str]] = {}
    query_segs: dict[str, tuple[str, str]] = {}
    fragments: dict[str, tuple[str, str]] = {}
    fragment_segs: dict[str, tuple[str, str]] = {}
    netlocs: dict[str, tuple[str, str]] = {}
    paths: dict[str, tuple[str, str]] = {}

    query_boundary = _trailing_boundary('&#')
    fragment_boundary = _trailing_boundary('&')
    path_boundary = _trailing_boundary('/?#')

    for raw_candidate, safe_candidate in candidates.items():
        if raw_candidate not in full_urls:
            full_urls[raw_candidate] = (safe_candidate,
                                        _full_url_boundary(raw_candidate))
        try:
            raw_parts = urlsplit(raw_candidate)
            safe_parts = _split_redacted_url(safe_candidate)
        except ValueError:
            continue
        if raw_parts.path and raw_parts.query:
            raw_target = f'{raw_parts.path}?{raw_parts.query}'
            safe_target = (f'{safe_parts.path}?{safe_parts.query}'
                           if safe_parts.query else safe_parts.path)
            if raw_target != safe_target and raw_target not in targets:
                targets[raw_target] = (safe_target, query_boundary)
        if raw_parts.query and raw_parts.query != safe_parts.query:
            raw_query = f'?{raw_parts.query}'
            if raw_query not in queries:
                queries[raw_query] = (f'?{safe_parts.query}', query_boundary)
            _collect_param_segments(raw_parts.query, safe_parts.query,
                                    query_segs, query_boundary)
        if raw_parts.fragment and raw_parts.fragment != safe_parts.fragment:
            raw_fragment = f'#{raw_parts.fragment}'
            if raw_fragment not in fragments:
                fragments[raw_fragment] = (f'#{safe_parts.fragment}',
                                           fragment_boundary)
            raw_frag_params = _extract_fragment_params(raw_parts.fragment)
            safe_frag_params = _extract_fragment_params(safe_parts.fragment)
            if raw_frag_params and safe_frag_params:
                _collect_param_segments(raw_frag_params, safe_frag_params,
                                        fragment_segs, fragment_boundary)
        if (raw_parts.netloc and raw_parts.netloc != safe_parts.netloc and
                '@' in raw_parts.netloc and raw_parts.netloc not in netlocs):
            netlocs[raw_parts.netloc] = (safe_parts.netloc, path_boundary)
        if (raw_parts.path and raw_parts.path != safe_parts.path and
                raw_parts.path not in paths):
            boundary = '' if raw_parts.path.endswith('/') else path_boundary
            paths[raw_parts.path] = (safe_parts.path, boundary)

    scrubbed = text
    for tier, leading_assertion in (
        (full_urls, ''),
        (targets, ''),
        (queries, ''),
        (query_segs, r'(?<=[?&])'),
        (fragments, ''),
        (fragment_segs, r'(?<=[#&?])'),
        (netlocs, _NETLOC_LEADING_RE),
        (paths, ''),
    ):
        scrubbed = _apply_tier_replacements(scrubbed,
                                            tier,
                                            leading_assertion=leading_assertion)
    return redaction.redact_text(scrubbed)


def _redact_exception_text(
        exc: BaseException,
        url: str,
        safe_url: str,
        extra_urls: Iterable[str] = (),
) -> str:
    """Formats str(exc) with base, extra, and exception URLs redacted."""
    combined_urls = [*extra_urls, *_extract_exception_urls(exc)]
    return _redact_url_text(str(exc), url, safe_url, extra_urls=combined_urls)


def _redact_request_exception(
        exc: requests.exceptions.RequestException,
        url: str,
        safe_url: str,
        extra_urls: Iterable[str] = (),
) -> requests.exceptions.RequestException:
    """Returns exc with a redacted message, preserving type/response/request."""
    raw_msg = str(exc)
    safe_msg = _redact_exception_text(exc, url, safe_url, extra_urls=extra_urls)
    if safe_msg == raw_msg:
        return exc
    response = getattr(exc, 'response', None)
    request = getattr(exc, 'request', None)
    try:
        return type(exc)(safe_msg, response=response, request=request)
    except TypeError:
        return requests.exceptions.RequestException(safe_msg,
                                                    response=response,
                                                    request=request)


def _redact_local_path_text(
    text: str,
    file_path: str | None,
    safe_file_path: str | None,
    file_name: str | None,
    safe_file_name: str | None,
    raw_basename: str | None,
    safe_basename: str | None,
) -> str:
    """Replaces secret-bearing inferred filename segments in logged text."""
    replacements: dict[str, tuple[str, str]] = {}
    for raw, safe in (
        (file_path, safe_file_path),
        (file_name, safe_file_name),
        (raw_basename, safe_basename),
    ):
        if raw and safe and raw != safe and raw not in replacements:
            replacements[raw] = (safe, '')
    return _apply_tier_replacements(text, replacements)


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
                'Invalid header format: expected "Name: Value" (missing ":").')
        name, value = item.split(':', 1)
        name = name.strip()
        if not name:
            raise ValueError(
                'Invalid header format: header name cannot be empty.')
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
                       requests.exceptions.HTTPError),
           logger=_ensure_retry_logger_redacted())
    def _perform_request(url: str,
                         headers: dict,
                         method: str = 'GET') -> requests.Response:
        safe_url = redaction.redact_url(url)
        logging.info(f"Attempting {method} request to: {safe_url}")
        req_lib = session if session is not None else requests
        response = None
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
        except requests.exceptions.RequestException as exc:
            redacted_exc = _redact_request_exception(
                exc,
                url,
                safe_url,
                extra_urls=_extract_response_urls(response,
                                                  include_history=True),
            )
            if redacted_exc is exc:
                raise
            # Suppress original exception context so tracebacks cannot emit
            # raw URL credentials.
            raise redacted_exc from None

    return _perform_request(url, headers)


class InvalidZipFileError(ValueError):
    """Raised when a file is not a valid zip file."""


def unzip_file(file_path: str,
               output_folder: str,
               display_path: str | None = None) -> None:
    """
    Unzips a zip file to the specified output_folder.

    Args:
        file_path: The path to the zip file.
        output_folder: The folder where the contents will be extracted.
        display_path: Optional redacted path label for logs and error messages.
    """
    safe_path = (display_path if display_path is not None else
                 redaction.redact_text(file_path))
    safe_output = redaction.redact_text(output_folder)

    def _safe_err(err: Exception) -> str:
        msg = str(err)
        if safe_path != file_path:
            msg = msg.replace(file_path, safe_path)
        return redaction.redact_text(msg)

    try:
        with zipfile.ZipFile(file_path, 'r') as zip_ref:
            zip_ref.extractall(output_folder)
        logging.info(f"File unzipped to: {safe_output}")

    except zipfile.BadZipFile as e:
        logging.error(
            f"Error unzipping file '{safe_path}': Not a valid zip file or corrupted. Error: {_safe_err(e)}"
        )
        # Re-raising as InvalidZipFileError (a ValueError subclass) lets callers
        # distinguish unzipping failures from other ValueErrors without string
        # matching, while remaining compatible with `except ValueError`.
        raise InvalidZipFileError(f"Invalid Zip File: {safe_path}") from (
            None if safe_path != file_path else e)
    except OSError as e:
        logging.error(
            f"OS error during unzipping file '{safe_path}': {_safe_err(e)}")
        raise  # Re-raise original OSError to propagate
    except Exception as e:
        logging.error(
            f"An unexpected error occurred while unzipping file '{safe_path}': {_safe_err(e)}"
        )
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
        bool: True if the download (and optional unzip) was successful, False on
            invalid URLs or handled request, unzip, and OS errors.

    Raises:
        ValueError: If output_folder is not a non-empty string.
        RuntimeError: If an unexpected error occurs during download or
            processing.
    """
    if not isinstance(url, str):
        logging.error(
            f"Invalid URL: expected a string, got {type(url).__name__}.")
        return False
    safe_url = redaction.redact_url(url)
    logging.info(f"Attempting to download from: {safe_url}")
    file_path = None  # Initialize file_path for cleanup in except block
    safe_file_path = None
    file_name = None
    safe_file_name = None
    raw_basename = None
    safe_basename = None
    seen_urls: list[str] = []

    # --- URL scheme validation: Crucial for handling MissingSchema error ---
    try:
        parsed_url = urlparse(url)
    except ValueError as e:
        safe_error = _redact_exception_text(e, url, safe_url)
        logging.error(f"Invalid URL format for '{safe_url}': {safe_error}")
        return False
    if not parsed_url.scheme or not parsed_url.netloc:
        logging.error(f"Invalid URL format or missing scheme for '{safe_url}'. "
                      "Please ensure URL starts with 'http://' or 'https://'.")
        return False
    # --- End URL scheme validation ---

    # --- Output folder validation: Ensure it's not an empty string ---
    if not isinstance(output_folder, str) or not output_folder.strip():
        raise ValueError(
            f"Invalid output_folder specified: '{redaction.redact_text(str(output_folder))}'. "
            "Output path cannot be empty or consist only of whitespace.")
    # --- End Output folder validation ---

    try:

        safe_parsed_url = (parsed_url if safe_url == url else
                           _parse_redacted_url(safe_url))
        raw_basename = os.path.basename(parsed_url.path)
        safe_basename = os.path.basename(safe_parsed_url.path)
        file_name = raw_basename
        safe_file_name = safe_basename
        server_last_modified_timestamp = None

        # Perform a HEAD request to get headers (Content-Type, Last-Modified)
        req_lib = session if session is not None else requests
        temp_head_response = None
        try:
            temp_head_response = req_lib.head(url,
                                              headers=headers,
                                              allow_redirects=True,
                                              timeout=10)
            seen_urls.extend(
                _extract_response_urls(temp_head_response,
                                       include_history=True))
            temp_head_response.raise_for_status()
            last_modified_header = temp_head_response.headers.get(
                'Last-Modified')
        except requests.exceptions.RequestException as e:
            seen_urls.extend(
                _extract_response_urls(temp_head_response,
                                       include_history=True))
            logging.warning(
                f"Direct HEAD request failed for '{safe_url}' (cannot get Last-Modified): {_redact_exception_text(e, url, safe_url, extra_urls=seen_urls)}"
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
                    f"Could not parse Last-Modified header from '{safe_url}': '{last_modified_header}'"
                )

        # --- Filename inference logic ---
        if not file_name:
            default_file_name = "downloaded_file"
            logging.warning(
                f"Unable to infer filename from URL '{safe_url}'. Using a default name: '{default_file_name}'."
            )
            file_name = default_file_name
            safe_file_name = default_file_name
        else:
            if '.' not in file_name and not unzip:
                file_name = file_name + '.xlsx'
                safe_file_name = safe_file_name + '.xlsx'
                logging.info(
                    f"Appended '.xlsx' extension. Final inferred filename: {safe_file_name}"
                )

        safe_output_folder = redaction.redact_text(output_folder)
        file_path = os.path.join(output_folder, file_name)
        safe_file_path = os.path.join(safe_output_folder, safe_file_name)

        # Ensure output folder exists
        os.makedirs(output_folder, exist_ok=True)
        logging.info(f"Output folder '{safe_output_folder}' ensured to exist.")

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
                        unzip_file(file_path,
                                   output_folder,
                                   display_path=safe_file_path)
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
                    unzip_file(file_path,
                               output_folder,
                               display_path=safe_file_path)
                    logging.info("Existing zip file successfully unzipped.")
                return True  # Treat as up-to-date if no server timestamp for comparison

        # --- Proceed with download if file doesn't exist or is stale ---
        response = _retry_method(url,
                                 headers,
                                 tries,
                                 delay,
                                 backoff,
                                 session=session)
        seen_urls.extend(_extract_response_urls(response, include_history=True))

        with open(file_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        logging.info(
            f"File successfully downloaded to: {safe_file_path} and the url is '{safe_url}'"
        )

        if unzip and (file_name.endswith('.zip') or
                      file_name.endswith('.ashx')):
            # Call unzip_file. Its internal exception handling will propagate.
            unzip_file(file_path, output_folder, display_path=safe_file_path)
            logging.info("Downloaded zip file successfully unzipped.")

        logging.info(
            f"Download and processing for {safe_url} completed successfully.")
        return True

    # --- Catch specific exceptions related to requests, unzipping, or OS errors ---
    # We also catch ValueError, including InvalidZipFileError from unzip_file.
    except (requests.exceptions.RequestException, ValueError, OSError) as e:
        safe_error = _redact_local_path_text(
            _redact_exception_text(e, url, safe_url, extra_urls=seen_urls),
            file_path,
            safe_file_path,
            file_name,
            safe_file_name,
            raw_basename,
            safe_basename,
        )
        # Check InvalidZipFileError directly instead of matching error text, and
        # check RequestException before OSError because RequestException
        # subclasses OSError.
        if isinstance(e, InvalidZipFileError):
            logging.error(
                f"Processing failed: Unzipping error for '{safe_file_path}'. Error: {safe_error}"
            )
        elif isinstance(e, requests.exceptions.RequestException):
            logging.error(
                f"Download failed for '{safe_url}' due to network/HTTP error: {safe_error}"
            )
        elif isinstance(e, OSError):
            logging.error(
                f"Processing failed: File system error for '{safe_url}'. Error: {safe_error}"
            )
        else:
            logging.error(
                f"Processing failed: Value error for '{safe_url}'. Error: {safe_error}"
            )

        # Clean up partially downloaded/corrupted file if an error occurred during download or processing
        if file_path and os.path.exists(file_path):
            logging.info(
                f"Deleting partially downloaded or corrupted file: '{safe_file_path}'."
            )
            os.remove(file_path)
        return False

    # --- Catch any other unexpected Python errors ---
    except Exception as e:
        safe_error = _redact_local_path_text(
            _redact_exception_text(e, url, safe_url, extra_urls=seen_urls),
            file_path,
            safe_file_path,
            file_name,
            safe_file_name,
            raw_basename,
            safe_basename,
        )
        error_msg = (
            f"An unexpected error occurred for URL '{safe_url}': {safe_error}")
        logging.error(error_msg)
        if file_path and os.path.exists(file_path):
            logging.info(
                f"Deleting partially downloaded or corrupted file: '{safe_file_path}'."
            )
            try:
                os.remove(file_path)
            except OSError as cleanup_err:
                safe_cleanup_err = _redact_local_path_text(
                    _redact_exception_text(cleanup_err,
                                           url,
                                           safe_url,
                                           extra_urls=seen_urls),
                    file_path,
                    safe_file_path,
                    file_name,
                    safe_file_name,
                    raw_basename,
                    safe_basename,
                )
                logging.warning(
                    f"Failed to delete partially downloaded file '{safe_file_path}': {safe_cleanup_err}"
                )
        # Suppress original exception context so tracebacks cannot emit raw
        # URL credentials or path-embedded secrets.
        raise RuntimeError(error_msg) from None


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
        logging.fatal("--download_url is required. Exiting.")
        sys.exit(1)

    try:
        headers = _parse_headers(FLAGS.header)
    except ValueError as e:
        logging.error(f"Invalid --header flag: {redaction.redact_text(str(e))}")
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
