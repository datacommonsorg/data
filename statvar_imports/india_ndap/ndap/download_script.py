# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads India Life Expectancy data (NDAP dataset 7375) from NDAP API."""

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

from absl import app
from absl import flags
from absl import logging
import numpy as np
import pandas as pd
import requests

_SCRIPT_PATH = os.path.dirname(os.path.abspath(__file__))
_UTIL_DIR = os.path.abspath(os.path.join(_SCRIPT_PATH, '../../../util'))
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

import log_util
import redaction

_FLAGS = flags.FLAGS

_DEFAULT_NDAP_BASE_URL = 'https://loadqa.ndapapi.com/v1/openapi'
_DEFAULT_IND = 'I7375_5'
_DEFAULT_DIM = 'Country,StateName,StateCode,Year,D7375_3,D7375_4'
_DEFAULT_OUTPUT_DIR = 'input_files'
_DEFAULT_SECRET_PROJECT = 'datcom-import-automation-prod'
# NDAP issues dataset-scoped API keys; dataset 7375 requires its own secret.
_DEFAULT_SECRET_NAME = 'ndap-api-key-7375'

_API_KEY_ENV_VAR = 'NDAP_API_KEY'
_SECRET_RESOURCE_ENV_VAR = 'NDAP_API_KEY_SECRET_RESOURCE'
_PROJECT_ID_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]*\Z')
_SECRET_NAME_PATTERN = re.compile(r'^[A-Za-z0-9_-]+\Z')
_SECRET_RESOURCE_PATTERN = re.compile(r'^projects/[A-Za-z0-9][A-Za-z0-9._:-]*/'
                                      r'secrets/[A-Za-z0-9_-]+/'
                                      r'versions/[A-Za-z0-9_-]+\Z')
_PROJECT_ENV_VARS = (
    'GCP_PROJECT_ID',
    'GOOGLE_CLOUD_PROJECT',
    'PROJECT_ID',
)

_DEFAULT_RETRY_TRIES = 3
_DEFAULT_RETRY_DELAY_SECONDS = 5.0
_DEFAULT_RETRY_BACKOFF = 2.0
_DEFAULT_REQUEST_TIMEOUT_SECONDS = 30
_SECRET_MANAGER_TIMEOUT_SECONDS = 10.0

_NON_RETRYABLE_REQUEST_EXCEPTIONS = (
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidSchema,
    requests.exceptions.InvalidURL,
    requests.exceptions.InvalidHeader,
)

_OUTPUT_FILENAME = 'India_LifeExpectancy_input.csv'
_OUTPUT_COLUMNS = [
    'Country',
    'State/UT',
    'Year',
    'Time period',
    'OBS_Year',
    'Gender',
    'Life expectancy in years',
]


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'ndap_base_url',
        _DEFAULT_NDAP_BASE_URL,
        'NDAP OpenAPI base URL (without API_Key or pagination query params).',
    )
    flags.DEFINE_string(
        'ndap_ind',
        _DEFAULT_IND,
        'NDAP indicator parameter for dataset 7375.',
    )
    flags.DEFINE_string(
        'ndap_dim',
        _DEFAULT_DIM,
        'Comma-separated NDAP dimension parameter for dataset 7375.',
    )
    flags.DEFINE_string(
        'output_dir',
        _DEFAULT_OUTPUT_DIR,
        'Directory where India_LifeExpectancy_input.csv is written. '
        'Relative paths are resolved from the script directory.',
    )
    flags.DEFINE_string(
        'gcp_project_id',
        '',
        'GCP project ID hosting the NDAP API key secret. When unset, checks '
        'GCP_PROJECT_ID, GOOGLE_CLOUD_PROJECT, PROJECT_ID, ADC default '
        'project, and finally datcom-import-automation-prod.',
    )
    flags.DEFINE_string(
        'ndap_api_key_secret_name',
        _DEFAULT_SECRET_NAME,
        'Secret Manager secret name holding the NDAP dataset 7375 API key.',
    )
    flags.DEFINE_string(
        'ndap_api_key_secret_resource',
        '',
        'Optional full Secret Manager version resource name '
        '(projects/<project>/secrets/<secret>/versions/<version>). '
        'Overrides --gcp_project_id and --ndap_api_key_secret_name.',
    )


