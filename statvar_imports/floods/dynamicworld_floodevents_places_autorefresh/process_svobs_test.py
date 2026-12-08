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
"""Unit tests for process_svobs parallel StatVarProcessor runner."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_STATVAR_IMPORTS_DIR = os.path.dirname(os.path.dirname(_TEST_DIR))
if _STATVAR_IMPORTS_DIR not in sys.path:
    sys.path.insert(0, _STATVAR_IMPORTS_DIR)

from floods.dynamicworld_floodevents_places_autorefresh import process_svobs  # pylint: disable=wrong-import-position


class ProcessSvobsTest(unittest.TestCase):
    """Tests for parallel StatVarProcessor orchestration across year splits."""

    def test_resolve_existing_statvar_mcf_downloads_gcs_once(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            mock_blob = mock.MagicMock()

            def _write_mcf(dest):
                with open(dest, 'w', encoding='utf-8') as fh:
                    fh.write('Node: dcid:Area_FloodEvent\n')

            mock_blob.download_to_filename.side_effect = _write_mcf
            mock_client = mock.MagicMock()
            mock_client.bucket.return_value.blob.return_value = mock_blob
            with mock.patch('google.cloud.storage.Client',
                            return_value=mock_client):
                local1 = process_svobs._resolve_existing_statvar_mcf(
                    'gs://unresolved_mcf/scripts/statvar/stat_vars.mcf',
                    tmp_dir,
                )
                local2 = process_svobs._resolve_existing_statvar_mcf(
                    'gs://unresolved_mcf/scripts/statvar/stat_vars.mcf',
                    tmp_dir,
                )
            self.assertEqual(local1, local2)
            self.assertTrue(os.path.isfile(local1))
            mock_blob.download_to_filename.assert_called_once()

    def test_process_all_splits_parallel_invokes_svp_and_cleans_stale(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            in_dir = os.path.join(tmp_dir, 'input_files')
            out_dir = os.path.join(tmp_dir, 'output')
            ctr_dir = os.path.join(tmp_dir, 'counters')
            os.makedirs(in_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)

            stale_mcf = os.path.join(out_dir,
                                     'dynamicworld_floodevents_places_old.mcf')
            with open(stale_mcf, 'w', encoding='utf-8') as fh:
                fh.write('STALE\n')

            splits = ('2015_2017', '2026_onwards')
            for s in splits:
                with open(
                        os.path.join(
                            in_dir, f'dynamicworld_floodevents_places_{s}.csv'),
                        'w',
                        encoding='utf-8',
                ) as fh:
                    fh.write(
                        'observationAbout,observationDate,observationPeriod,area,count\n'
                        'Earth,2026,P1Y,1.0,1\n')

            mcf_file = os.path.join(tmp_dir, 'stat_vars.mcf')
            with open(mcf_file, 'w', encoding='utf-8') as fh:
                fh.write('Node: dcid:Area_FloodEvent\n')

            def _fake_run(cmd, check, timeout):
                self.assertTrue(check)
                self.assertEqual(timeout, 99)
                out_pref = [
                    a.split('=', 1)[1]
                    for a in cmd
                    if a.startswith('--output_path=')
                ][0]
                with open(f'{out_pref}.csv', 'w', encoding='utf-8') as fh:
                    fh.write('col\n1\n')
                with open(f'{out_pref}.tmcf', 'w', encoding='utf-8') as fh:
                    fh.write('Node: E:x->E0\n')

            with mock.patch.object(process_svobs.subprocess,
                                   'run',
                                   side_effect=_fake_run) as mock_run:
                res = process_svobs.process_all_splits(
                    input_dir=in_dir,
                    output_dir=out_dir,
                    counters_dir=ctr_dir,
                    pv_map=os.path.join(tmp_dir, 'pv.csv'),
                    config_file=os.path.join(tmp_dir, 'cfg.csv'),
                    existing_statvar_mcf=mcf_file,
                    max_workers=2,
                    timeout_secs=99,
                    split_names=splits,
                )
            self.assertEqual(mock_run.call_count, 2)
            self.assertFalse(os.path.exists(stale_mcf))
            self.assertEqual(sorted(res.keys()), sorted(splits))

    def test_missing_input_or_empty_output_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(FileNotFoundError):
                process_svobs._run_single_split(
                    split_name='2015_2017',
                    input_csv=os.path.join(tmp_dir, 'missing.csv'),
                    output_dir=tmp_dir,
                    counters_dir=tmp_dir,
                    pv_map='pv.csv',
                    config_file='cfg.csv',
                    existing_statvar_mcf='sv.mcf',
                    timeout_secs=10,
                )

            in_csv = os.path.join(tmp_dir, 'in.csv')
            with open(in_csv, 'w', encoding='utf-8') as fh:
                fh.write('a\n1\n')
            with mock.patch.object(process_svobs.subprocess, 'run'):
                with self.assertRaisesRegex(RuntimeError, 'missing/empty CSV'):
                    process_svobs._run_single_split(
                        split_name='2015_2017',
                        input_csv=in_csv,
                        output_dir=tmp_dir,
                        counters_dir=tmp_dir,
                        pv_map='pv.csv',
                        config_file='cfg.csv',
                        existing_statvar_mcf='sv.mcf',
                        timeout_secs=10,
                    )


if __name__ == '__main__':
    unittest.main()
