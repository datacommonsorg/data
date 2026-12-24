# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads raw National and Subnational Stats NZ files for New_Zealand_Census.

This script performs download and ZIP extraction only; all tabular reshaping,
footnote stripping, and multi-vintage merging are handled separately in
preprocess.py.
"""

import argparse
import datetime
import html
import os
import re
import sys
import tempfile
from urllib.parse import urljoin
import zipfile

from absl import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if __package__:
    from . import config
else:
    from statvar_imports.statistics_new_zealand.new_zealand_census import config

from util import log_util
from util import redaction

_ZIP_MAGIC = b"PK\x03\x04"
_SOFT_404_PATTERNS = (
    re.compile(r"<title>\s*page not found\b", re.IGNORECASE),
    re.compile(r"<title>\s*404\b", re.IGNORECASE),
)


def _create_session() -> requests.Session:
    """Builds a reusable requests.Session with retries on transient errors.

    requests.Session is used instead of download_util.request_url() so we can
    reuse TCP/TLS connections across multi-year release probes, inspect exact
    HTTP status codes (distinguishing legitimate 404 years like 2024 from
    transient 5xx errors), and verify binary headers/magic bytes for soft-404s.
    """
    session = requests.Session()
    retry = Retry(
        total=config.MAX_RETRIES,
        connect=config.MAX_RETRIES,
        read=config.MAX_RETRIES,
        status=config.MAX_RETRIES,
        backoff_factor=config.RETRY_BACKOFF_FACTOR,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": config.USER_AGENT})
    return session


def _is_soft_404_html(body: str) -> bool:
    """Returns True if an HTTP 200 HTML response looks like an error page."""
    head = body[:4096]
    return any(pattern.search(head) for pattern in _SOFT_404_PATTERNS)


def _log_http_event(
    level: str,
    message: str,
    url: str,
    method: str = "GET",
    status_code: int | None = None,
    success: bool = True,
    extra: dict | None = None,
) -> None:
    """Logs an HTTP download event with URL redaction."""
    labels = {
        "url": redaction.redact_url(url),
        "method": method,
        "status_code": status_code,
        "success": success,
    }
    if extra:
        labels.update(extra)
    log_util.log_struct(level, message, labels)


def _fetch_html(
    session: requests.Session,
    url: str,
    allow_not_found: bool = False,
) -> str | None:
    """Fetches an HTML page and validates against HTTP errors and soft 404s."""
    try:
        response = session.get(url, timeout=config.REQUEST_TIMEOUT_SECS)
    except requests.RequestException as exc:
        _log_http_event(
            "ERROR",
            f"HTTP request failed: {redaction.redact_text(str(exc))}",
            url=url,
            success=False,
        )
        raise RuntimeError(f"Failed to fetch {url}: {exc}") from exc

    status = response.status_code
    if status == 404 and allow_not_found:
        _log_http_event(
            "INFO",
            "Release page not found (404); skipping optional year.",
            url=url,
            status_code=status,
            success=True,
        )
        return None

    if status != 200:
        _log_http_event(
            "ERROR",
            f"Unexpected HTTP status {status}",
            url=url,
            status_code=status,
            success=False,
        )
        raise RuntimeError(f"HTTP {status} fetching {url}")

    body = html.unescape(response.text)
    if _is_soft_404_html(body):
        if allow_not_found:
            _log_http_event(
                "INFO",
                "Soft 404 HTML page detected; skipping optional year.",
                url=url,
                status_code=status,
                success=True,
            )
            return None
        _log_http_event(
            "ERROR",
            "Soft 404 HTML page returned for required URL.",
            url=url,
            status_code=status,
            success=False,
        )
        raise RuntimeError(f"Soft 404 HTML returned for {url}")

    _log_http_event(
        "INFO",
        "Fetched HTML page.",
        url=url,
        status_code=status,
        success=True,
        extra={"bytes": len(response.content)},
    )
    return body


def _extract_links(
    page_text: str,
    json_pattern: str,
    href_pattern: str,
) -> list[str]:
    """Extracts and normalizes asset URLs from SilverStripe JSON or anchors."""
    unescaped_text = page_text.replace("\\/", "/")
    links: list[str] = []
    for pattern in (json_pattern, href_pattern):
        for match in re.findall(pattern, unescaped_text, flags=re.IGNORECASE):
            full_url = urljoin(config.STATS_NZ_BASE_URL, match)
            if full_url not in links:
                links.append(full_url)
    return links


_REVISED_FILENAME_TOKENS = ("update", "corrected", "revised")


def _extract_year_sort_key(url: str) -> tuple[int, bool, str, str]:
    """Returns a sort key favoring the latest year and revised filenames."""
    years = [int(y) for y in re.findall(r"(?:19|20)\d{2}", url)]
    basename = os.path.basename(url).lower()
    stem = os.path.splitext(basename)[0]
    is_revised = any(token in stem for token in _REVISED_FILENAME_TOKENS)
    return (max(years) if years else 0, is_revised, stem, url)


def discover_national_xlsx_url(session: requests.Session) -> str:
    """Discovers the latest National summary XLSX URL from Stats NZ."""
    body = _fetch_html(session, config.NATIONAL_TOPIC_URL)
    assert body is not None
    links = _extract_links(
        body,
        config.NATIONAL_XLSX_JSON_PATTERN,
        config.NATIONAL_XLSX_HREF_PATTERN,
    )
    if not links:
        raise RuntimeError("Could not discover National summary XLSX link on "
                           f"{config.NATIONAL_TOPIC_URL}")
    links.sort(key=_extract_year_sort_key)
    return links[-1]


def discover_subnational_xlsx_url(
    session: requests.Session,
    year: int,
) -> str | None:
    """Discovers the subnational XLSX URL for a given year, or None if 404."""
    for template in config.SUBNATIONAL_RELEASE_SLUG_TEMPLATES:
        page_url = urljoin(config.STATS_NZ_BASE_URL, template.format(year=year))
        body = _fetch_html(session, page_url, allow_not_found=True)
        if body is None:
            continue
        links = _extract_links(
            body,
            config.SUBNATIONAL_XLSX_JSON_PATTERN,
            config.SUBNATIONAL_XLSX_HREF_PATTERN,
        )
        if not links:
            raise RuntimeError(
                f"Subnational release page {page_url} returned HTTP 200 but "
                "contained no downloadable .xlsx DocumentLink.")
        year_matches = [u for u in links if str(year) in os.path.basename(u)]
        candidates = year_matches or links
        candidates.sort(key=_extract_year_sort_key)
        return candidates[-1]
    return None


def _atomic_write_bytes(target_path: str, payload: bytes) -> None:
    """Atomically writes bytes to target_path using a temp file + os.replace."""
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp_path, target_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _download_binary_file(
    session: requests.Session,
    url: str,
    target_path: str,
) -> str:
    """Downloads a ZIP/XLSX binary asset, validates it, and saves atomically."""
    try:
        response = session.get(url, timeout=config.REQUEST_TIMEOUT_SECS)
    except requests.RequestException as exc:
        _log_http_event(
            "ERROR",
            f"Binary download failed: {redaction.redact_text(str(exc))}",
            url=url,
            success=False,
        )
        raise RuntimeError(f"Failed downloading {url}: {exc}") from exc

    status = response.status_code
    content_type = response.headers.get("Content-Type", "")
    payload = response.content

    if status != 200:
        _log_http_event(
            "ERROR",
            f"Binary download returned HTTP {status}",
            url=url,
            status_code=status,
            success=False,
        )
        raise RuntimeError(f"HTTP {status} downloading {url}")

    if "text/html" in content_type.lower(
    ) or not payload.startswith(_ZIP_MAGIC):
        _log_http_event(
            "ERROR",
            "Downloaded payload is not a valid ZIP/XLSX archive (soft 404).",
            url=url,
            status_code=status,
            success=False,
            extra={
                "content_type": content_type,
                "bytes": len(payload)
            },
        )
        raise RuntimeError(
            f"Invalid ZIP/XLSX payload from {url} "
            f"(content_type={content_type!r}, bytes={len(payload)})")

    _atomic_write_bytes(target_path, payload)
    _log_http_event(
        "INFO",
        "Downloaded raw binary source file.",
        url=url,
        status_code=status,
        success=True,
        extra={
            "bytes": len(payload),
            "output_file": os.path.basename(target_path),
        },
    )
    return target_path


def _extract_legacy_subnational_csv(zip_path: str, output_dir: str) -> str:
    """Extracts the legacy 2021 population table CSV without modifying it."""
    target_name = config.SUBNATIONAL_LEGACY_CSV_FILENAME
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            if os.path.basename(member.filename) == target_name:
                target_path = os.path.join(output_dir, target_name)
                _atomic_write_bytes(target_path, archive.read(member))
                return target_path
    raise RuntimeError(
        f"Expected {target_name!r} inside legacy ZIP {zip_path}, "
        "but it was not found.")


def _clean_stale_files(output_dir: str, prefix: str, keep: set[str]) -> None:
    """Removes outdated files matching prefix so repeated runs are idempotent."""
    if not os.path.isdir(output_dir):
        return
    for entry in os.listdir(output_dir):
        if entry.startswith(prefix) and entry not in keep:
            os.remove(os.path.join(output_dir, entry))


def download_all(
    output_dir: str,
    end_year: int | None = None,
    session: requests.Session | None = None,
) -> dict[str, list[str]]:
    """Downloads raw National and Subnational source files into output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    if end_year is None:
        end_year = datetime.date.today().year + 1

    owns_session = session is None
    if session is None:
        session = _create_session()

    try:
        # 1. National summary figures XLSX (dynamically discovered).
        national_url = discover_national_xlsx_url(session)
        national_basename = f"national_{os.path.basename(national_url)}"
        national_path = os.path.join(output_dir, national_basename)
        _download_binary_file(session, national_url, national_path)
        _clean_stale_files(output_dir, "national_", {national_basename})

        # 2. Subnational 2021 legacy ZIP + CSV (for 2018-2021 baseline).
        legacy_zip_name = (
            f"subnational_2021_"
            f"{os.path.basename(config.SUBNATIONAL_LEGACY_2021_ZIP_URL)}")
        legacy_zip_path = os.path.join(output_dir, legacy_zip_name)
        _download_binary_file(session, config.SUBNATIONAL_LEGACY_2021_ZIP_URL,
                              legacy_zip_path)
        legacy_csv_path = _extract_legacy_subnational_csv(
            legacy_zip_path, output_dir)

        # 3. Subnational 2022+ annual XLSX releases (dynamically discovered).
        subnational_files = [legacy_zip_path, legacy_csv_path]
        keep_subnational = {legacy_zip_name}
        downloaded_xlsx_years: list[int] = []

        for year in range(config.SUBNATIONAL_FIRST_XLSX_YEAR, end_year + 1):
            xlsx_url = discover_subnational_xlsx_url(session, year)
            if xlsx_url is None:
                continue
            xlsx_name = f"subnational_{year}_{os.path.basename(xlsx_url)}"
            xlsx_path = os.path.join(output_dir, xlsx_name)
            _download_binary_file(session, xlsx_url, xlsx_path)
            subnational_files.append(xlsx_path)
            keep_subnational.add(xlsx_name)
            downloaded_xlsx_years.append(year)

        if not downloaded_xlsx_years:
            raise RuntimeError(
                "Failed to discover any subnational XLSX releases between "
                f"{config.SUBNATIONAL_FIRST_XLSX_YEAR} and {end_year}.")

        _clean_stale_files(output_dir, "subnational_", keep_subnational)

        logging.info(
            "Download complete: national=%s, subnational_xlsx_years=%s",
            national_basename,
            downloaded_xlsx_years,
        )
        return {
            "national": [national_path],
            "subnational": subnational_files,
        }
    finally:
        if owns_session:
            session.close()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download raw Stats NZ files for New_Zealand_Census.")
    parser.add_argument(
        "--output_dir",
        default=os.path.join(_MODULE_DIR, "input_files"),
        help="Directory where raw downloaded source files are saved.",
    )
    parser.add_argument(
        "--end_year",
        type=int,
        default=None,
        help="Latest calendar year to probe for subnational releases "
        "(defaults to current year + 1).",
    )
    parser.add_argument(
        "--enable_cloud_logging",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable GCP structured cloud logging when running on Cloud.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    log_util.configure_logging(args.enable_cloud_logging)
    download_all(output_dir=args.output_dir, end_year=args.end_year)


if __name__ == "__main__":
    main()