def _resolve_gcp_project_id(gcp_project_id: str = '') -> str:
    """Resolves the GCP project ID hosting the Secret Manager secret."""
    if gcp_project_id and gcp_project_id.strip():
        return gcp_project_id.strip()

    for env_var in _PROJECT_ENV_VARS:
        value = os.environ.get(env_var, '').strip()
        if value:
            return value

    try:
        import google.auth  # pylint: disable=import-outside-toplevel
        from google.auth import exceptions as auth_exceptions  # pylint: disable=import-outside-toplevel
    except ImportError:
        return _DEFAULT_SECRET_PROJECT

    try:
        _, project = google.auth.default()
        if project and str(project).strip():
            return str(project).strip()
    except (ImportError, auth_exceptions.GoogleAuthError, OSError):
        pass

    return _DEFAULT_SECRET_PROJECT


def _get_ndap_api_key(
    gcp_project_id: str = '',
    secret_name: str = _DEFAULT_SECRET_NAME,
    secret_resource: str = '',
) -> str:
    """Loads the NDAP API key from NDAP_API_KEY or GCP Secret Manager.

    NDAP_API_KEY is intended for local CLI execution only; do not pass it via
    ExecutorConfig.user_script_env.
    """
    api_key = os.environ.get(_API_KEY_ENV_VAR, '').strip()
    if not api_key:
        resource = (secret_resource or '').strip()
        if not resource:
            resource = os.environ.get(_SECRET_RESOURCE_ENV_VAR, '').strip()
        if resource:
            if not _SECRET_RESOURCE_PATTERN.match(resource) or '..' in resource:
                raise ValueError(
                    'Invalid Secret Manager resource name; expected '
                    'projects/<project>/secrets/<secret>/versions/<version>.')
        else:
            project = _resolve_gcp_project_id(gcp_project_id)
            clean_name = (secret_name or '').strip()
            if not _PROJECT_ID_PATTERN.match(project) or '..' in project:
                raise ValueError(
                    'Invalid gcp_project_id; expected a valid GCP project ID.')
            if not _SECRET_NAME_PATTERN.match(clean_name):
                raise ValueError(
                    'Invalid ndap_api_key_secret_name; expected a valid '
                    'Secret Manager secret name.')
            resource = f'projects/{project}/secrets/{clean_name}/versions/latest'

        logging.info('Reading NDAP API key from Secret Manager: %s', resource)
        from google.cloud import secretmanager  # pylint: disable=import-outside-toplevel

        client = secretmanager.SecretManagerServiceClient()
        response = client.access_secret_version(
            request={'name': resource},
            timeout=_SECRET_MANAGER_TIMEOUT_SECONDS,
        )
        api_key = response.payload.data.decode('utf-8').strip()

    if not api_key:
        raise ValueError('NDAP API key is empty.')

    redaction.register_secrets(api_key)
    return api_key


def _build_request_url(base_url: str, params: Dict[str, str]) -> str:
    """Builds the NDAP request URL while preserving commas in ind/dim params."""
    parts = urlsplit(base_url.strip())
    if parts.scheme.lower() not in ('http', 'https') or not parts.netloc:
        raise ValueError(
            f'Invalid NDAP base URL: {redaction.redact_url(base_url)}')
    query = urlencode(params, safe=',')
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ''))


def _is_retryable_request_exception(
        exc: requests.exceptions.RequestException) -> bool:
    """Returns True for transient request failures that should be retried."""
    if isinstance(exc, _NON_RETRYABLE_REQUEST_EXCEPTIONS):
        return False
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = getattr(exc, 'response', None)
        status_code = getattr(resp, 'status_code',
                              None) if resp is not None else None
        if isinstance(status_code, int):
            return status_code in (408, 429) or 500 <= status_code < 600
    return True


def _format_request_error(exc: requests.exceptions.RequestException) -> str:
    """Formats a credential-safe summary of a requests exception."""
    err_type = type(exc).__name__
    resp = getattr(exc, 'response', None)
    status_code = getattr(resp, 'status_code',
                          None) if resp is not None else None
    if isinstance(status_code, int):
        return f'{err_type} (HTTP {status_code})'
    return err_type


