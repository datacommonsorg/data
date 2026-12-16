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
"""Hermetic unit tests for RandolphGlacierInventory_Area download & configs.

Per Data Commons unit-test guidelines, these tests cover download.py
(including NUL-byte sanitization) and static config/fixture integrity without
invoking stat_var_processor.py.
"""

import csv
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

_CODEDIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(1, os.path.join(_CODEDIR, '../../../util/'))

try:
    from statvar_imports.glims.rgi import download
except ImportError:
    sys.path.insert(1, _CODEDIR)
    import download

_SAMPLE_HEADER = (
    'RGIId,GLIMSId,BgnDate,EndDate,CenLon,CenLat,O1Region,O2Region,Area,'
    'Zmin,Zmax,Zmed,Slope,Aspect,Lmax,Status,Connect,Form,TermType,Surging,'
    'Linkages,Name\n')
_SAMPLE_ROW_BYTES = (
    b'RGI60-01.00013,G213316E63499N,20090703,-9999999,-146.684,63.499,1,2,'
    b'209.630,823,4003,1848,13.0,239,39197,0,0,0,0,3,9,Vatnaj\xf6kull\x00\n')


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    """Builds an in-memory ZIP archive from filename -> raw bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _FakeHttpResponse:
    """Minimal context-manager mock for requests.Session.get."""

    def __init__(
        self,
        body: bytes,
        status_code: int = 200,
        content_type: str = 'application/zip',
    ):
        self._body = body
        self.status_code = status_code
        self.headers = {'Content-Type': content_type}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')

    def iter_content(self, chunk_size: int = 65536):
        for offset in range(0, len(self._body), chunk_size):
            yield self._body[offset:offset + chunk_size]


class DownloadTest(unittest.TestCase):
    """Hermetic tests for download.py."""

    def test_download_extracts_raw_and_sanitizes_cleaned_clearing_stale(self):
        csv_payload = _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES
        entries = {
            f'{i:02d}_rgi60_Region{i}.csv': csv_payload for i in range(1, 20)
        }
        entries['00_rgi60_README.txt'] = b'RGI v6.0 notes'
        zip_bytes = _make_zip_bytes(entries)

        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(zip_bytes)

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            cleaned_dir = os.path.join(tmp_dir, 'cleaned')
            os.makedirs(raw_dir)
            os.makedirs(cleaned_dir)

            stale_raw = os.path.join(raw_dir, '99_rgi60_Stale.csv')
            stale_cleaned = os.path.join(cleaned_dir, '99_rgi60_Stale.csv')
            for stale_path in (stale_raw, stale_cleaned):
                with open(stale_path, 'wb') as fp:
                    fp.write(b'stale')

            extracted, cleaned = download.download_rgi_attributes(
                output_dir=raw_dir,
                cleaned_dir=cleaned_dir,
                url='https://example.org/00_rgi60_attribs.zip',
                session=session,
            )

            self.assertEqual(len(extracted), 19)
            self.assertEqual(len(cleaned), 19)
            self.assertFalse(os.path.exists(stale_raw))
            self.assertFalse(os.path.exists(stale_cleaned))
            self.assertTrue(
                os.path.exists(os.path.join(raw_dir,
                                            download.ARCHIVE_FILENAME)))
            # Raw extracted bytes must remain unmodified (NUL byte intact).
            with open(extracted[0], 'rb') as fp:
                raw_on_disk = fp.read()
            self.assertEqual(raw_on_disk, csv_payload)
            self.assertIn(b'\x00', raw_on_disk)
            # Sanitized CSV must replace NUL with -9 and preserve Latin-1.
            with open(cleaned[0], 'rb') as fp:
                cleaned_on_disk = fp.read()
            self.assertNotIn(b'\x00', cleaned_on_disk)
            self.assertIn(b'Vatnaj\xf6kull-9', cleaned_on_disk)

    def test_download_with_empty_or_none_cleaned_dir_skips_sanitization(self):
        csv_payload = _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES
        zip_bytes = _make_zip_bytes({'01_rgi60_Alaska.csv': csv_payload})

        for cleaned_arg in (None, ''):
            session = mock.MagicMock()
            session.get.return_value = _FakeHttpResponse(zip_bytes)
            with tempfile.TemporaryDirectory() as tmp_dir:
                raw_dir = os.path.join(tmp_dir, 'raw')
                extracted, cleaned = download.download_rgi_attributes(
                    output_dir=raw_dir,
                    cleaned_dir=cleaned_arg,
                    url='https://example.org/00_rgi60_attribs.zip',
                    min_expected_csvs=1,
                    session=session,
                )
                self.assertEqual(len(extracted), 1)
                self.assertEqual(cleaned, [])

    def test_download_header_failure_preserves_existing_raw_and_cleaned(self):
        bad_zip = _make_zip_bytes(
            {'01_rgi60_Alaska.csv': b'RGIId,EndDate,Name\nRGI60-01.1,2010,A\n'})
        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(bad_zip)

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            cleaned_dir = os.path.join(tmp_dir, 'cleaned')
            os.makedirs(raw_dir)
            os.makedirs(cleaned_dir)

            prev_zip = os.path.join(raw_dir, download.ARCHIVE_FILENAME)
            prev_raw = os.path.join(raw_dir, '01_rgi60_Alaska.csv')
            prev_cleaned = os.path.join(cleaned_dir, '01_rgi60_Alaska.csv')
            with open(prev_zip, 'wb') as fp:
                fp.write(b'previous-zip')
            with open(prev_raw, 'wb') as fp:
                fp.write(b'previous-raw')
            with open(prev_cleaned, 'wb') as fp:
                fp.write(b'previous-cleaned')

            with self.assertRaisesRegex(ValueError, 'missing required columns'):
                download.download_rgi_attributes(
                    output_dir=raw_dir,
                    cleaned_dir=cleaned_dir,
                    url='https://example.org/bad_headers.zip',
                    min_expected_csvs=1,
                    session=session,
                )

            with open(prev_zip, 'rb') as fp:
                self.assertEqual(fp.read(), b'previous-zip')
            with open(prev_raw, 'rb') as fp:
                self.assertEqual(fp.read(), b'previous-raw')
            with open(prev_cleaned, 'rb') as fp:
                self.assertEqual(fp.read(), b'previous-cleaned')
            self.assertFalse(os.path.exists(f'{prev_zip}.staging'))

    def test_rejects_soft_404_html_content_type_and_body(self):
        html_resp = _FakeHttpResponse(
            b'<!DOCTYPE html><html><body>Moved to rgidata.org</body></html>',
            status_code=200,
            content_type='text/html; charset=utf-8',
        )
        session = mock.MagicMock()
        session.get.return_value = html_resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'archive.zip')
            with self.assertRaisesRegex(RuntimeError, 'Soft-404'):
                download.download_zip_http(
                    url='https://example.org/rgi.zip',
                    dest_path=dest,
                    session=session,
                )
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(f'{dest}.tmp'))

    def test_rejects_html_body_even_with_octet_stream_content_type(self):
        html_resp = _FakeHttpResponse(
            b'  <html><body>404 Not Found</body></html>',
            status_code=200,
            content_type='application/octet-stream',
        )
        session = mock.MagicMock()
        session.get.return_value = html_resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'archive.zip')
            with self.assertRaisesRegex(RuntimeError, 'Soft-404'):
                download.download_zip_http(
                    url='https://example.org/rgi.zip',
                    dest_path=dest,
                    session=session,
                )
            self.assertFalse(os.path.exists(dest))

    def test_rejects_corrupt_non_zip_payload(self):
        bad_resp = _FakeHttpResponse(b'not-a-zip-file', status_code=200)
        session = mock.MagicMock()
        session.get.return_value = bad_resp

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'archive.zip')
            with self.assertRaisesRegex(RuntimeError, 'not a valid ZIP'):
                download.download_zip_http(
                    url='https://example.org/rgi.zip',
                    dest_path=dest,
                    session=session,
                )

    def test_rejects_zip_slip_traversal_and_leaves_no_archive(self):
        malicious_zip = _make_zip_bytes(
            {'../01_rgi60_Escape.csv': b'RGIId,EndDate,Area\n'})
        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(malicious_zip)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(ValueError, 'Zip-Slip'):
                download.download_rgi_attributes(
                    output_dir=tmp_dir,
                    url='https://example.org/bad.zip',
                    min_expected_csvs=1,
                    session=session,
                )
            self.assertFalse(
                os.path.exists(os.path.join(tmp_dir,
                                            download.ARCHIVE_FILENAME)))
            self.assertFalse(
                os.path.exists(
                    os.path.join(tmp_dir,
                                 f'{download.ARCHIVE_FILENAME}.staging')))

    def test_rejects_duplicate_regional_csv_basenames(self):
        dup_zip = _make_zip_bytes({
            'a/01_rgi60_Alaska.csv': b'RGIId,EndDate,Area\n',
            'b/01_rgi60_Alaska.csv': b'RGIId,EndDate,Area\n',
        })
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'dup.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(dup_zip)
            with self.assertRaisesRegex(RuntimeError, 'Duplicate regional CSV'):
                download.extract_raw_csvs(
                    zip_path=zip_path,
                    output_dir=tmp_dir,
                    min_expected_csvs=1,
                )

    def test_rejects_too_few_regional_csvs(self):
        small_zip = _make_zip_bytes(
            {'01_rgi60_Alaska.csv': b'RGIId,EndDate,Area\n'})
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'small.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(small_zip)
            with self.assertRaisesRegex(RuntimeError, 'Expected at least 19'):
                download.extract_raw_csvs(
                    zip_path=zip_path,
                    output_dir=tmp_dir,
                    min_expected_csvs=19,
                )

    def test_rejects_uppercase_regional_csv_filenames(self):
        upper_zip = _make_zip_bytes(
            {'01_RGI60_Alaska.CSV': b'RGIId,EndDate,Area\n'})
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'upper.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(upper_zip)
            with self.assertRaisesRegex(RuntimeError, 'Expected at least 1'):
                download.extract_raw_csvs(
                    zip_path=zip_path,
                    output_dir=tmp_dir,
                    min_expected_csvs=1,
                )

    def test_gcs_fallback_used_when_http_fails(self):
        csv_payload = _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES
        zip_bytes = _make_zip_bytes({'01_rgi60_Alaska.csv': csv_payload})

        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(b'error', status_code=503)

        def _fake_file_copy(_src: str, dst: str) -> None:
            with open(dst, 'wb') as fp:
                fp.write(zip_bytes)

        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            cleaned_dir = os.path.join(tmp_dir, 'cleaned')
            with mock.patch.object(
                    download.file_util,
                    'file_copy',
                    side_effect=_fake_file_copy,
            ) as mock_copy:
                extracted, cleaned = download.download_rgi_attributes(
                    output_dir=raw_dir,
                    cleaned_dir=cleaned_dir,
                    url='https://example.org/broken.zip',
                    gcs_fallback_url='gs://bucket/00_rgi60_attribs.zip',
                    min_expected_csvs=1,
                    session=session,
                )
                mock_copy.assert_called_once()
                self.assertEqual(len(extracted), 1)
                self.assertEqual(len(cleaned), 1)

    def test_double_failure_chains_gcs_exception(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(b'error', status_code=503)

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'archive.zip')
            with mock.patch.object(
                    download.file_util,
                    'file_copy',
                    side_effect=OSError('GCS unreachable'),
            ):
                with self.assertRaisesRegex(RuntimeError, 'Both primary HTTP'):
                    download.download_zip_with_fallback(
                        url='https://example.org/broken.zip',
                        dest_path=dest,
                        gcs_fallback_url='gs://bucket/broken.zip',
                        session=session,
                    )

    def test_create_http_session_configures_retries_and_headers(self):
        session = download.create_http_session(max_retries=3)
        try:
            for prefix in ('https://', 'http://'):
                adapter = session.get_adapter(prefix)
                retries = adapter.max_retries
                self.assertEqual(retries.total, 3)
                self.assertEqual(retries.connect, 3)
                self.assertEqual(retries.read, 3)
                self.assertEqual(retries.status, 3)
                self.assertEqual(retries.backoff_factor, 1.0)
                self.assertEqual(retries.status_forcelist,
                                 [408, 429, 500, 502, 503, 504])
                self.assertEqual(retries.allowed_methods,
                                 frozenset(['GET', 'HEAD']))
                self.assertFalse(retries.raise_on_status)
            self.assertIn('RandolphGlacierInventory_Area',
                          session.headers['User-Agent'])
            self.assertIn('application/zip', session.headers['Accept'])
        finally:
            session.close()

    def test_http_failure_without_fallback_logs_redacted_url_and_raises(self):
        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(b'error', status_code=503)

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'archive.zip')
            with mock.patch.object(download.logging, 'error') as mock_err:
                with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
                    download.download_zip_with_fallback(
                        url=
                        'https://user:secret@example.org/rgi.zip?api_key=abc',
                        dest_path=dest,
                        gcs_fallback_url='',
                        session=session,
                    )
            self.assertFalse(os.path.exists(dest))
            mock_err.assert_called_once()
            logged_url = mock_err.call_args[0][1]
            self.assertEqual(logged_url, 'https://example.org/rgi.zip?REDACTED')
            self.assertNotIn('secret', logged_url)
            self.assertNotIn('abc', logged_url)

    def test_rejects_corrupt_zip_crc(self):
        payload = _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_STORED) as zf:
            zf.writestr('01_rgi60_Alaska.csv', payload)
        corrupted = bytearray(buf.getvalue())
        offset = corrupted.index(b'RGI60-01.00013')
        corrupted[offset] ^= 0xFF

        session = mock.MagicMock()
        session.get.return_value = _FakeHttpResponse(bytes(corrupted))
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = os.path.join(tmp_dir, 'corrupt.zip')
            with self.assertRaisesRegex(RuntimeError, 'Corrupt ZIP archive'):
                download.download_zip_http(
                    url='https://example.org/corrupt.zip',
                    dest_path=dest,
                    session=session,
                )
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(f'{dest}.tmp'))

    def test_rejects_empty_extracted_regional_csv(self):
        empty_member_zip = _make_zip_bytes({'01_rgi60_Alaska.csv': b''})
        with tempfile.TemporaryDirectory() as tmp_dir:
            zip_path = os.path.join(tmp_dir, 'empty_csv.zip')
            with open(zip_path, 'wb') as fp:
                fp.write(empty_member_zip)
            with self.assertRaisesRegex(RuntimeError,
                                        'Extracted regional CSV is empty'):
                download.extract_raw_csvs(
                    zip_path=zip_path,
                    output_dir=tmp_dir,
                    min_expected_csvs=1,
                )


class SanitizeCsvTest(unittest.TestCase):
    """Hermetic tests for NUL-byte sanitization in download.py."""

    def test_sanitizes_nul_bytes_including_header_and_preserves_latin1(self):
        # Embed NUL byte on header line and data row, plus Latin-1 character.
        raw_bytes = (b'RGIId,EndDate,Area,Name\x00\n'
                     b'RGI60-01.00013,\x00,209.630,Vatnaj\xf6kull\n')
        cleaned, nul_count = download.sanitize_csv_bytes(
            raw_bytes, '01_rgi60_Alaska.csv')
        self.assertEqual(nul_count, 2)
        self.assertNotIn(b'\x00', cleaned)
        decoded = cleaned.decode('ISO-8859-1')
        self.assertIn('RGI60-01.00013,-9,209.630,Vatnajökull', decoded)

    def test_validates_only_required_columns_case_insensitively(self):
        # GLIMSId is intentionally absent; only {rgiid, enddate, area} needed.
        raw_bytes = b'rgiid,ENDDATE,Area\nRGI60-01.00013,-9999999,209.630\n'
        cleaned, nul_count = download.sanitize_csv_bytes(
            raw_bytes, '01_rgi60_Alaska.csv')
        self.assertEqual(nul_count, 0)
        self.assertEqual(cleaned, raw_bytes)

    def test_raises_when_required_column_missing(self):
        raw_bytes = b'RGIId,EndDate,Name\nRGI60-01.00013,-9999999,Susitna\n'
        with self.assertRaisesRegex(ValueError, 'missing required columns'):
            download.sanitize_csv_bytes(raw_bytes, '01_rgi60_Alaska.csv')

    def test_raises_on_empty_csv_and_handles_cr_only_newlines(self):
        for empty_payload in (b'', b'\n'):
            with self.assertRaisesRegex(ValueError, 'Empty CSV file'):
                download.sanitize_csv_bytes(empty_payload,
                                            '01_rgi60_Alaska.csv')
        cr_bytes = b'RGIId,EndDate,Area\rRGI60-01.00013,20100701,209.630\r'
        cleaned, nul_count = download.sanitize_csv_bytes(
            cr_bytes, '01_rgi60_Alaska.csv')
        self.assertEqual(nul_count, 0)
        self.assertEqual(cleaned, cr_bytes)

    def test_rejects_same_input_and_output_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            raw_dir = os.path.join(tmp_dir, 'raw')
            raw_sub = os.path.join(raw_dir, 'sub')
            other_dir = os.path.join(tmp_dir, 'other')
            os.makedirs(raw_sub)
            os.makedirs(other_dir)

            link_to_raw = os.path.join(other_dir, 'raw_link')
            link_to_sub = os.path.join(other_dir, 'sub_link')
            try:
                os.symlink(raw_dir, link_to_raw)
                os.symlink(raw_sub, link_to_sub)
                has_symlinks = True
            except (OSError, NotImplementedError):
                has_symlinks = False

            symlink_parent_traversal = os.path.join(link_to_sub, '..')
            nonexistent = os.path.join(tmp_dir, 'does_not_exist')

            test_cases = [
                (raw_dir, raw_dir),
                (nonexistent, nonexistent),
            ]
            if has_symlinks:
                test_cases.extend([
                    (raw_dir, link_to_raw),
                    (raw_dir, symlink_parent_traversal),
                ])

            for dir_a, dir_b in test_cases:
                with self.assertRaisesRegex(ValueError, 'distinct directories'):
                    download.sanitize_rgi_csvs(dir_a, dir_b)
                with self.assertRaisesRegex(ValueError, 'distinct directories'):
                    download.download_rgi_attributes(
                        output_dir=dir_a,
                        cleaned_dir=dir_b,
                        url='https://example.org/unused.zip',
                    )

    def test_sanitize_clears_stale_and_fails_on_empty_input_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Include glob metacharacters to verify glob.escape handling.
            in_dir = os.path.join(tmp_dir, 'raw_[v6]')
            out_dir = os.path.join(tmp_dir, 'cleaned_[v6]')
            os.makedirs(in_dir)
            os.makedirs(out_dir)

            with self.assertRaises(FileNotFoundError):
                download.sanitize_rgi_csvs(in_dir, out_dir)

            stale_out = os.path.join(out_dir, '99_rgi60_Stale.csv')
            with open(stale_out, 'wb') as fp:
                fp.write(b'stale')

            raw_csv = os.path.join(in_dir, '01_rgi60_Alaska.csv')
            with open(raw_csv, 'wb') as fp:
                fp.write(
                    _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES)

            cleaned_paths = download.sanitize_rgi_csvs(in_dir, out_dir)
            self.assertEqual(len(cleaned_paths), 1)
            self.assertFalse(os.path.exists(stale_out))
            with open(cleaned_paths[0], 'rb') as fp:
                data = fp.read()
            self.assertNotIn(b'\x00', data)
            self.assertIn(b'Vatnaj\xf6kull-9', data)

    def test_sanitize_partial_failure_preserves_existing_outputs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'raw')
            out_dir = os.path.join(tmp_dir, 'cleaned')
            os.makedirs(in_dir)
            os.makedirs(out_dir)

            existing_out = os.path.join(out_dir, '01_rgi60_Existing.csv')
            with open(existing_out, 'wb') as fp:
                fp.write(b'keep-me')

            with open(os.path.join(in_dir, '01_rgi60_Good.csv'), 'wb') as fp:
                fp.write(
                    _SAMPLE_HEADER.encode('ISO-8859-1') + _SAMPLE_ROW_BYTES)
            with open(os.path.join(in_dir, '02_rgi60_Bad.csv'), 'wb') as fp:
                fp.write(b'RGIId,EndDate,Name\nRGI60-02.1,2010,Bad\n')

            with self.assertRaisesRegex(ValueError, 'missing required columns'):
                download.sanitize_rgi_csvs(in_dir, out_dir)

            self.assertEqual(os.listdir(out_dir), ['01_rgi60_Existing.csv'])
            with open(existing_out, 'rb') as fp:
                self.assertEqual(fp.read(), b'keep-me')


class ConfigAndFixtureTest(unittest.TestCase):
    """Static verification of manifest, configs, validation & fixtures."""

    def test_manifest_json_structure(self):
        manifest_path = os.path.join(_CODEDIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fp:
            manifest = json.load(fp)

        specs = manifest['import_specifications']
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec['import_name'], 'RandolphGlacierInventory_Area')
        for req_key in (
                'import_name',
                'curator_emails',
                'provenance_url',
                'provenance_description',
                'scripts',
                'import_inputs',
                'source_files',
                'validation_config_file',
                'cron_schedule',
        ):
            self.assertTrue(spec.get(req_key), f'Missing {req_key} in manifest')

        # Verify 2-step pipeline (download.py -> run.sh) and
        # that every script target path exists on disk.
        self.assertEqual(len(spec['scripts']), 2)
        self.assertTrue(spec['scripts'][0].startswith('download.py '))
        self.assertIn('--output_dir=input_files/raw', spec['scripts'][0])
        self.assertIn('--cleaned_dir=input_files/cleaned', spec['scripts'][0])
        self.assertEqual(spec['scripts'][1], 'run.sh')
        for script_cmd in spec['scripts']:
            script_rel = script_cmd.split()[0]
            script_abs = os.path.normpath(os.path.join(_CODEDIR, script_rel))
            self.assertTrue(
                os.path.exists(script_abs),
                f'Manifest script not found: {script_abs}',
            )

        # Verify mandatory SVP flags in run.sh and wildcard node_mcf.
        with open(os.path.join(_CODEDIR, 'run.sh'), 'r',
                  encoding='utf-8') as fp:
            run_sh = fp.read()
        self.assertIn('stat_var_processor.py', run_sh)
        self.assertIn('gs://unresolved_mcf/scripts/statvar/stat_vars.mcf',
                      run_sh)
        self.assertIn('--existing_statvar_mcf=', run_sh)
        self.assertIn('rgi_area_statvar_remap.csv', run_sh)
        self.assertIn('--statvar_dcid_remap_csv=', run_sh)
        self.assertIn('--output_counters=', run_sh)
        self.assertEqual(
            spec['import_inputs'][0]['node_mcf'],
            ['output/*.mcf', 'provenance.mcf'],
        )
        self.assertIn('rgi_area_statvar_remap.csv', spec['source_files'])
        self.assertIn('validation_config.json', spec['source_files'])

    def test_pvmap_metadata_remap_and_validation_config(self):
        with open(
                os.path.join(_CODEDIR, 'rgi_area_pvmap.csv'),
                'r',
                encoding='utf-8',
        ) as fp:
            pvmap_rows = list(csv.reader(fp))
        self.assertTrue(pvmap_rows[0][0].startswith('#'))
        keys = {row[0] for row in pvmap_rows[1:] if row}
        self.assertEqual(keys, {'rgiid', 'enddate', 'area'})

        pvmap_text = '\n'.join(','.join(r) for r in pvmap_rows)
        self.assertIn('dcid:rgiId/{Data}', pvmap_text)
        self.assertIn('Allow=float(value) >= 50', pvmap_text)

        with open(
                os.path.join(_CODEDIR, 'rgi_area_metadata.csv'),
                'r',
                encoding='utf-8',
        ) as fp:
            meta = dict(csv.reader(fp))
        self.assertEqual(meta['input_encoding'], 'ISO-8859-1')
        self.assertEqual(meta['header_rows'], '1')
        self.assertEqual(meta['mapped_rows'], '1')
        self.assertEqual(meta['word_delimiter'], '')
        self.assertEqual(meta['recon_property'], 'variableMeasured,unit')

        with open(
                os.path.join(_CODEDIR, 'rgi_area_statvar_remap.csv'),
                'r',
                encoding='utf-8',
        ) as fp:
            remap = dict(csv.reader(fp))
        self.assertEqual(remap.get('Area_Thing'), 'SurfaceArea')

        with open(
                os.path.join(_CODEDIR, 'validation_config.json'),
                'r',
                encoding='utf-8',
        ) as fp:
            val_cfg = json.load(fp)
        validators = {r['validator']: r for r in val_cfg['rules']}
        self.assertEqual(validators['MIN_VALUE_CHECK']['params'],
                         {'minimum': 50})
        self.assertEqual(validators['NUM_PLACES_COUNT']['params'],
                         {'minimum': 1900})
        sql_query = validators['SQL_VALIDATOR']['params']['query']
        self.assertIn('[SquareKilometer]', sql_query)
        self.assertIn('BETWEEN 1900 AND 1970', sql_query)

    def test_test_data_fixtures_exist_and_consistent(self):
        test_dir = os.path.join(_CODEDIR, 'test_data')
        for fname in (
                'rgi_area_input.csv',
                'rgi_area_output.csv',
                'rgi_area_output.tmcf',
        ):
            fpath = os.path.join(test_dir, fname)
            self.assertTrue(os.path.exists(fpath), f'Missing fixture: {fname}')
            self.assertGreater(os.path.getsize(fpath), 0)

        with open(
                os.path.join(test_dir, 'rgi_area_output.csv'),
                'r',
                encoding='utf-8',
        ) as fp:
            reader = csv.DictReader(fp)
            self.assertEqual(
                reader.fieldnames,
                [
                    'observationAbout',
                    'observationDate',
                    'value',
                    'variableMeasured',
                    'unit',
                ],
            )
            rows = list(reader)
        self.assertEqual(len(rows), 6)
        for row in rows:
            self.assertTrue(row['observationAbout'].startswith('dcid:rgiId/'))
            self.assertEqual(row['variableMeasured'], 'dcid:SurfaceArea')
            self.assertEqual(row['unit'], 'SquareKilometer')
            self.assertGreaterEqual(float(row['value']), 50.0)


if __name__ == '__main__':
    unittest.main()
