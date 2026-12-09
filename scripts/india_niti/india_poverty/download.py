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
"""Downloads the July 2023 NITI Aayog National MPI Progress Review PDF."""

from __future__ import annotations

import argparse
import logging
import os
import tempfile
from typing import List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

MPI_2023_PDF_URL = ("https://www.niti.gov.in/sites/default/files/2023-08/"
                    "India-National-Multidimentional-Poverty-Index-2023.pdf")
MPI_2023_PDF_FILENAME = "India-National-Multidimentional-Poverty-Index-2023.pdf"


def _create_http_session() -> requests.Session:
    """Builds a requests Session with bounded retries for transient errors."""
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "HEAD"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _atomic_write_bytes(dest_path: str, payload: bytes) -> None:
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir,
                                    prefix=".tmp_",
                                    suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def download_pdf(url: str,
                 dest_path: str,
                 session: Optional[requests.Session] = None) -> str:
    """Downloads the upstream PDF with status and content validation."""
    own_session = session is None
    sess = _create_http_session() if own_session else session
    try:
        logging.info("Requesting GET %s", url)
        response = sess.get(url, timeout=60)
        logging.info(
            "HTTP GET %s -> status=%s, content_type=%s, bytes=%d",
            url,
            response.status_code,
            response.headers.get("Content-Type", ""),
            len(response.content),
        )
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise ValueError(
                f"Response from {url} did not start with %PDF magic bytes "
                f"(got content-type={response.headers.get('Content-Type', '')!r})"
            )
        _atomic_write_bytes(dest_path, response.content)
        return dest_path
    finally:
        if own_session:
            sess.close()


def main(argv: Optional[List[str]] = None) -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        default=MPI_2023_PDF_URL,
        help="Source URL for the NITI Aayog 2023 MPI Progress Review PDF.",
    )
    parser.add_argument(
        "--raw_data_dir",
        default=os.path.join(SCRIPT_DIR, "raw_data"),
        help="Directory where downloaded upstream PDF is archived.",
    )
    parser.add_argument(
        "--output_path",
        default=None,
        help="Optional full output file path; overrides --raw_data_dir.",
    )
    args = parser.parse_args(argv)

    dest_path = args.output_path or os.path.join(args.raw_data_dir,
                                                 MPI_2023_PDF_FILENAME)
    saved_path = download_pdf(args.url, dest_path)
    logging.info("Saved upstream PDF to %s", saved_path)


if __name__ == "__main__":
    main()
