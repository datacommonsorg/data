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
"""Unit tests for BLS_LAUS preprocess.py and import configuration."""

import csv
import importlib.util
import json
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PREPROCESS_PATH = os.path.join(_SCRIPT_DIR, 'preprocess.py')
_SPEC = importlib.util.spec_from_file_location('bls_laus_preprocess',
                                               _PREPROCESS_PATH)
assert _SPEC is not None and _SPEC.loader is not None
preprocess = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(preprocess)


def _write_tsv(path: str, rows) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh, delimiter='\t')
        writer.writerows(rows)


class PreprocessTest(unittest.TestCase):

    def test_geo_id_from_area_code(self):
        self.assertEqual(
            preprocess.geo_id_from_area_code('ST0600000000000', 'A'),
            'geoId/06')
        self.assertEqual(
            preprocess.geo_id_from_area_code('MT0110180000000', 'B'),
            'geoId/C10180')
        self.assertEqual(
            preprocess.geo_id_from_area_code('CN0100100000000', 'F'),
            'geoId/01001')
        self.assertEqual(
            preprocess.geo_id_from_area_code('CT0644000000000', 'G'),
            'geoId/0644000')
        self.assertEqual(
            preprocess.geo_id_from_area_code('CT0612345000000', 'H'),
            'geoId/0612345')
        with self.assertRaises(ValueError):
            preprocess.geo_id_from_area_code('SHORT', 'A')
        with self.assertRaises(ValueError):
            preprocess.geo_id_from_area_code('MT0110180000000', 'C')

    def test_normalize_numeric_value(self):
        self.assertEqual(preprocess.normalize_numeric_value('0.0'), '0')
        self.assertEqual(preprocess.normalize_numeric_value('3.0'), '3')
        self.assertEqual(preprocess.normalize_numeric_value('5.3'), '5.3')
        self.assertEqual(preprocess.normalize_numeric_value('5.30'), '5.3')
        self.assertEqual(preprocess.normalize_numeric_value('1196757'),
                         '1196757')
        with self.assertRaises(ValueError):
            preprocess.normalize_numeric_value('abc')
        with self.assertRaises(ValueError):
            preprocess.normalize_numeric_value('NaN')
        with self.assertRaises(ValueError):
            preprocess.normalize_numeric_value('inf')

    def test_parse_observation_date_and_period(self):
        self.assertEqual(
            preprocess.parse_observation_date_and_period('2025', 'M01'),
            ('2025-01', 'P1M'))
        self.assertEqual(
            preprocess.parse_observation_date_and_period('2025', 'M12'),
            ('2025-12', 'P1M'))
        self.assertEqual(
            preprocess.parse_observation_date_and_period('2025', 'M13'),
            ('2025', 'P1Y'))
        with self.assertRaises(ValueError):
            preprocess.parse_observation_date_and_period('2025', 'M00')
        with self.assertRaises(ValueError):
            preprocess.parse_observation_date_and_period('2025', 'M14')
        with self.assertRaises(ValueError):
            preprocess.parse_observation_date_and_period('2025', 'Q01')

    def test_shard_index_for_place(self):
        idx1 = preprocess.shard_index_for_place('geoId/06', 8)
        idx2 = preprocess.shard_index_for_place('geoId/06', 8)
        self.assertEqual(idx1, idx2)
        self.assertTrue(0 <= idx1 < 8)
        with self.assertRaises(ValueError):
            preprocess.shard_index_for_place('geoId/06', 0)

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
            area_map = preprocess.load_area_map(area_path)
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
                preprocess.load_places_override(dup_override_path)

            empty_path = os.path.join(tmpdir, 'empty.area')
            with open(empty_path, 'w', encoding='utf-8'):
                pass
            with self.assertRaises(ValueError):
                preprocess.load_area_map(empty_path)

            bad_header_path = os.path.join(tmpdir, 'bad.area')
            _write_tsv(bad_header_path, [['foo', 'bar'], ['A', 'X']])
            with self.assertRaises(ValueError):
                preprocess.load_area_map(bad_header_path)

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

            stats = preprocess.stage_observations(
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
                    self.assertEqual(reader.fieldnames,
                                     preprocess.STAGED_HEADER)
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
                preprocess.stage_observations(raw_dir,
                                              staged_dir,
                                              start_year=2021,
                                              obs_files=('dup.tsv',))

            _write_tsv(os.path.join(raw_dir, 'old_only.tsv'), [
                ['series_id', 'year', 'period', 'value'],
                ['LAUST060000000000003', '2019', 'M01', '5.0'],
            ])
            with self.assertRaises(ValueError):
                preprocess.stage_observations(raw_dir,
                                              staged_dir,
                                              start_year=2021,
                                              obs_files=('old_only.tsv',))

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
        overrides = preprocess.load_places_override(
            preprocess.DEFAULT_PLACES_OVERRIDE_CSV)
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

        # Verify manifest.json contract, scripts split, executable run_processor.sh,
        # and mcf_file_util.py helper.
        manifest_path = os.path.join(_SCRIPT_DIR, 'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fh:
            manifest = json.load(fh)
        spec = manifest['import_specifications'][0]
        self.assertEqual(spec['import_name'], 'BLS_LAUS')
        self.assertEqual(spec['scripts'],
                         ['download.py', 'preprocess.py', 'run_processor.sh'])
        self.assertEqual(spec['cron_schedule'], '0 16 * * 1')
        self.assertIn('node_mcf', spec['import_inputs'][0])
        self.assertEqual(spec['import_inputs'][0]['node_mcf'],
                         ['output_files/*.mcf', 'provenance.mcf'])
        provenance_path = os.path.join(_SCRIPT_DIR, 'provenance.mcf')
        self.assertTrue(os.path.exists(provenance_path))
        with open(provenance_path, 'r', encoding='utf-8') as fh:
            provenance_text = fh.read()
        self.assertIn('Node: dcid:dc/base/BLS_LAUS', provenance_text)
        self.assertIn('source: dcid:dc/s/UsBureauOfLaborStatisticsBls',
                      provenance_text)
        self.assertIn(
            'isPartOf: dcid:dc/d/UsBureauOfLaborStatisticsBls_LocalAreaUnemploymentStatisticsLaus',
            provenance_text)
        self.assertEqual(spec['validation_config_file'],
                         'validation_config.json')
        for script_name in spec['scripts']:
            self.assertTrue(
                os.path.exists(os.path.join(_SCRIPT_DIR, script_name)))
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

            preprocess.stage_observations(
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

    def test_main_configures_structured_logging_and_emits_events(self):
        with mock.patch.object(
                preprocess.log_util,
                'configure_logging') as mock_cfg, mock.patch.object(
                    preprocess,
                    'stage_observations') as mock_stage, mock.patch.object(
                        preprocess, '_FLAGS',
                        SimpleNamespace(
                            raw_dir='/tmp/raw',
                            staged_dir='/tmp/staged',
                            start_year=2021,
                            end_year=0,
                            num_shards=8,
                        )):
            preprocess.main(['preprocess.py'])
            mock_cfg.assert_called_once_with(enable_cloud_logging=True)
            mock_stage.assert_called_once_with(
                raw_dir='/tmp/raw',
                staged_dir='/tmp/staged',
                start_year=2021,
                end_year=0,
                num_shards=8,
            )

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

            with mock.patch.object(preprocess.log_util,
                                   'log_struct') as mock_log_struct:
                preprocess.stage_observations(
                    raw_dir=raw_dir,
                    staged_dir=staged_dir,
                    start_year=2021,
                    num_shards=1,
                    obs_files=('sample_la.data.tsv',),
                )
                events = [
                    c.args[2]['event'] for c in mock_log_struct.call_args_list
                ]
                self.assertEqual(
                    events,
                    ['area_map_loaded', 'file_staged', 'staging_complete'])


if __name__ == '__main__':
    unittest.main()