def _fetch_page_json(
    session: requests.Session,
    base_url: str,
    params: Dict[str, str],
    page_num: int,
    tries: int = _DEFAULT_RETRY_TRIES,
    delay: float = _DEFAULT_RETRY_DELAY_SECONDS,
    backoff: float = _DEFAULT_RETRY_BACKOFF,
    timeout: int = _DEFAULT_REQUEST_TIMEOUT_SECONDS,
) -> Any:
    """Fetches and parses one NDAP JSON page with bounded retries."""
    request_url = _build_request_url(base_url, params)
    safe_base_url = redaction.redact_url(base_url)
    safe_params = redaction.redact_http_params(params)
    max_attempts = max(1, tries)
    current_delay = delay
    failure_message: Optional[str] = None

    for attempt in range(1, max_attempts + 1):
        logging.info(
            'Requesting NDAP page %d (attempt %d/%d): method=GET url=%s '
            'params=%s body=None',
            page_num,
            attempt,
            max_attempts,
            safe_base_url,
            safe_params,
        )
        try:
            response = session.get(request_url, timeout=timeout)
            response.raise_for_status()
            status_code = response.status_code
            logging.info(
                'Retrieved NDAP page %d: method=GET url=%s params=%s '
                'status=%s (success)',
                page_num,
                safe_base_url,
                safe_params,
                status_code,
            )
            try:
                return response.json()
            except ValueError as exc:
                logging.error(
                    'Failed to parse NDAP JSON on page %d: method=GET url=%s '
                    'params=%s status=%s error=%s',
                    page_num,
                    safe_base_url,
                    safe_params,
                    status_code,
                    type(exc).__name__,
                )
                failure_message = (
                    f'Failed to parse NDAP JSON on page {page_num} from '
                    f'{safe_base_url} (HTTP {status_code}): '
                    f'{type(exc).__name__}')
                break
        except requests.exceptions.RequestException as exc:
            error_summary = _format_request_error(exc)
            should_retry = (attempt < max_attempts and
                            _is_retryable_request_exception(exc))
            if not should_retry:
                logging.error(
                    'Failed NDAP request on page %d: method=GET url=%s '
                    'params=%s status=failed (%s)',
                    page_num,
                    safe_base_url,
                    safe_params,
                    error_summary,
                )
                failure_message = (
                    f'Failed to retrieve NDAP page {page_num} from '
                    f'{safe_base_url} after {attempt} attempt(s): '
                    f'{error_summary}')
                break
            logging.warning(
                'Transient error fetching NDAP page %d (attempt %d/%d): '
                'method=GET url=%s params=%s status=failed (%s); '
                'retrying in %.1fs.',
                page_num,
                attempt,
                max_attempts,
                safe_base_url,
                safe_params,
                error_summary,
                current_delay,
            )
            time.sleep(current_delay)
            current_delay *= backoff

    # Suppress original exception context so an uncaught traceback cannot emit
    # a raw API_Key query string from requests.HTTPError.
    raise RuntimeError(
        failure_message or
        f'Failed to retrieve NDAP page {page_num} from {safe_base_url}'
    ) from None


def _hash_records(records: List[Dict[str, Any]]) -> str:
    """Computes a deterministic digest for a page to detect repeated pages."""
    digest = hashlib.sha256()
    for record in records:
        serialized = json.dumps(record, sort_keys=True, default=str)
        digest.update(serialized.encode('utf-8'))
    return digest.hexdigest()


def _is_truthy_error_flag(value: Any) -> bool:
    """Interprets NDAP's IsError field safely for booleans and strings."""
    if isinstance(value, str):
        return value.strip().lower() not in ('', 'false', '0')
    return bool(value)


