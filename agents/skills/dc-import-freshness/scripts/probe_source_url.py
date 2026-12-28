#!/usr/bin/env python3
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
"""Read-only, credential-free upstream URL prober with soft-404 detection.

Fetches at most the first 4096 bytes of a public HTTP/HTTPS URL without sending
cookies or credentials, blocks redirects to private or link-local addresses,
and flags HTML login/error pages served from data-file URLs as soft 404s.
Zero external dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import ipaddress
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

DATA_EXTENSIONS = (
    '.csv',
    '.tsv',
    '.txt',
    '.xls',
    '.xlsx',
    '.zip',
    '.gz',
    '.tgz',
    '.bz2',
    '.xz',
    '.7z',
    '.json',
    '.geojson',
    '.xml',
    '.rdf',
    '.nc',
    '.parquet',
    '.dbf',
    '.shp',
)

SOFT_404_PHRASES = (
    'page not found',
    '404 not found',
    'file not found',
    'cannot be found',
    'no longer available',
    'has been moved',
    'access denied',
    'sign in to continue',
)

MAX_SAMPLE_BYTES = 4096


def _check_public_host(url: str) -> None:
    """Raises ValueError if url targets a non-public, local, or private host."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        raise ValueError(f'Unsupported URL scheme: {parsed.scheme!r}')
    host = parsed.hostname
    if not host:
        raise ValueError('URL has no hostname')
    lower = host.lower()
    if lower == 'localhost' or lower.endswith(('.internal', '.local')):
        raise ValueError(f'Refusing internal or localhost target: {host}')
    for family, _, _, _, sockaddr in socket.getaddrinfo(host, None):
        if family in (socket.AF_INET, socket.AF_INET6):
            ip = ipaddress.ip_address(sockaddr[0])
            if (ip.is_private or ip.is_loopback or ip.is_link_local or
                    ip.is_multicast or ip.is_reserved):
                raise ValueError(f'Refusing non-public IP {ip} for host {host}')


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Verifies redirect targets stay on public hosts before following them."""

    def __init__(self) -> None:
        super().__init__()
        self.redirects: list[tuple[int, str]] = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _check_public_host(resolved)
        self.redirects.append((code, resolved))
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _record_redirect(result: dict[str, object], url: str, final_url: str | None,
                     redirects: list[tuple[int, str]]) -> None:
    """Records redirect status and logs an error to stderr when redirected."""
    if redirects and final_url and final_url != url:
        code = redirects[0][0]
        result['redirect_status'] = code
        print(
            f'ERROR: {url} redirected (HTTP {code}) to {final_url}; '
            'update metadata to the redirected URL.',
            file=sys.stderr,
        )


def _expects_data_payload(url: str) -> bool:
    path = urllib.parse.urlparse(url).path.lower()
    return path.endswith(DATA_EXTENSIONS)


def _open(opener, req: urllib.request.Request, timeout: float):
    """Opens req, retrying without Range for sites that reject it (HTTP 416)."""
    try:
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 416:
            raise
        req.remove_header('Range')
        return opener.open(req, timeout=timeout)


def probe(url: str, timeout: float) -> dict[str, object]:
    """Probes one public HTTP/HTTPS URL and classifies reachability/soft 404."""
    result: dict[str, object] = {
        'input_url': url,
        'final_url': None,
        'http_status': None,
        'redirect_status': None,
        'content_type': None,
        'content_length': None,
        'last_modified': None,
        'classification': 'could_not_verify',
        'soft_404_suspect': False,
        'sample_preview': '',
        'error': None,
    }
    redirect_handler = _SafeRedirectHandler()
    try:
        _check_public_host(url)
        opener = urllib.request.build_opener(redirect_handler)
        req = urllib.request.Request(
            url,
            method='GET',
            headers={
                'User-Agent': 'DataCommonsFreshnessCheck/1.0',
                'Range': f'bytes=0-{MAX_SAMPLE_BYTES - 1}',
                'Accept': '*/*',
            },
        )
        with _open(opener, req, timeout) as resp:
            status = resp.getcode()
            headers = resp.headers
            body = resp.read(MAX_SAMPLE_BYTES)
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        result['http_status'] = exc.code
        result['final_url'] = exc.geturl()
        _record_redirect(result, url, exc.geturl(), redirect_handler.redirects)
        result['content_type'] = (exc.headers.get('Content-Type')
                                  if exc.headers else None)
        result['error'] = f'HTTP {exc.code}: {exc.reason}'
        if exc.code in (404, 410):
            result['classification'] = 'broken'
        elif exc.code in (401, 403, 429) or exc.code >= 500:
            result['classification'] = 'could_not_verify'
        else:
            result['classification'] = 'http_error'
        return result
    except Exception as exc:  # pylint: disable=broad-except
        result['error'] = f'{type(exc).__name__}: {exc}'
        return result

    content_type = (headers.get('Content-Type') or '').strip()
    preview = body[:512].decode('utf-8', errors='replace').strip()
    preview_single_line = ' '.join(preview.split())[:200]
    lower_body = body.decode('utf-8', errors='ignore').lower()
    looks_html = ('text/html' in content_type.lower() or
                  lower_body.lstrip().startswith(('<!doctype html', '<html')))
    phrase_hit = looks_html and any(p in lower_body for p in SOFT_404_PHRASES)
    ext_mismatch = looks_html and (_expects_data_payload(url) or
                                   _expects_data_payload(final_url))
    soft_404 = bool(phrase_hit or ext_mismatch or len(body) == 0)

    _record_redirect(result, url, final_url, redirect_handler.redirects)
    result.update({
        'final_url': final_url,
        'http_status': status,
        'content_type': content_type or None,
        'content_length': headers.get('Content-Length'),
        'last_modified': headers.get('Last-Modified'),
        'soft_404_suspect': soft_404,
        'sample_preview': preview_single_line,
        'classification': 'soft_404_or_empty' if soft_404 else 'reachable',
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('urls',
                        nargs='+',
                        help='Public HTTP/HTTPS URLs to probe.')
    parser.add_argument(
        '--workers',
        type=int,
        default=1,
        help='Concurrent probe workers (default: 1, sequential).',
    )
    parser.add_argument(
        '--timeout',
        type=float,
        default=20.0,
        help='Per-URL socket timeout in seconds (default: 20).',
    )
    args = parser.parse_args()
    workers = max(1, args.workers)
    if workers == 1 or len(args.urls) == 1:
        outputs = [probe(u, args.timeout) for u in args.urls]
    else:
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=workers) as executor:
            outputs = list(
                executor.map(lambda u: probe(u, args.timeout), args.urls))
    print(json.dumps(outputs, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
