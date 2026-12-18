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
"""Hermetic unit tests for process.py merging and orchestration helpers.

Does not invoke stat_var_processor.py (per [rule-svp-unit-tests]); PV map and
processor config are tested via fixtures in test_data/.
"""

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest

from statvar_imports.us_census.economic_census import process


class ProcessHelpersTest(unittest.TestCase):
    """Tests shard merging, TMCF rewriting, MCF filtering, and counter checks."""

    def test_merge_shard_csvs(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            s1 = os.path.join(tmp_dir, '2022_06.csv')
            s2 = os.path.join(tmp_dir, '2022_36.csv')
            out = os.path.join(tmp_dir, 'merged', 'us_economic_census.csv')
            with open(s1, 'w', encoding='utf-8') as fp:
                fp.write('observationAbout,variableMeasured,observationDate,'
                         'value,unit\n'
                         'dcid:geoId/06,dcid:sv1,2022,10,\n')
            with open(s2, 'w', encoding='utf-8') as fp:
                fp.write('observationAbout,variableMeasured,observationDate,'
                         'value,unit\n'
                         'dcid:geoId/36,dcid:sv2,2022,20,dcs:USDollar\n')

            rows = process.merge_shard_csvs([s1, s2], out)
            self.assertEqual(rows, 2)
            with open(out, 'r', encoding='utf-8') as fp:
                lines = fp.read().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn('dcid:geoId/06', lines[1])
            self.assertIn('dcid:geoId/36', lines[2])

    def test_merge_shard_csvs_header_mismatch_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            s1 = os.path.join(tmp_dir, 'a.csv')
            s2 = os.path.join(tmp_dir, 'b.csv')
            out = os.path.join(tmp_dir, 'out.csv')
            with open(s1, 'w', encoding='utf-8') as fp:
                fp.write('a,b\n1,2\n')
            with open(s2, 'w', encoding='utf-8') as fp:
                fp.write('a,c\n3,4\n')
            with self.assertRaises(ValueError):
                process.merge_shard_csvs([s1, s2], out)
            self.assertFalse(os.path.exists(out))
            self.assertFalse(os.path.exists(out + '.tmp'))

    def test_merge_shard_tmcf_rewrites_table_stem(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src = os.path.join(tmp_dir, '2022_06.tmcf')
            dst = os.path.join(tmp_dir, 'us_economic_census.tmcf')
            with open(src, 'w', encoding='utf-8') as fp:
                fp.write('Node: E:2022_06->E0\n'
                         'observationAbout: C:2022_06->observationAbout\n'
                         'variableMeasured: C:2022_06->variableMeasured\n'
                         'typeOf: dcs:StatVarObservation\n')
            process.merge_shard_tmcf(src, '2022_06', dst, 'us_economic_census')
            with open(dst, 'r', encoding='utf-8') as fp:
                content = fp.read()
            self.assertIn('Node: E:us_economic_census->E0', content)
            self.assertIn('C:us_economic_census->observationAbout', content)
            self.assertNotIn('2022_06', content)

    def test_merge_and_validate_counters(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            c1 = os.path.join(tmp_dir, 'c1.csv')
            c2 = os.path.join(tmp_dir, 'c2.csv')
            out = os.path.join(tmp_dir, 'merged_counters.csv')
            with open(c1, 'w', encoding='utf-8') as fp:
                fp.write('counter,count\n'
                         'output-svobs-csv-rows,100\n'
                         'processing-input-rows-rate,250.5\n')
            with open(c2, 'w', encoding='utf-8') as fp:
                fp.write('counter,count\n'
                         'output-svobs-csv-rows,50\n'
                         '1:process_input_dropped-svobs-invalid,0\n')

            merged = process.merge_shard_counters([c1, c2], out)
            self.assertEqual(merged['output-svobs-csv-rows'], 150)
            self.assertNotIn('processing-input-rows-rate', merged)
            process._validate_merged_counters(merged)

            with open(out, 'r', encoding='utf-8') as fp:
                rows = dict(list(csv.reader(fp))[1:])
            self.assertEqual(rows['output-svobs-csv-rows'], '150')

            with self.assertRaises(RuntimeError):
                process._validate_merged_counters(
                    {'1:process_input_error-statvar-with-dup-svobs': 2})

    def test_extract_and_filter_existing_mcf_by_population_type(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            pv_map = os.path.join(tmp_dir, 'pvmap.csv')
            with open(pv_map, 'w', encoding='utf-8') as fp:
                fp.write(
                    '#key,prop,value,p1,v1\n'
                    'ESTAB,populationType,dcs:USCEstablishment,measuredProperty,dcs:count\n'
                    'EMP,populationType,dcid:USCWorker,measuredProperty,dcs:count\n'
                )
            pops = process._extract_pvmap_population_types(pv_map)
            self.assertEqual(pops, {'USCEstablishment', 'USCWorker'})

            src_mcf = os.path.join(tmp_dir, 'all_stat_vars.mcf')
            dst_mcf = os.path.join(tmp_dir, 'filtered.mcf')
            with open(src_mcf, 'w', encoding='utf-8') as fp:
                fp.write('Node: dc/keep_est\n'
                         'typeOf: dcs:StatisticalVariable\n'
                         'populationType: USCEstablishment\n\n'
                         'Node: dc/drop_person\n'
                         'typeOf: dcs:StatisticalVariable\n'
                         'populationType: dcid:Person\n\n'
                         'Node: dcid:someProp\n'
                         'typeOf: dcs:Property\n')
            kept, total = process._filter_mcf_by_population_types(
                src_mcf, dst_mcf, pops)
            self.assertEqual((kept, total), (2, 3))
            with open(dst_mcf, 'r', encoding='utf-8') as fp:
                filtered_text = fp.read()
            self.assertIn('dc/keep_est', filtered_text)
            self.assertIn('dcid:someProp', filtered_text)
            self.assertNotIn('dc/drop_person', filtered_text)

    def test_balance_shards_preserves_location_grouping(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            big_shard = os.path.join(tmp_dir, '2022_06.csv')
            small_shard = os.path.join(tmp_dir, '2022_11.csv')
            header = 'YEAR,LOCATION_DCID,NAICS\n'
            with open(big_shard, 'w', encoding='utf-8') as fp:
                fp.write(header)
                for idx in range(10):
                    loc = f'dcid:geoId/0600{idx % 4}'
                    fp.write(f'2022,{loc},{10 + idx}\n')
            with open(small_shard, 'w', encoding='utf-8') as fp:
                fp.write(header)
                fp.write('2022,dcid:geoId/11,21\n')

            work_dir = os.path.join(tmp_dir, 'work')
            os.makedirs(work_dir)
            balanced = process._balance_shards(
                [big_shard, small_shard],
                work_dir,
                max_rows_per_shard=4,
            )
            self.assertGreater(len(balanced), 2)
            # Every LOCATION_DCID appears in at most one balanced shard.
            loc_to_shard = {}
            total_rows = 0
            for path in balanced:
                with open(path, 'r', encoding='utf-8', newline='') as fp:
                    rows = list(csv.DictReader(fp))
                total_rows += len(rows)
                for row in rows:
                    loc = row['LOCATION_DCID']
                    if loc in loc_to_shard:
                        self.assertEqual(loc_to_shard[loc], path)
                    else:
                        loc_to_shard[loc] = path
            self.assertEqual(total_rows, 11)

    def test_create_worker_config_and_format_error(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            base_cfg = os.path.join(tmp_dir, 'meta.csv')
            with open(base_cfg, 'w', encoding='utf-8') as fp:
                fp.write('parameter,value\nheader_rows,1\n')
            worker_cfg = process._create_worker_config(base_cfg, tmp_dir)
            with open(worker_cfg, 'r', encoding='utf-8') as fp:
                text = fp.read()
            self.assertIn('reconcile_nodes,False', text)
            self.assertIn('output_only_new_statvars,False', text)
            self.assertIn('generate_schema_mcf,False', text)
            self.assertIn('resolve_places,False', text)
            self.assertIn('dc_api_key,""', text)
            self.assertIn('maps_api_key,""', text)

            noisy_stderr = (
                'ERROR: real failure happened here\n'
                'Exception ignored in: <function Counters.__del__ at 0x1>\n'
                'Traceback (most recent call last):\n'
                '  File "counters.py", line 126, in __del__\n'
                "KeyError: 'psutil'\n")
            cleaned = process._format_worker_error(noisy_stderr, '')
            self.assertIn('ERROR: real failure happened here', cleaned)
            self.assertNotIn("KeyError: 'psutil'", cleaned)

            existing_mcf = os.path.join(tmp_dir, 'existing.mcf')
            with open(existing_mcf, 'w', encoding='utf-8') as fp:
                fp.write('Node: dc/abc123\ntypeOf: StatisticalVariable\n\n'
                         'Node: dcid:Count_Establishment\n')
            self.assertEqual(
                process._load_existing_dcids(existing_mcf),
                {'dc/abc123', 'Count_Establishment'},
            )

    def test_extract_division_from_shard_path(self):
        self.assertEqual(
            process._extract_division_from_shard_path(
                '/tmp/div9_pacific_and_us__06.csv'),
            'div9_pacific_and_us',
        )
        self.assertEqual(
            process._extract_division_from_shard_path(
                '/tmp/div9_pacific_and_us__06_p03.csv'),
            'div9_pacific_and_us',
        )
        self.assertEqual(
            process._extract_division_from_shard_path('/tmp/2022_36.csv'),
            'div2_mid_atlantic',
        )
        self.assertEqual(
            process._extract_division_from_shard_path('/tmp/2022_06_p01.csv'),
            'div9_pacific_and_us',
        )
        self.assertEqual(
            process._extract_division_from_shard_path('/tmp/2022_US.csv'),
            'div9_pacific_and_us',
        )
        with self.assertRaises(ValueError):
            process._extract_division_from_shard_path(
                '/tmp/bad_division__06.csv')
        with self.assertRaises(ValueError):
            process._extract_division_from_shard_path('/tmp/unrecognized.csv')

    def test_merge_outputs_by_division(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            work_dir = os.path.join(tmp_dir, 'work')
            out_dir = os.path.join(tmp_dir, 'out')
            os.makedirs(work_dir)
            os.makedirs(out_dir)

            shards = [
                ('div1_new_england__09', 'dcid:geoId/09,dcid:sv1,2022,10,\n'),
                ('div1_new_england__25', 'dcid:geoId/25,dcid:sv1,2022,20,\n'),
                ('div9_pacific_and_us__06_p00',
                 'dcid:geoId/06,dcid:sv2,2022,30,\n'),
                ('div9_pacific_and_us__US',
                 'dcid:country/USA,dcid:sv2,2022,40,\n'),
            ]
            completed = []
            for stem, row_line in shards:
                prefix = os.path.join(work_dir, stem)
                with open(f'{prefix}.csv', 'w', encoding='utf-8') as fp:
                    fp.write(
                        'observationAbout,variableMeasured,observationDate,'
                        'value,unit\n' + row_line)
                with open(f'{prefix}.tmcf', 'w', encoding='utf-8') as fp:
                    fp.write(f'Node: E:{stem}->E0\n'
                             f'observationAbout: C:{stem}->observationAbout\n'
                             'typeOf: dcs:StatVarObservation\n')
                completed.append((f'/in/{stem}.csv', prefix, f'{prefix}_c.csv'))

            out_prefix = os.path.join(out_dir, 'us_economic_census')
            div_rows = process.merge_outputs_by_division(completed, out_prefix)
            self.assertEqual(
                list(div_rows.items()),
                [('div1_new_england', 2), ('div9_pacific_and_us', 2)],
            )

            for div_id, expected_places in (
                ('div1_new_england', ('dcid:geoId/09', 'dcid:geoId/25')),
                ('div9_pacific_and_us', ('dcid:geoId/06', 'dcid:country/USA')),
            ):
                csv_path = f'{out_prefix}_{div_id}.csv'
                tmcf_path = f'{out_prefix}_{div_id}.tmcf'
                self.assertTrue(os.path.exists(csv_path))
                self.assertTrue(os.path.exists(tmcf_path))
                with open(csv_path, 'r', encoding='utf-8') as fp:
                    csv_text = fp.read()
                for place in expected_places:
                    self.assertIn(place, csv_text)
                with open(tmcf_path, 'r', encoding='utf-8') as fp:
                    tmcf_text = fp.read()
                expected_stem = f'us_economic_census_{div_id}'
                self.assertIn(f'Node: E:{expected_stem}->E0', tmcf_text)
                self.assertIn(f'C:{expected_stem}->observationAbout', tmcf_text)

    def test_manifest_division_inputs_match_census_divisions(self):
        manifest_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     'manifest.json')
        with open(manifest_path, 'r', encoding='utf-8') as fp:
            manifest = json.load(fp)
        spec = manifest['import_specifications'][0]
        inputs = spec['import_inputs']
        self.assertEqual(len(inputs), len(process.CENSUS_DIVISIONS))
        for idx, (entry,
                  div_id) in enumerate(zip(inputs, process.CENSUS_DIVISIONS)):
            self.assertEqual(entry['template_mcf'],
                             f'output/us_economic_census_{div_id}.tmcf')
            self.assertEqual(entry['cleaned_csv'],
                             f'output/us_economic_census_{div_id}.csv')
            expected_node_mcf = ([
                'output/us_economic_census_stat_vars*.mcf', 'provenance.mcf'
            ] if idx == 0 else 'output/us_economic_census_stat_vars*.mcf')
            self.assertEqual(entry['node_mcf'], expected_node_mcf)

    def test_dedup_mcf_blocks_to_file(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            m1 = os.path.join(tmp_dir, 's1.mcf')
            m2 = os.path.join(tmp_dir, 's2.mcf')
            dst = os.path.join(tmp_dir, 'dedup.mcf')
            with open(m1, 'w', encoding='utf-8') as fp:
                fp.write('# comment\n\n'
                         'Node: dcid:sv_existing\n'
                         'typeOf: StatisticalVariable\n\n'
                         'Node: dcid:sv_new_1\n'
                         'typeOf: StatisticalVariable\n')
            with open(m2, 'w', encoding='utf-8') as fp:
                fp.write('Node: dcid:sv_new_1\n'
                         'typeOf: StatisticalVariable\n\n'
                         'Node: dcid:sv_new_2\n'
                         'typeOf: StatisticalVariable\n')
            total_unique, written = process._dedup_mcf_blocks_to_file(
                [m1, m2], dst, exclude_dcids={'sv_existing'})
            self.assertEqual((total_unique, written), (3, 2))
            with open(dst, 'r', encoding='utf-8') as fp:
                out = fp.read()
            self.assertIn('sv_new_1', out)
            self.assertIn('sv_new_2', out)
            self.assertNotIn('sv_existing', out)

    def test_collect_unmapped_naics_codes_and_dcid_validation(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            s1 = os.path.join(tmp_dir, 'div1_new_england__25.csv')
            with open(s1, 'w', encoding='utf-8') as fp:
                fp.write('YEAR,LOCATION_DCID,NAICS,TYPOP,TAXSTAT,ESTAB\n'
                         '2022,dcid:geoId/25,21,TYPOP_0,TAXSTAT_00,10\n'
                         '2022,dcid:geoId/25,423120,TYPOP_0,TAXSTAT_00,20\n'
                         '2022,dcid:geoId/25,4245906,TYPOP_0,TAXSTAT_00,30\n'
                         '2022,dcid:geoId/25,5162101,TYPOP_0,TAXSTAT_00,40\n'
                         '2022,dcid:geoId/25,4245906,TYPOP_0,TAXSTAT_00,50\n')
            unmapped = process._collect_unmapped_naics_codes([s1])
            self.assertEqual(unmapped, ['4245906', '5162101'])

            extra_json = os.path.join(tmp_dir, 'extra_naics.json')
            with open(extra_json, 'w', encoding='utf-8') as fp:
                json.dump(unmapped, fp)
            # Run a tiny probe script via _PASS1_SUBPROCESS_SCRIPT (without
            # invoking stat_var_processor.py) to verify get_statvar_dcid emits
            # clean slash-free DCIDs for 7-digit NAICS codes.
            probe = os.path.join(tmp_dir, 'probe_dcid.py')
            with open(probe, 'w', encoding='utf-8') as fp:
                fp.write('from statvar_dcid_generator import get_statvar_dcid\n'
                         'print(get_statvar_dcid({\n'
                         '  "populationType": "dcs:USCEstablishment",\n'
                         '  "measuredProperty": "dcs:count",\n'
                         '  "statType": "dcs:measuredValue",\n'
                         '  "naics": "dcid:NAICS/4245906",\n'
                         '  "payrollStatus": "dcs:WithPayroll",\n'
                         '}))\n')
            res = subprocess.run(
                [
                    sys.executable,
                    '-c',
                    process._PASS1_SUBPROCESS_SCRIPT,
                    process._REPO_ROOT,
                    probe,
                    extra_json,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(res.stdout.strip(),
                             'Count_Establishment_NAICS4245906_WithPayroll')

        process._validate_statvar_dcids(
            {'Count_Establishment_NAICS4245906_WithPayroll', 'dc/abc123'})
        with self.assertRaisesRegex(RuntimeError, 'malformed StatVar DCID'):
            process._validate_statvar_dcids(
                {'Count_USCEstablishment_NAICS/4245906_WithPayroll'})


if __name__ == '__main__':
    unittest.main()