def download_data(
    api_key: str,
    base_url: str = _DEFAULT_NDAP_BASE_URL,
    ind: str = _DEFAULT_IND,
    dim: str = _DEFAULT_DIM,
    session: Optional[requests.Session] = None,
) -> List[Tuple[Any, ...]]:
    """Downloads all paginated rows for NDAP dataset 7375."""
    clean_api_key = (api_key or '').strip()
    if not clean_api_key:
        raise ValueError('NDAP API key is empty.')
    redaction.register_secrets(clean_api_key)
    if api_key != clean_api_key:
        redaction.register_secrets(api_key)

    indicator_key = (ind or '').strip()
    if not indicator_key or ',' in indicator_key:
        raise ValueError('ind must be a single non-empty NDAP indicator ID.')

    all_data: List[Tuple[Any, ...]] = []
    seen_page_hashes = set()
    page_num = 1
    owns_session = session is None
    active_session = requests.Session() if owns_session else session

    try:
        while True:
            params: Dict[str, str] = {
                'API_Key': clean_api_key,
                'ind': indicator_key,
            }
            if dim:
                params['dim'] = dim
            params['pageno'] = str(page_num)

            response_data = _fetch_page_json(
                session=active_session,
                base_url=base_url,
                params=params,
                page_num=page_num,
            )

            if not isinstance(response_data, dict):
                raise RuntimeError(
                    f'Unexpected NDAP JSON payload type on page {page_num}: '
                    f'{type(response_data).__name__}')

            # NDAP returns HTTP 200 even for auth/query errors (IsError=True,
            # error field, or Message with missing/empty Data). Valid pages
            # always return 'Data' as a list ([] on terminal pages) without
            # 'Message'.
            has_data = 'Data' in response_data
            records = response_data.get('Data') if has_data else None
            error_val = response_data.get('error')
            message = response_data.get('Message')
            has_error = bool(
                error_val.strip() if isinstance(error_val, str) else error_val)
            has_message = bool(
                message.strip() if isinstance(message, str) else message)
            if (_is_truthy_error_flag(response_data.get('IsError')) or
                    has_error or
                (has_message and
                 (not isinstance(records, list) or not records))):
                detail = (error_val if has_error else
                          (message if has_message else 'unknown error'))
                raise RuntimeError(
                    f'NDAP API returned an error on page {page_num}: '
                    f'{redaction.redact_text(str(detail))}')

            if not has_data:
                raise RuntimeError(
                    f"NDAP response missing 'Data' field on page {page_num}.")
            if not isinstance(records, list):
                raise RuntimeError(
                    f"Expected 'Data' to be a list on page {page_num}, got "
                    f'{type(records).__name__}.')
            if not records:
                logging.info('No more data retrieved on page %d.', page_num)
                break

            page_hash = _hash_records(records)
            if page_hash in seen_page_hashes:
                logging.info('Duplicate page %d detected; stopping pagination.',
                             page_num)
                break
            seen_page_hashes.add(page_hash)

            for item in records:
                # D7375_3: Time Period, D7375_4: Gender, indicator_key
                # (default I7375_5): Life expectancy.
                if not isinstance(item, dict):
                    raise RuntimeError(
                        f'Expected record object on page {page_num}, got '
                        f'{type(item).__name__}.')
                try:
                    indicator = item[indicator_key]
                    row = (
                        item['Country'],
                        item['StateName'],
                        item['Year'],
                        item['D7375_3'],
                        item['D7375_4'],
                        indicator['TotalPopulationWeight'],
                    )
                except (KeyError, TypeError) as exc:
                    raise RuntimeError(
                        f'Missing expected field in NDAP response on page '
                        f'{page_num}: {redaction.redact_text(str(exc))}'
                    ) from exc
                all_data.append(row)
            page_num += 1
    finally:
        if owns_session:
            active_session.close()

    if not all_data:
        raise RuntimeError('No data was retrieved from the NDAP API.')
    return all_data


def save_csv(rows: List[Tuple[Any, ...]],
             output_dir: str = _DEFAULT_OUTPUT_DIR) -> str:
    """Computes OBS_Year and atomically writes India_LifeExpectancy_input.csv."""
    if not rows:
        raise RuntimeError('No data rows to write.')

    df = pd.DataFrame(
        rows,
        columns=[
            'Country',
            'State/UT',
            'Year',
            'Time period',
            'Gender',
            'Life expectancy in years',
        ],
    )
    # Kept here (rather than PV map) to preserve the existing 5-year rolling
    # period end-year century-rollover conversion used by downstream configs.
    df['Temp_year'] = df['Time period'].str[5:].astype(int)
    df['OBS_Year'] = np.where(df['Temp_year'] > 90, 1900 + df['Temp_year'],
                              2000 + df['Temp_year'])
    df = df.drop(columns='Temp_year')[_OUTPUT_COLUMNS]

    resolved_dir = (output_dir if os.path.isabs(output_dir) else os.path.join(
        _SCRIPT_PATH, output_dir))
    os.makedirs(resolved_dir, exist_ok=True)
    output_path = os.path.join(resolved_dir, _OUTPUT_FILENAME)

    temp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                newline='',
                dir=resolved_dir,
                suffix='.tmp.csv',
                delete=False,
        ) as tmp_file:
            temp_path = tmp_file.name
            df.to_csv(tmp_file, index=False)
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, output_path)
    except BaseException:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        raise

    logging.info('Data saved to %s (%d rows)', output_path, len(df))
    return output_path


def main(_) -> None:
    log_util.install_redacting_filter()
    api_key = _get_ndap_api_key(
        gcp_project_id=_FLAGS.gcp_project_id,
        secret_name=_FLAGS.ndap_api_key_secret_name,
        secret_resource=_FLAGS.ndap_api_key_secret_resource,
    )
    rows = download_data(
        api_key=api_key,
        base_url=_FLAGS.ndap_base_url,
        ind=_FLAGS.ndap_ind,
        dim=_FLAGS.ndap_dim,
    )
    save_csv(rows, output_dir=_FLAGS.output_dir)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
