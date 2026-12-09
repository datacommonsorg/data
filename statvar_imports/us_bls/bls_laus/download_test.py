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
"""Unit tests for BLS_LAUS download.py and import configuration."""

import csv
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_DOWNLOAD_PATH = os.path.join(_SCRIPT_DIR, 'download.py')
_SPEC = importlib.util.spec_from_file_location('bls_laus_download',
                                               _DOWNLOAD_PATH)
assert _SPEC is not None and _SPEC.loader is not None
download = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(download)


def _write_tsv(path: str, rows) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh, delimiter='\t')
        writer.writerows(rows)


class _FakeResponse:
    """Minimal fake streaming HTTP response for curl_cffi tests."""

    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self._body = body
        self.closed = False

    def iter_content(self, chunk_size: int = None):
        step = chunk_size or 1024
        for i in range(0, len(self._body), step):
            yield self._body[i:i + step]

    def close(self) -> None:
        self.closed = True


class DownloadTest(unittest.TestCase):

    def test_geo_id_from_area_code(self):
        self.assertEqual(download.geo_id_from_area_code('ST0600000000000', 'A'),
                         'geoId/06')
        self.assertEqual(download.geo_id_from_area_code('MT0110180000000', 'B'),
                         'geoId/C10180')
        self.assertEqual(download.geo_id_from_area_code('CN0100100000000', 'F'),
                         'geoId/01001')
        self.assertEqual(download.geo_id_from_area_code('CT0644000000000', 'G'),
                         'geoId/0644000')
        self.assertEqual(download.geo_id_from_area_code('CT0612345000000', 'H'),
                         'geoId/0612345')
        with self.assertRaises(ValueError):
            download.geo_id_from_area_code('SHORT', 'A')
        with self.assertRaises(ValueError):
            download.geo_id_from_area_code('MT0110180000000', 'C')

    def test_normalize_numeric_value(self):
        self.assertEqual(download.normalize_numeric_value('0.0'), '0')
        self.assertEqual(download.normalize_numeric_value('3.0'), '3')
        self.assertEqual(download.normalize_numeric_value('5.3'), '5.3')
        self.assertEqual(download.normalize_numeric_value('5.30'), '5.3')
        self.assertEqual(download.normalize_numeric_value('1196757'), '1196757')
        with self.assertRaises(ValueError):
            download.normalize_numeric_value('abc')
        with self.assertRaises(ValueError):
            download.normalize_numeric_value('NaN')
        with self.assertRaises(ValueError):
            download.normalize_numeric_value('inf')

    def test_parse_observation_date_and_period(self):
        self.assertEqual(
            download.parse_observation_date_and_period('2025', 'M01'),
            ('2025-01', 'P1M'))
        self.assertEqual(
            download.parse_observation_date_and_period('2025', 'M12'),
            ('2025-12', 'P1M'))
        self.assertEqual(
            download.parse_observation_date_and_period('2025', 'M13'),
            ('2025', 'P1Y'))
        with self.assertRaises(ValueError):
            download.parse_observation_date_and_period('2025', 'M00')
        with self.assertRaises(ValueError):
            download.parse_observation_date_and_period('2025', 'M14')
        with self.assertRaises(ValueError):
            download.parse_observation_date_and_period('2025', 'Q01')

    def test_shard_index_for_place(self):
        idx1 = download.shard_index_for_place('geoId/06', 8)
        idx2 = download.shard_index_for_place('geoId/06', 8)
        self.assertEqual(idx1, idx2)
        self.assertTrue(0 <= idx1 < 8)
        with self.assertRaises(ValueError):
            download.shard_index_for_place('geoId/06', 0)

    def test_load_area_map_filters_and_validates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            area_path = os.path.join(tmpdir, 'la.area')
            _write_tsv(area_path, [
                ['area_type_code', 'area_code', 'area_text'],
                ['A', 'ST0600000000000', 'California'],
                ['B', 'MT0110180000000', 'Abilene, TX MSA'],
                ['C', 'DV0631084000000', 'Excluded Division'],
                ['F', 'CN0100100000000', 'Autauga County, AL'],
                ['G', 'CT0644000000000', 'Los Angeles city, CA'],
                ['G', 'CS0934250000000', 'Groton town, CT'],
                [
                    'G', 'CT0947500000000',
                    'Milford (consolidated) city/town, CT'
                ],
                ['G', 'CT1516999000000', 'Honolulu County/city, HI'],
                [
                    'G', 'CT4752004000000',
                    'Nashville-Davidson (consolidated) city, TN'
                ],
                [
                    'G', 'CT1836000000000',
                    'Indianapolis (consolidated) city, IN'
                ],
                ['H', 'CT2507000000000', 'Boston city, MA'],
            ])
            area_map = download.load_area_map(area_path)
            self.assertEqual(
                area_map,
                {
                    'ST0600000000000': 'geoId/06',
                    'MT0110180000000': 'geoId/C10180',
                    'CN0100100000000': 'geoId/01001',
                    'CT0644000000000': 'geoId/0644000',
                    'CS0934250000000': 'geoId/0918034250',
                    'CT0947500000000': 'geoId/0917047535',
                    'CT2507000000000': 'geoId/2507000',
                },
            )

            dup_override_path = os.path.join(tmpdir, 'dup_override.csv')
            with open(dup_override_path, 'w', encoding='utf-8') as fh:
                fh.write('area_code,dcid,area_text\n'
                         'CS0934250000000,geoId/0918034250,Groton\n'
                         'CS0934250000000,geoId/0918034250,Groton dup\n')
            with self.assertRaises(ValueError):
                download.load_places_override(dup_override_path)

            empty_path = os.path.join(tmpdir, 'empty.area')
            with open(empty_path, 'w', encoding='utf-8'):
                pass
            with self.assertRaises(ValueError):
                download.load_area_map(empty_path)

            bad_header_path = os.path.join(tmpdir, 'bad.area')
            _write_tsv(bad_header_path, [['foo', 'bar'], ['A', 'X']])
            with self.assertRaises(ValueError):
                download.load_area_map(bad_header_path)

    def test_stage_observations_pivots_filters_and_shards(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = os.path.join(tmpdir, 'raw')
            staged_dir = os.path.join(tmpdir, 'staged')
            os.makedirs(raw_dir)
            os.makedirs(staged_dir)

            # Create a stale shard file that should be cleaned up.
            stale_shard = os.path.join(staged_dir, 'bls_laus_shard_99.csv')
            with open(stale_shard, 'w', encoding='utf-8') as fh:
                fh.write('stale\n')

            _write_tsv(os.path.join(raw_dir, 'la.area'), [
                ['area_type_code', 'area_code', 'area_text'],
                ['A', 'ST0600000000000', 'California'],
                ['B', 'MT0110180000000', 'Abilene, TX MSA'],
                ['F', 'CN0100100000000', 'Autauga County, AL'],
                ['G', 'CT0644000000000', 'Los Angeles city, CA'],
                ['H', 'CT2507000000000', 'Boston city, MA'],
            ])

            obs_rows = [
                ['series_id', 'year', 'period', 'value', 'footnote_codes'],
                # Skipped: year < 2021
                ['LAUST060000000000003', '2020', 'M12', '9.0', ''],
                # Skipped: unsupported measure 07
                ['LAUST060000000000007', '2025', 'M01', '50.0', ''],
                # Skipped: area not in la.area
                ['LAUST990000000000003', '2025', 'M01', '5.0', ''],
                # State seasonally adjusted P1M with 0.0 -> 0 normalization
                ['LASST060000000000003', '2025', 'M01', '0.0', ''],
                ['LASST060000000000004', '2025', 'M01', '0', ''],
                ['LASST060000000000005', '2025', 'M01', '18000000', ''],
                ['LASST060000000000006', '2025', 'M01', '18000000', ''],
                # Metro annual P1Y with 3.0 -> 3 normalization
                ['LAUMT011018000000003', '2024', 'M13', '3.0', ''],
                ['LAUMT011018000000004', '2024', 'M13', '2500', ''],
                ['LAUMT011018000000005', '2024', 'M13', '80000', ''],
                ['LAUMT011018000000006', '2024', 'M13', '82500', ''],
                # County numeric observation + skipped suppressed '-' rows
                ['LAUCN010010000000003', '2025', 'M02', '2.8', ''],
                ['LAUCN010010000000004', '2025', 'M02', '760', ''],
                ['LAUCN010010000000005', '2025', 'M02', '26400', ''],
                ['LAUCN010010000000006', '2025', 'M02', '27160', ''],
                ['LAUCN010010000000003', '2025', 'M10', '-', ''],
                ['LAUCN010010000000004', '2025', 'M10', '-', ''],
                ['LAUCN010010000000005', '2025', 'M10', '-', ''],
                ['LAUCN010010000000006', '2025', 'M10', '-', ''],
                # City G and H decimal rate
                ['LAUCT064400000000003', '2025', 'M02', '5.3', ''],
                ['LAUCT250700000000003', '2025', 'M02', '4.1', ''],
            ]
            _write_tsv(os.path.join(raw_dir, 'la.data.test'), obs_rows)

            stats = download.stage_observations(
                raw_dir=raw_dir,
                staged_dir=staged_dir,
                start_year=2021,
                num_shards=2,
                obs_files=('la.data.test',),
            )
            self.assertEqual(stats['observations_staged'], 14)
            self.assertEqual(stats['skipped_suppressed'], 4)
            self.assertEqual(stats['wide_rows_staged'], 5)
            self.assertEqual(stats['skipped_year'], 1)
            self.assertEqual(stats['skipped_measure'], 1)
            self.assertEqual(stats['skipped_area'], 1)
            self.assertFalse(os.path.exists(stale_shard))

            all_staged_rows = []
            for fname in sorted(os.listdir(staged_dir)):
                self.assertTrue(fname.startswith('bls_laus_shard_'))
                with open(os.path.join(staged_dir, fname),
                          'r',
                          encoding='utf-8') as fh:
                    reader = csv.DictReader(fh)
                    self.assertEqual(reader.fieldnames, download.STAGED_HEADER)
                    all_staged_rows.extend(list(reader))

            by_place = {r['place']: r for r in all_staged_rows}
            self.assertEqual(len(by_place), 5)
            self.assertEqual(by_place['geoId/06']['seasonal'],
                             'BLSSeasonallyAdjusted')
            self.assertEqual(by_place['geoId/06']['unemployment_rate'], '0')
            self.assertEqual(by_place['geoId/C10180']['date'], '2024')
            self.assertEqual(by_place['geoId/C10180']['period'], 'P1Y')
            self.assertEqual(by_place['geoId/C10180']['unemployment_rate'], '3')
            self.assertEqual(by_place['geoId/01001']['date'], '2025-02')
            self.assertEqual(by_place['geoId/01001']['unemployment_rate'],
                             '2.8')
            self.assertEqual(by_place['geoId/01001']['labor_force'], '27160')
            self.assertEqual(by_place['geoId/0644000']['unemployment_rate'],
                             '5.3')
            self.assertEqual(by_place['geoId/2507000']['unemployment_rate'],
                             '4.1')

    def test_stage_observations_errors_on_duplicate_or_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = os.path.join(tmpdir, 'raw')
            staged_dir = os.path.join(tmpdir, 'staged')
            os.makedirs(raw_dir)
            _write_tsv(os.path.join(raw_dir, 'la.area'), [
                ['area_type_code', 'area_code', 'area_text'],
                ['A', 'ST0600000000000', 'California'],
            ])
            _write_tsv(os.path.join(raw_dir, 'dup.tsv'), [
                ['series_id', 'year', 'period', 'value'],
                ['LAUST060000000000003', '2025', 'M01', '5.0'],
                ['LAUST060000000000003', '2025', 'M01', '5.1'],
            ])
            with self.assertRaises(ValueError):
                download.stage_observations(raw_dir,
                                            staged_dir,
                                            start_year=2021,
                                            obs_files=('dup.tsv',))

            _write_tsv(os.path.join(raw_dir, 'old_only.tsv'), [
                ['series_id', 'year', 'period', 'value'],
                ['LAUST060000000000003', '2019', 'M01', '5.0'],
            ])
            with self.assertRaises(ValueError):
                download.stage_observations(raw_dir,
                                            staged_dir,
                                            start_year=2021,
                                            obs_files=('old_only.tsv',))

    @mock.patch.object(download.time, 'sleep', return_value=None)
    @mock.patch.object(download.curl_requests, 'get')
    def test_download_bls_file_retries_and_validates(self, mock_get,
                                                     mock_sleep):
        valid_body = b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
        with tempfile.TemporaryDirectory() as tmpdir:
            # Transient 403 followed by 200 succeeds.
            mock_get.side_effect = [
                _FakeResponse(403, b'Forbidden'),
                _FakeResponse(200, valid_body),
            ]
            out = download.download_bls_file('la.area',
                                             tmpdir,
                                             max_attempts=3,
                                             retry_delay_secs=1)
            self.assertTrue(os.path.exists(out))
            with open(out, 'rb') as fh:
                self.assertEqual(fh.read(), valid_body)
            self.assertEqual(mock_get.call_count, 2)
            mock_sleep.assert_called_once()

            # Permanent 404 fails fast without retry.
            mock_get.reset_mock()
            mock_sleep.reset_mock()
            mock_get.side_effect = [_FakeResponse(404, b'Not Found')]
            with self.assertRaises(IOError):
                download.download_bls_file('la.data.2.AllStatesU',
                                           tmpdir,
                                           max_attempts=3,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 1)
            mock_sleep.assert_not_called()

            # HTML soft-404 with HTTP 200 is rejected.
            mock_get.reset_mock()
            mock_get.side_effect = [
                _FakeResponse(200, b'<html><body>Access Denied</body></html>'),
                _FakeResponse(200, b'<html><body>Access Denied</body></html>'),
            ]
            with self.assertRaises(IOError):
                download.download_bls_file('la.area',
                                           tmpdir,
                                           max_attempts=2,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 2)

            # Plain-text soft-404 and header-only truncated HTTP 200 are rejected.
            mock_get.reset_mock()
            mock_get.side_effect = [
                _FakeResponse(200, b'404 Not Found\n'),
                _FakeResponse(200, b'area_type_code\tarea_code\tarea_text\n'),
            ]
            with self.assertRaises(IOError):
                download.download_bls_file('la.area',
                                           tmpdir,
                                           max_attempts=2,
                                           retry_delay_secs=1)
            self.assertEqual(mock_get.call_count, 2)

    @mock.patch.object(download.curl_requests, 'Session')
    def test_download_all_files_reuses_session(self, mock_session_cls):
        session_instance = mock.MagicMock()
        mock_session_cls.return_value.__enter__.return_value = session_instance

        def fake_get(url, timeout, stream):
            del timeout, stream
            if url.endswith('/la.area'):
                return _FakeResponse(
                    200,
                    b'area_type_code\tarea_code\tarea_text\nA\tST0600000000000\tCA\n'
                )
            return _FakeResponse(
                200,
                b'series_id\tyear\tperiod\tvalue\nLAUST060000000000003\t2025\tM01\t4.0\n'
            )

        session_instance.get.side_effect = fake_get
        with tempfile.TemporaryDirectory() as tmpdir:
            files = download.download_all_files(tmpdir)
            self.assertEqual(len(files), 1 + len(download.OBS_FILES))
            self.assertEqual(session_instance.get.call_count,
                             1 + len(download.OBS_FILES))
            mock_session_cls.assert_called_once_with(
                impersonate=download.DOWNLOAD_IMPERSONATE)

    def test_config_files_and_manifest_contract(self):
        # Verify PV map has uniform column count matching comment header.
        pvmap_path = os.path.join(_SCRIPT_DIR, 'bls_laus_pvmap.csv')
        with open(pvmap_path, 'r', encoding='utf-8') as fh:
            rows = list(csv.reader(fh))
        self.assertTrue(rows[0][0].startswith('#'))
        header_len = len(rows[0])
        for row in rows[1:]:
            self.assertEqual(len(row), header_len)

        # Verify metadata config includes required non-default keys.
        meta_path = os.path.join(_SCRIPT_DIR, 'bls_laus_metadata.csv')
        with open(meta_path, 'r', encoding='utf-8') as fh:
            meta = {
                r['parameter']: r['value']
                for r in csv.DictReader(fh)
                if not r['parameter'].startswith('#')
            }
        self.assertEqual(meta['header_rows'], '1')
        self.assertEqual(meta['mapped_rows'], '1')
        self.assertEqual(meta['recon_property'],
                         'variableMeasured,measurementMethod')

        # Verify places override CSV has valid headers and no duplicate targets.
        overrides = download.load_places_override(
            download.DEFAULT_PLACES_OVERRIDE_CSV)
        self.assertGreaterEqual(len(overrides), 250)
        self.assertEqual(overrides['CT0947500000000'], 'geoId/0917047535')
        for skipped_code in (
                'CT1303436000000',
                'CT1304200000000',
                'CT1516999000000',
                'CT1836000000000',
                'CT2148003000000',
                'CT3011390000000',
                'CT4752004000000',
        ):
            self.assertEqual(overrides[skipped_code], '')
        non_empty_targets = [v for v in overrides.values() if v]
        self.assertEqual(len(non_empty_targets), len(set(non_empty_targets)))

        # Verify validation_config.json does not disable check_lint_error_count.
        val_cfg_path = os.path.join(_SCRIPT_DIR, 'validation_config.json')
        with open(val_cfg_path, 'r', encoding='utf-8') as fh:
            val_cfg = json.load(fh)
        for rule in val_cfg.get('rules', []):
            self.assertNotEqual(rule.get('rule_id'), 'check_lint_error_count')
            if rule.get('validator') == 'SQL_VALIDATOR':
                self.assertIn('total_svs = 4', rule['params']['condition'])

        # Verify manifest.json contract, executable run_processor.sh, and helper.
        manifest_path = os.path.join(_SCRIPT_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fh:
            manifest = json.load(fh)
        spec = manifest['import_specifications'][0]
        self.assertEqual(spec['import_name'], 'BLS_LAUS')
        self.assertEqual(spec['cron_schedule'], '0 16 * * 1')
        self.assertIn('node_mcf', spec['import_inputs'][0])
        self.assertIn('*', spec['import_inputs'][0]['node_mcf'])
        self.assertEqual(spec['validation_config_file'],
                         'validation_config.json')
        run_sh = os.path.join(_SCRIPT_DIR, 'run_processor.sh')
        self.assertTrue(os.access(run_sh, os.X_OK))
        mcf_util_path = os.path.normpath(
            os.path.join(_SCRIPT_DIR, '..', '..', '..', 'tools',
                         'statvar_importer', 'mcf_file_util.py'))
        self.assertTrue(os.path.exists(mcf_util_path))

    def test_stage_matches_test_data_fixture(self):
        test_data_dir = os.path.join(_SCRIPT_DIR, 'test_data')
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_dir = os.path.join(tmpdir, 'raw')
            staged_dir = os.path.join(tmpdir, 'staged')
            os.makedirs(raw_dir)
            with open(os.path.join(test_data_dir, 'sample_la.area'),
                      'rb') as src, open(os.path.join(raw_dir, 'la.area'),
                                         'wb') as dst:
                dst.write(src.read())
            with open(os.path.join(test_data_dir, 'sample_la.data.tsv'),
                      'rb') as src, open(
                          os.path.join(raw_dir, 'sample_la.data.tsv'),
                          'wb') as dst:
                dst.write(src.read())

            download.stage_observations(
                raw_dir=raw_dir,
                staged_dir=staged_dir,
                start_year=2021,
                num_shards=1,
                obs_files=('sample_la.data.tsv',),
            )
            with open(os.path.join(staged_dir, 'bls_laus_shard_00.csv'),
                      'r',
                      encoding='utf-8') as actual_fh, open(
                          os.path.join(test_data_dir, 'bls_laus_input.csv'),
                          'r',
                          encoding='utf-8') as expected_fh:
                self.assertEqual(actual_fh.read(), expected_fh.read())


if __name__ == '__main__':
    unittest.main()
