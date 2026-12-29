import io
import json
import os
import time
import zipfile

from absl import app
from absl import logging
import pandas as pd
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_GCS_OUTPUT_DIR = os.path.join(_MODULE_DIR, 'gcs_output')
_TARGET_FOLDER = os.path.join(_GCS_OUTPUT_DIR, 'input_files')
_INPUT_STATVAR_FILE = os.path.join(_MODULE_DIR, 'statvars.csv')
_CONFIG_FILE = os.path.join(_GCS_OUTPUT_DIR, 'config.json')

# (connect_timeout_secs, read_timeout_secs)
_REQUEST_TIMEOUT = (10, 60)
_MAX_RETRIES = 3
_RETRY_DELAY_SECS = 2
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 520, 522, 524})


def _atomic_write_bytes(path: str, content: bytes) -> None:
    """Atomically writes bytes to path via a sibling temporary file."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f'{path}.tmp'
    with open(tmp_path, 'wb') as out_file:
        out_file.write(content)
    os.replace(tmp_path, path)


def _atomic_write_json(path: str, payload: object) -> None:
    """Atomically writes JSON to path via a sibling temporary file."""
    serialized = json.dumps(payload, indent=4).encode('utf-8')
    _atomic_write_bytes(path, serialized)


def create_config_for_series(statvar_file: str = _INPUT_STATVAR_FILE,
                             config_path: str = _CONFIG_FILE) -> list[dict]:
    """Creates config.json with URL and is_downloaded status for each series ID."""
    df = pd.read_csv(statvar_file)
    first_column_list = df.iloc[:, 0].tolist()
    all_configs = [{
        'URL':
        f'https://api.worldbank.org/v2/en/indicator/{series_id}?downloadformat=csv',
        'is_downloaded': False,
    } for series_id in first_column_list]
    _atomic_write_json(config_path, all_configs)
    logging.info("Config file '%s' created with %d indicators.", config_path,
                 len(all_configs))
    return all_configs


def download_url(session: requests.Session,
                 url: str,
                 timeout: tuple[int, int] = _REQUEST_TIMEOUT,
                 max_retries: int = _MAX_RETRIES,
                 retry_delay: float = _RETRY_DELAY_SECS) -> requests.Response:
    """Downloads a World Bank CSV ZIP URL with bounded retries on transient errors."""
    last_error = None
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, timeout=timeout)
            status_code = response.status_code
            if status_code == 200:
                if not zipfile.is_zipfile(io.BytesIO(response.content)):
                    raise ValueError(
                        f'GET {url} returned HTTP 200 but body is not a valid '
                        f'zip archive (bytes={len(response.content)})')
                return response
            if status_code in _RETRYABLE_STATUS_CODES:
                logging.warning(
                    'GET %s -> HTTP %d (attempt %d/%d); retrying.',
                    url,
                    status_code,
                    attempt,
                    max_retries,
                )
                last_error = requests.exceptions.HTTPError(
                    f'HTTP {status_code} for GET {url}', response=response)
            else:
                logging.error(
                    'GET %s -> permanent HTTP %d; not retrying.',
                    url,
                    status_code,
                )
                response.raise_for_status()
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError, ValueError) as exc:
            logging.warning(
                'GET %s failed transiently (attempt %d/%d): %s',
                url,
                attempt,
                max_retries,
                exc,
            )
            last_error = exc

        if attempt < max_retries:
            time.sleep(retry_delay * (2**(attempt - 1)))

    raise last_error


def download_data(response: requests.Response,
                  output_dir: str = _TARGET_FOLDER) -> str | None:
    """Extracts the non-metadata CSV from a World Bank zip response.

    Returns the written file path if a data CSV was present, or None if the
    archive was a valid metadata-only zip (no data CSV). Raises ValueError if
    the payload is not a valid zip archive.
    """
    file_like = io.BytesIO(response.content)
    if not zipfile.is_zipfile(file_like):
        raise ValueError(
            f'Response is not a valid zip file (status={response.status_code}, '
            f'bytes={len(response.content)})')

    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            file_list = zf.namelist()
            for filename in file_list:
                if filename.endswith('.csv') and 'Metadata' not in filename:
                    target_path = os.path.join(output_dir,
                                               os.path.basename(filename))
                    with zf.open(filename) as csv_file:
                        data_bytes = csv_file.read()
                    _atomic_write_bytes(target_path, data_bytes)
                    return target_path
    except zipfile.BadZipFile as exc:
        raise ValueError(f'Corrupt zip archive: {exc}') from exc

    logging.warning(
        'GET %s -> HTTP %d: zip archive contains no data CSV (members=%s).',
        getattr(response, 'url', '<unknown>'),
        response.status_code,
        file_list,
    )
    return None


def process_config(config_path: str = _CONFIG_FILE,
                   output_dir: str = _TARGET_FOLDER,
                   session: requests.Session | None = None) -> list[dict]:
    """Downloads all pending URLs in config_path and updates status atomically."""
    with open(config_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError(
            f"Config file '{config_path}' must contain a list of dictionaries."
        )

    os.makedirs(output_dir, exist_ok=True)
    owns_session = session is None
    if owns_session:
        session = requests.Session()

    updated_configs: list[dict] = []
    downloaded_count = 0
    no_data_csv_count = 0
    skipped_count = 0
    failed_count = 0

    try:
        for item in data:
            if not isinstance(item, dict) or 'is_downloaded' not in item:
                logging.warning('Invalid item format in config file: %s', item)
                updated_configs.append(item)
                continue

            url = item.get('URL') or item.get('url')
            if not url:
                logging.warning('Missing URL in config item: %s', item)
                updated_configs.append(item)
                continue

            if item['is_downloaded']:
                normalized = dict(item)
                normalized.pop('url', None)
                normalized['URL'] = url
                updated_configs.append(normalized)
                skipped_count += 1
                continue

            try:
                response = download_url(session, url)
                extracted_path = download_data(response, output_dir=output_dir)
                if extracted_path:
                    downloaded_count += 1
                    logging.info('GET %s -> HTTP %d (saved %s)', url,
                                 response.status_code,
                                 os.path.basename(extracted_path))
                    updated_configs.append({
                        'URL': url,
                        'is_downloaded': True,
                        'status': 'downloaded',
                    })
                else:
                    no_data_csv_count += 1
                    updated_configs.append({
                        'URL': url,
                        'is_downloaded': True,
                        'status': 'no_data_csv',
                    })
            except (requests.exceptions.RequestException, ValueError) as exc:
                failed_count += 1
                logging.error('GET %s -> FAILED: %s', url, exc)
                updated_configs.append({
                    'URL': url,
                    'is_downloaded': False,
                    'error': str(exc),
                })
    finally:
        if owns_session:
            session.close()
        if updated_configs:
            # Preserve any remaining items if interrupted mid-loop.
            remaining = data[len(updated_configs):]
            _atomic_write_json(config_path, updated_configs + remaining)
            logging.info(
                'Updated %s (total=%d, downloaded=%d, no_data_csv=%d, '
                'skipped=%d, failed=%d).',
                config_path,
                len(data),
                downloaded_count,
                no_data_csv_count,
                skipped_count,
                failed_count,
            )

    return updated_configs


def main(argv) -> None:
    del argv
    os.makedirs(_TARGET_FOLDER, exist_ok=True)
    if not os.path.exists(_CONFIG_FILE):
        create_config_for_series()
    configs = process_config(_CONFIG_FILE, output_dir=_TARGET_FOLDER)

    failed_urls = [
        item.get('URL') or item.get('url') or str(item) for item in configs
        if not (isinstance(item, dict) and item.get('is_downloaded'))
    ]
    if failed_urls:
        raise RuntimeError(
            f'Failed to download {len(failed_urls)} of {len(configs)} '
            f'World Bank indicator(s). Sample failed URLs: {failed_urls[:10]}')

    csv_files = [f for f in os.listdir(_TARGET_FOLDER) if f.endswith('.csv')]
    if not csv_files:
        raise RuntimeError(
            f'No data CSV files were extracted to {_TARGET_FOLDER}.')


if __name__ == '__main__':
    app.run(main)
