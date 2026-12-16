# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#           https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for NCSES demographics SEH download.py."""

import io
import os
import sys
import unittest
import zipfile

import openpyxl

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import download


def _make_xlsx_bytes(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


class DownloadTest(unittest.TestCase):

    def test_find_demographics_table_member_renumbered_2024_zip(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr(
                'nested/nsf26307-tab002-001.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-1'],
                    [
                        'Distribution of graduate students, postdoctoral '
                        'appointees, and doctorate-holding nonfaculty '
                        'researchers across science, engineering, and health '
                        'fields: 2024'
                    ],
                ]),
            )
            zf.writestr(
                'nested/nsf26307-tab002-005.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-5'],
                    [
                        'Demographic characteristics of graduate students, '
                        'postdoctoral appointees, and doctorate-holding '
                        'nonfaculty researchers in science, engineering, and '
                        'health: 2024'
                    ],
                ]),
            )
            zf.writestr(
                'nested/nsf26307-tab002-008.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-8'],
                    [
                        "Demographic characteristics of master's and doctoral "
                        'students in science, engineering, and health, by '
                        'enrollment intensity: 2024'
                    ],
                ]),
            )
        zip_buf.seek(0)
        with zipfile.ZipFile(zip_buf, 'r') as zf:
            member = download._find_demographics_table_member(zf)
        self.assertIsNotNone(member)
        self.assertEqual(os.path.basename(member.filename),
                         'nsf26307-tab002-005.xlsx')

    def test_find_demographics_table_member_legacy_2023_zip(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr(
                'nsf25317-tab002-001.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-1'],
                    [
                        'Demographic characteristics of graduate students, '
                        'postdoctoral appointees, and doctorate-holding '
                        'nonfaculty researchers in science, engineering, and '
                        'health: 2023'
                    ],
                ]),
            )
        zip_buf.seek(0)
        with zipfile.ZipFile(zip_buf, 'r') as zf:
            member = download._find_demographics_table_member(zf)
        self.assertIsNotNone(member)
        self.assertEqual(member.filename, 'nsf25317-tab002-001.xlsx')

    def test_find_demographics_table_member_skips_breakdown_table(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr(
                'nsf26307-tab002-004.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-4'],
                    [
                        'Demographic characteristics of graduate students, '
                        'postdoctoral appointees, and doctorate-holding '
                        'nonfaculty researchers in science, engineering, and '
                        'health, by institution type: 2024'
                    ],
                ]),
            )
            zf.writestr(
                'nsf26307-tab002-005.xlsx',
                _make_xlsx_bytes([
                    ['Table 2-5'],
                    [
                        'Demographic characteristics of graduate students, '
                        'postdoctoral appointees, and doctorate-holding '
                        'nonfaculty researchers in science, engineering, and '
                        'health: 2024'
                    ],
                ]),
            )
        zip_buf.seek(0)
        with zipfile.ZipFile(zip_buf, 'r') as zf:
            member = download._find_demographics_table_member(zf)
        self.assertIsNotNone(member)
        self.assertEqual(member.filename, 'nsf26307-tab002-005.xlsx')

    def test_find_demographics_table_member_missing(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('nsf26307-tab001-001.xlsx',
                        _make_xlsx_bytes([['Table 1-1'], ['Unrelated table']]))
        zip_buf.seek(0)
        with zipfile.ZipFile(zip_buf, 'r') as zf:
            self.assertIsNone(download._find_demographics_table_member(zf))


if __name__ == '__main__':
    unittest.main()
