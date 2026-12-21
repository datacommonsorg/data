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
"""Unit tests for statvar_imports.us_bls.bls_qcew.preprocess."""

import csv
import json
from pathlib import Path
import tempfile
import unittest

from statvar_imports.us_bls.bls_qcew import preprocess


def _read_rows(path: Path) -> list[list[str]]:
    with path.open('r', encoding='utf-8', newline='') as fh:
        return list(csv.reader(fh))


class PreprocessTest(unittest.TestCase):

    def test_get_shard_prefix(self):
        self.assertEqual(preprocess.get_shard_prefix('01000'), '01')
        self.assertEqual(preprocess.get_shard_prefix('1001'), '01')
        self.assertEqual(preprocess.get_shard_prefix('US000'), 'US')
        self.assertEqual(preprocess.get_shard_prefix('C1018'), 'C1')
        self.assertEqual(preprocess.get_shard_prefix('CS104'), 'CS')
        self.assertEqual(preprocess.get_shard_prefix(' "48001" '), '48')
        self.assertEqual(preprocess.get_shard_prefix('1'), 'unknown')
        self.assertEqual(preprocess.get_shard_prefix(''), 'unknown')
        self.assertEqual(preprocess.get_shard_prefix('../etc'), 'unknown')

    def test_shard_csv_by_prefix_preserves_rows_and_handles_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / '2026.q1-q2.singlefile.csv'
            src.write_text(
                '\ufeff"area_fips","own_code","year","qtr"\n'
                '"01000","1","2026","1"\n'
                '"1001","5","2026","1"\n'
                '\n'
                '"US000","0","2026","1"\n'
                '"C1018","0","2026","2"\n',
                encoding='utf-8',
            )
            out_dir = tmp_path / 'shards'
            counts = preprocess.shard_csv_by_prefix(src, out_dir, 'quarter',
                                                    '2026')
            self.assertEqual(
                counts,
                {
                    '01_quarter_2026.csv': 2,
                    'C1_quarter_2026.csv': 1,
                    'US_quarter_2026.csv': 1,
                },
            )
            # 4-digit FIPS is kept verbatim in the row while grouped into 01.
            self.assertEqual(
                _read_rows(out_dir / '01_quarter_2026.csv'),
                [
                    ['area_fips', 'own_code', 'year', 'qtr'],
                    ['01000', '1', '2026', '1'],
                    ['1001', '5', '2026', '1'],
                ],
            )

    def test_shard_csv_by_prefix_rejects_empty_and_missing_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            empty = tmp_path / 'empty.csv'
            empty.write_text('', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'empty'):
                preprocess.shard_csv_by_prefix(empty, tmp_path / 'o1',
                                               'quarter', '2026')

            header_only = tmp_path / 'header.csv'
            header_only.write_text('area_fips,year\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'no data rows'):
                preprocess.shard_csv_by_prefix(header_only, tmp_path / 'o2',
                                               'quarter', '2026')

            no_col = tmp_path / 'nocol.csv'
            no_col.write_text('fips,year\n01000,2026\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'area_fips'):
                preprocess.shard_csv_by_prefix(no_col, tmp_path / 'o3',
                                               'quarter', '2026')

    def test_shard_csv_by_prefix_rejects_truncated_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / 'trunc.csv'
            src.write_text('year,area_fips\n2026\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Truncated row'):
                preprocess.shard_csv_by_prefix(src, tmp_path / 'out', 'annual',
                                               '2026')

    def test_shard_extracted_dir_quarter_only_and_multi_year(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            extracted = tmp_path / 'extracted'
            (extracted / 'quarter' / '2026').mkdir(parents=True)
            (extracted / 'quarter' / '2026' /
             '2026.q1-q2.singlefile.csv').write_text(
                 'area_fips,year\nUS000,2026\n', encoding='utf-8')

            out_dir = tmp_path / 'shards'
            summary_path = tmp_path / 'counters' / 'shard_summary.json'

            # Quarter-only succeeds when annual is not yet published.
            summary = preprocess.shard_extracted_dir(extracted, out_dir,
                                                     summary_path)
            self.assertEqual(summary,
                             {'quarter/2026': {
                                 'US_quarter_2026.csv': 1
                             }})
            self.assertFalse((out_dir / 'annual').exists())
            self.assertEqual(json.loads(summary_path.read_text()), summary)

            # Adding annual 2026 and quarter 2027 replaces stale shards cleanly.
            (out_dir / 'quarter' / 'stale.csv').write_text('old')
            (extracted / 'annual' / '2026').mkdir(parents=True)
            (extracted / 'annual' / '2026' /
             '2026.annual.singlefile.csv').write_text(
                 'area_fips,year\n06000,2026\n', encoding='utf-8')
            (extracted / 'quarter' / '2027').mkdir(parents=True)
            (extracted / 'quarter' / '2027' /
             '2027.q1.singlefile.csv').write_text(
                 'area_fips,year\nUS000,2027\n', encoding='utf-8')

            summary2 = preprocess.shard_extracted_dir(extracted, out_dir,
                                                      summary_path)
            self.assertEqual(
                set(summary2.keys()),
                {'quarter/2026', 'annual/2026', 'quarter/2027'},
            )
            self.assertTrue(
                (out_dir / 'annual' / '06_annual_2026.csv').is_file())
            self.assertTrue(
                (out_dir / 'quarter' / 'US_quarter_2027.csv').is_file())
            self.assertFalse((out_dir / 'quarter' / 'stale.csv').exists())

    def test_shard_extracted_dir_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            extracted = tmp_path / 'extracted'
            (extracted / 'quarter' / '2026').mkdir(parents=True)
            (extracted / 'quarter' / '2026' / 'bad.csv').write_text(
                'wrong_col\n1\n', encoding='utf-8')
            out_dir = tmp_path / 'shards'
            out_dir.mkdir()
            (out_dir / 'keep.csv').write_text('ok', encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'area_fips'):
                preprocess.shard_extracted_dir(extracted,
                                               out_dir,
                                               summary_path=None)
            self.assertEqual((out_dir / 'keep.csv').read_text(), 'ok')

    def test_shard_extracted_dir_rejects_empty_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            extracted = tmp_path / 'extracted'
            extracted.mkdir()
            with self.assertRaises(FileNotFoundError):
                preprocess.shard_extracted_dir(extracted,
                                               tmp_path / 'shards',
                                               summary_path=None)


if __name__ == '__main__':
    unittest.main()
