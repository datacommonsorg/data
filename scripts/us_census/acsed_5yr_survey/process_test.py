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
"""Unit tests for ACSED5YrSurvey transformation and config consistency."""

import csv
import glob
import io
import json
import os
import tempfile
import unittest
from xml.sax import saxutils
import zipfile

from scripts.us_census.acsed_5yr_survey import process

_IMPORT_DIR = os.path.dirname(os.path.abspath(__file__))


def _build_xlsx_bytes(
    sheets: list[list[tuple[str, str]]],
    inline_strings: bool = False,
) -> bytes:
    """Builds a minimal valid OOXML .xlsx archive in memory for testing."""
    shared_strings: list[str] = []
    shared_index: dict[str, int] = {}

    def _get_ss_idx(text: str) -> int:
        if text not in shared_index:
            shared_index[text] = len(shared_strings)
            shared_strings.append(text)
        return shared_index[text]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, rows in enumerate(sheets, start=1):
            row_xml_parts = []
            for r_num, (col_a, col_b) in enumerate(rows, start=1):
                cells_xml = []
                for col_letter, val in (('A', col_a), ('B', col_b)):
                    ref = f'{col_letter}{r_num}'
                    if inline_strings:
                        cells_xml.append(
                            f'<c r="{ref}" t="inlineStr">'
                            f'<is><t>{saxutils.escape(val)}</t></is></c>')
                    else:
                        ss_i = _get_ss_idx(val)
                        cells_xml.append(
                            f'<c r="{ref}" t="s"><v>{ss_i}</v></c>')
                row_xml_parts.append(
                    f'<row r="{r_num}">{"".join(cells_xml)}</row>')
            sheet_xml = ('<?xml version="1.0" encoding="UTF-8"?>'
                         '<worksheet xmlns="http://schemas.openxmlformats.org/'
                         'spreadsheetml/2006/main"><sheetData>'
                         f'{"".join(row_xml_parts)}'
                         '</sheetData></worksheet>')
            zf.writestr(f'xl/worksheets/sheet{idx}.xml', sheet_xml)

        if not inline_strings:
            si_xml = ''.join(
                f'<si><t>{saxutils.escape(s)}</t></si>' for s in shared_strings)
            ss_xml = ('<?xml version="1.0" encoding="UTF-8"?>'
                      '<sst xmlns="http://schemas.openxmlformats.org/'
                      'spreadsheetml/2006/main">'
                      f'{si_xml}</sst>')
            zf.writestr('xl/sharedStrings.xml', ss_xml)

    return buf.getvalue()


def _make_era_layout_rows(era: str) -> dict[str, list[tuple[str, str]]]:
    """Generates representative RecordLayouts rows for 2017, 2019, or 2024."""
    cdp02_rows: list[tuple[str, str]] = [
        ('Variable Name', 'Variable Description'),
    ]

    def _add(rows: list[tuple[str, str]], base: str, suffixes: tuple[str, ...],
             desc: str) -> None:
        for suf in suffixes:
            rows.append((f'{base}{suf}', desc))

    all_four = ('est', 'moe', 'pct', 'pctmoe')
    est_moe = ('est', 'moe')
    pct_only = ('pct', 'pctmoe')

    # HOUSEHOLDS BY TYPE (shifted in 2019 and renamed in 2020+).
    if era == '2017':
        _add(cdp02_rows, 'CDP02_3', all_four,
             'Estimate; 105; HOUSEHOLDS BY TYPE; Married-couple family')
        _add(
            cdp02_rows, 'CDP02_4', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Married-couple family; '
            'With own children of the householder under 18 years')
        _add(
            cdp02_rows, 'CDP02_5', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Male householder, no wife '
            'present, family')
        _add(
            cdp02_rows, 'CDP02_7', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Female householder, no '
            'husband present, family')
    elif era == '2019':
        _add(cdp02_rows, 'CDP02_2', all_four,
             'Estimate; 105; HOUSEHOLDS BY TYPE; Married-couple family')
        _add(cdp02_rows, 'CDP02_3', all_four,
             'Estimate; 105; HOUSEHOLDS BY TYPE; Cohabiting couple household')
        _add(
            cdp02_rows, 'CDP02_4', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Male householder, no '
            'spouse/partner present')
        _add(
            cdp02_rows, 'CDP02_5', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Male householder, no '
            'spouse/partner present; Living alone')
        _add(
            cdp02_rows, 'CDP02_8', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Female householder, no '
            'spouse/partner present')
    elif era == '2024':
        _add(cdp02_rows, 'CDP02_2', all_four,
             'Estimate; 105; HOUSEHOLDS BY TYPE; Married-couple household')
        _add(cdp02_rows, 'CDP02_3', all_four,
             'Estimate; 105; HOUSEHOLDS BY TYPE; Cohabiting couple household')
        _add(
            cdp02_rows, 'CDP02_4', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Male householder, no '
            'spouse/partner present')
        _add(
            cdp02_rows, 'CDP02_8', all_four,
            'Estimate; 105; HOUSEHOLDS BY TYPE; Female householder, no '
            'spouse/partner present')
    else:
        raise ValueError(f'Unknown test era: {era}')

    # DISABILITY STATUS and a distractor sub-row.
    _add(
        cdp02_rows, 'CDP02_35', all_four,
        'Estimate; 105; DISABILITY STATUS OF THE CIVILIAN '
        'NONINSTITUTIONALIZED POPULATION; Total Civilian '
        'Noninstitutionalized Population; With a disability')
    _add(
        cdp02_rows, 'CDP02_36', all_four,
        'Estimate; 105; DISABILITY STATUS OF THE CIVILIAN '
        'NONINSTITUTIONALIZED POPULATION; Under 18 years; With a disability')

    # LANGUAGE SPOKEN AT HOME (shifted +1 in 2020+).
    lang_offset = 1 if era == '2024' else 0
    _add(
        cdp02_rows, f'CDP02_{53 + lang_offset}', all_four,
        'Estimate; 105; LANGUAGE SPOKEN AT HOME; Population 5 years and over; '
        'English only')
    _add(
        cdp02_rows, f'CDP02_{54 + lang_offset}', all_four,
        'Estimate; 105; LANGUAGE SPOKEN AT HOME; Population 5 years and over; '
        'Language other than English')
    _add(
        cdp02_rows, f'CDP02_{55 + lang_offset}', all_four,
        'Estimate; 105; LANGUAGE SPOKEN AT HOME; Population 5 years and over; '
        'Language other than English; Speak English less than "very well"')

    cdp03_rows: list[tuple[str, str]] = [
        ('Variable Name', 'Variable Description'),
    ]
    _add(
        cdp03_rows, 'CDP03_12', est_moe,
        'Estimate; 105; INCOME AND BENEFITS (IN 2024 INFLATION-ADJUSTED '
        'DOLLARS); Total households; Median household income (dollars)')
    _add(
        cdp03_rows, 'CDP03_24', all_four,
        'Estimate; 105; INCOME AND BENEFITS (IN 2024 INFLATION-ADJUSTED '
        'DOLLARS); Total households; With Food Stamp/SNAP benefits in the '
        'past 12 months')
    _add(
        cdp03_rows, 'CDP03_36', est_moe,
        'Estimate; 105; INCOME AND BENEFITS (IN 2024 INFLATION-ADJUSTED '
        'DOLLARS); Families; Median family income (dollars)')
    _add(
        cdp03_rows, 'CDP03_46', all_four,
        'Estimate; 105; HEALTH INSURANCE COVERAGE; Civilian '
        'noninstitutionalized population; With health insurance coverage')
    _add(
        cdp03_rows, 'CDP03_49', all_four,
        'Estimate; 105; HEALTH INSURANCE COVERAGE; Civilian '
        'noninstitutionalized population; No health insurance coverage')
    _add(
        cdp03_rows, 'CDP03_69', pct_only,
        'Percent; 105; PERCENTAGE OF FAMILIES AND PEOPLE WHOSE INCOME IN THE '
        'PAST 12 MONTHS IS BELOW THE POVERTY LEVEL; All families')

    cdp04_rows: list[tuple[str, str]] = [
        ('Variable Name', 'Variable Description'),
    ]
    _add(
        cdp04_rows, 'CDP04_46', all_four,
        'Estimate; 105; HOUSING TENURE; Occupied housing units; '
        'Owner-occupied')
    _add(
        cdp04_rows, 'CDP04_47', all_four,
        'Estimate; 105; HOUSING TENURE; Occupied housing units; '
        'Renter-occupied')

    pdp02_rows: list[tuple[str, str]] = [
        ('Variable Name', 'Variable Description'),
    ]
    _add(
        pdp02_rows, 'PDP02_30', all_four,
        'Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        'Less than 9th grade')
    _add(
        pdp02_rows, 'PDP02_31', all_four,
        'Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        '9th to 12th grade, no diploma')
    _add(
        pdp02_rows, 'PDP02_32', all_four,
        'Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        'High school graduate (includes equivalency)')
    _add(
        pdp02_rows, 'PDP02_33', all_four,
        'Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        'Some college, no degree')
    _add(
        pdp02_rows, 'PDP02_34', all_four,
        "Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; "
        "Associate's degree")
    _add(
        pdp02_rows, 'PDP02_35', all_four,
        "Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; "
        "Bachelor's degree")
    _add(
        pdp02_rows, 'PDP02_36', all_four,
        'Estimate; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        'Graduate or professional degree')
    pct_prefix = 'Percent ' if era == '2017' else ''
    _add(
        pdp02_rows, 'PDP02_37', pct_only,
        f'Percent; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        f'{pct_prefix}high school graduate or higher')
    _add(
        pdp02_rows, 'PDP02_38', pct_only,
        f'Percent; 205; EDUCATIONAL ATTAINMENT; Population 25 years and over; '
        f"{pct_prefix}bachelor's degree or higher")

    pdp03_rows: list[tuple[str, str]] = [
        ('Variable Name', 'Variable Description'),
    ]
    _add(
        pdp03_rows, 'PDP03_2', all_four,
        'Estimate; 205; EMPLOYMENT STATUS; Population 16 years and over; '
        'In labor force')
    _add(
        pdp03_rows, 'PDP03_7', all_four,
        'Estimate; 205; EMPLOYMENT STATUS; Population 16 years and over; '
        'Not in labor force')
    _add(
        pdp03_rows, 'PDP03_27', all_four,
        'Estimate; 205; OCCUPATION; Civilian employed population 16 years '
        'and over; Management, business, science, and arts occupations')
    _add(
        pdp03_rows, 'PDP03_28', all_four,
        'Estimate; 205; OCCUPATION; Civilian employed population 16 years '
        'and over; Service occupations')
    _add(
        pdp03_rows, 'PDP03_29', all_four,
        'Estimate; 205; OCCUPATION; Civilian employed population 16 years '
        'and over; Sales and office occupations')
    _add(
        pdp03_rows, 'PDP03_30', all_four,
        'Estimate; 205; OCCUPATION; Civilian employed population 16 years '
        'and over; Natural resources, construction, and maintenance '
        'occupations')
    _add(
        pdp03_rows, 'PDP03_31', all_four,
        'Estimate; 205; OCCUPATION; Civilian employed population 16 years '
        'and over; Production, transportation, and material moving '
        'occupations')

    return {
        'CDP02': cdp02_rows,
        'CDP03': cdp03_rows,
        'CDP04': cdp04_rows,
        'PDP02': pdp02_rows,
        'PDP03': pdp03_rows,
    }


def _parse_tmcf_blocks(tmcf_path: str) -> list[dict[str, str]]:
    """Parses blank-line-separated TMCF node blocks into property dicts."""
    with open(tmcf_path, encoding='utf-8') as f:
        text = f.read().strip()
    blocks: list[dict[str, str]] = []
    for raw_block in text.split('\n\n'):
        props: dict[str, str] = {}
        for line in raw_block.splitlines():
            key, val = line.split(':', 1)
            props[key.strip()] = val.strip()
        blocks.append(props)
    return blocks


class GeoIdParsingTest(unittest.TestCase):
    """Tests NCES GeoId to Data Commons school district DCID conversion."""

    def test_valid_geoids(self):
        self.assertEqual(process.parse_geo_dcid('9700000US0622710'),
                         'dcid:geoId/sch0622710')
        self.assertEqual(process.parse_geo_dcid(' 97000US7200030 '),
                         'dcid:geoId/sch7200030')

    def test_invalid_geoids_raise(self):
        for bad in ('0622710', '9700000US', '9700000US06ABC', ''):
            with self.assertRaises(ValueError):
                process.parse_geo_dcid(bad)


class NumericCleaningTest(unittest.TestCase):
    """Tests strict numeric normalization and Census placeholder clearing."""

    def test_valid_numbers_preserved_without_commas(self):
        self.assertEqual(process.clean_numeric_value('0'), '0')
        self.assertEqual(process.clean_numeric_value(' 205720 '), '205720')
        self.assertEqual(process.clean_numeric_value('31.8'), '31.8')
        self.assertEqual(process.clean_numeric_value('20.0'), '20.0')
        self.assertEqual(process.clean_numeric_value('1,234,567.5'),
                         '1234567.5')
        self.assertEqual(process.clean_numeric_value('-4.2'), '-4.2')

    def test_non_numeric_placeholders_cleared(self):
        for token in ('', '  ', '-', '**', '***', '(X)', 'N', '250,000+',
                      '2,500-', 'NaN', 'inf', '1,23', 'N/A'):
            self.assertEqual(process.clean_numeric_value(token), '')


class RecordLayoutResolutionTest(unittest.TestCase):
    """Tests RecordLayouts.xlsx parsing and dynamic concept resolution."""

    def test_resolve_2017_per_table_sheets(self):
        era_rows = _make_era_layout_rows('2017')
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()),
                                       inline_strings=False)
        layout = process.read_record_layout_xlsx(xlsx_bytes)
        col_map = process.resolve_year_column_map(layout, 2017)

        self.assertEqual(col_map['CDP02']['CDP02_3est'],
                         'household_married_couple_count')
        self.assertEqual(col_map['CDP02']['CDP02_5est'],
                         'household_single_father_count')
        self.assertEqual(col_map['CDP02']['CDP02_7est'],
                         'household_single_mother_count')
        self.assertEqual(col_map['CDP02']['CDP02_53est'],
                         'child_lang_english_only_count')
        self.assertEqual(col_map['PDP02']['PDP02_37pct'],
                         'parent_edu_high_school_or_higher_percent')
        resolved_canonical = sorted(
            v for tbl_map in col_map.values() for v in tbl_map.values())
        self.assertEqual(resolved_canonical,
                         list(process.CANONICAL_VALUE_COLUMNS))

    def test_resolve_2019_reorganized_households(self):
        era_rows = _make_era_layout_rows('2019')
        combined = [row for rows in era_rows.values() for row in rows]
        xlsx_bytes = _build_xlsx_bytes([combined], inline_strings=False)
        layout = process.read_record_layout_xlsx(xlsx_bytes)
        col_map = process.resolve_year_column_map(layout, 2019)

        self.assertEqual(col_map['CDP02']['CDP02_2est'],
                         'household_married_couple_count')
        self.assertEqual(col_map['CDP02']['CDP02_4est'],
                         'household_single_father_count')
        self.assertEqual(col_map['CDP02']['CDP02_8est'],
                         'household_single_mother_count')
        self.assertNotIn('CDP02_3est', col_map['CDP02'])
        self.assertNotIn('CDP02_5est', col_map['CDP02'])
        self.assertEqual(col_map['PDP02']['PDP02_37pct'],
                         'parent_edu_high_school_or_higher_percent')

    def test_resolve_2024_inline_strings_and_language_shift(self):
        era_rows = _make_era_layout_rows('2024')
        combined = [row for rows in era_rows.values() for row in rows]
        xlsx_bytes = _build_xlsx_bytes([combined], inline_strings=True)
        layout = process.read_record_layout_xlsx(xlsx_bytes)
        col_map = process.resolve_year_column_map(layout, 2024)

        self.assertEqual(col_map['CDP02']['CDP02_2est'],
                         'household_married_couple_count')
        self.assertEqual(col_map['CDP02']['CDP02_54est'],
                         'child_lang_english_only_count')
        self.assertEqual(
            col_map['CDP02']['CDP02_56pctmoe'],
            'child_lang_speak_english_less_than_very_well_percent_moe')

    def test_missing_concept_raises(self):
        era_rows = _make_era_layout_rows('2024')
        era_rows['CDP04'] = [
            row for row in era_rows['CDP04']
            if not row[0].startswith('CDP04_47')
        ]
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()))
        layout = process.read_record_layout_xlsx(xlsx_bytes)
        with self.assertRaisesRegex(ValueError, 'housing_renter_occupied'):
            process.resolve_year_column_map(layout, 2024)

    def test_ambiguous_concept_raises(self):
        era_rows = _make_era_layout_rows('2024')
        for suf in ('est', 'moe', 'pct', 'pctmoe'):
            era_rows['CDP04'].append((
                f'CDP04_99{suf}',
                'Estimate; 105; HOUSING TENURE; Occupied housing units; '
                'Renter-occupied',
            ))
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()))
        layout = process.read_record_layout_xlsx(xlsx_bytes)
        with self.assertRaisesRegex(ValueError, 'expected 1 match, got 2'):
            process.resolve_year_column_map(layout, 2024)

    def test_empty_xlsx_raises(self):
        xlsx_bytes = _build_xlsx_bytes([[('Header', 'Desc')]])
        with self.assertRaises(ValueError):
            process.read_record_layout_xlsx(xlsx_bytes)


class ProcessingPipelineTest(unittest.TestCase):
    """Tests multi-table joining, placeholder clearing, and CSV generation."""

    def _create_year_raw_fixture(
        self,
        raw_dir: str,
        year: int,
        era: str = '2024',
    ) -> tuple[str, dict[str, str]]:
        year_dir = os.path.join(raw_dir, str(year))
        os.makedirs(year_dir, exist_ok=True)
        era_rows = _make_era_layout_rows(era)
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()),
                                       inline_strings=(era == '2024'))
        xlsx_path = os.path.join(year_dir, f'ACS-ED_{year}_RecordLayouts.xlsx')
        with open(xlsx_path, 'wb') as f:
            f.write(xlsx_bytes)

        layout = process.read_record_layout_xlsx(xlsx_bytes)
        col_map = process.resolve_year_column_map(layout, year)

        table_paths: dict[str, str] = {}
        for tbl in process.TABLE_CODES:
            pop_code = '105' if tbl.startswith('CDP') else '205'
            src_cols = sorted(col_map[tbl].keys())
            header = ['Iteration', 'GeoId', 'Geography'] + src_cols
            rows = []
            d1_vals = []
            for idx, src_col in enumerate(src_cols, start=1):
                if col_map[tbl][src_col] == 'household_median_income_dollars':
                    d1_vals.append('250,000+')
                elif col_map[tbl][
                        src_col] == 'household_median_income_dollars_moe':
                    d1_vals.append('***')
                else:
                    d1_vals.append(str(idx * 10))
            rows.append([pop_code, '9700000US0622710', 'LA Unified'] + d1_vals)

            if tbl == 'CDP02':
                d2_vals = [
                    '-' if i % 2 == 0 else '**' for i in range(len(src_cols))
                ]
                rows.append([pop_code, '9700000US0200070', 'Aleutian'] +
                            d2_vals)

            txt_path = os.path.join(
                year_dir, f'{tbl}_{pop_code}_USSchoolDistrictAll_test.txt')
            with open(txt_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.writer(f, delimiter='|', lineterminator='\n')
                writer.writerow(header)
                writer.writerows(rows)
            table_paths[tbl] = txt_path

        return xlsx_path, table_paths

    def test_load_year_rows_outer_join_and_placeholder_clearing(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')
            merged_rows, dropped = process.load_year_rows(
                2024, xlsx_path, table_paths)

        self.assertEqual(sorted(merged_rows.keys()),
                         ['dcid:geoId/sch0200070', 'dcid:geoId/sch0622710'])
        aleutian = merged_rows['dcid:geoId/sch0200070']
        self.assertEqual(aleutian['household_married_couple_count'], '')
        self.assertNotIn('housing_owner_occupied_count', aleutian)

        la = merged_rows['dcid:geoId/sch0622710']
        self.assertEqual(la['household_median_income_dollars'], '')
        self.assertEqual(la['household_median_income_dollars_moe'], '')
        self.assertTrue(la['housing_owner_occupied_count'].isdigit())
        self.assertEqual(dropped['250,000+'], 1)
        self.assertEqual(dropped['***'], 1)
        self.assertGreater(dropped['-'], 0)
        self.assertGreater(dropped['**'], 0)

    def test_load_year_rows_missing_geoid_column_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')
            with open(table_paths['CDP04'], 'w', encoding='utf-8') as f:
                f.write('Iteration|Geography\n105|LA\n')
            with self.assertRaisesRegex(ValueError,
                                        'Missing required "GeoId" column'):
                process.load_year_rows(2024, xlsx_path, table_paths)

    def test_load_year_rows_missing_column_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')
            with open(table_paths['CDP04'], 'w', encoding='utf-8') as f:
                f.write('Iteration|GeoId|Geography\n105|9700000US0622710|LA\n')
            with self.assertRaisesRegex(ValueError, 'Missing expected columns'):
                process.load_year_rows(2024, xlsx_path, table_paths)

    def test_run_processing_writes_single_sorted_wide_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_csv = os.path.join(tmp, 'output', 'acsed_5yr_output.csv')
            self._create_year_raw_fixture(raw_dir, 2024, era='2024')
            self._create_year_raw_fixture(raw_dir, 2017, era='2017')
            # Metadata/error subdirectories and extra non-data files archived
            # for GCS must not interfere with year discovery or layout lookup.
            os.makedirs(os.path.join(raw_dir, 'metadata'))
            with open(os.path.join(raw_dir, 'metadata',
                                   'dataset_dropdown.json'),
                      'w',
                      encoding='utf-8') as f:
                f.write('{}')
            os.makedirs(os.path.join(raw_dir, 'errors'))
            with open(
                    os.path.join(raw_dir, 'errors',
                                 '2024_CDP02_105.zip.attempt_1.error'),
                    'wb') as f:
                f.write(b'503')
            with open(os.path.join(raw_dir, '2024', '00_Codebook.xlsx'),
                      'wb') as f:
                f.write(b'not-a-record-layout')

            counts = process.run_processing(raw_dir=raw_dir, output_csv=out_csv)
            self.assertEqual(counts, {2017: 2, 2024: 2})

            with open(out_csv, encoding='utf-8', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(
                list(rows[0].keys()),
                ['geo_dcid', 'year'] + list(process.CANONICAL_VALUE_COLUMNS),
            )
            self.assertEqual(
                [(r['year'], r['geo_dcid']) for r in rows],
                [
                    ('2017', 'dcid:geoId/sch0200070'),
                    ('2017', 'dcid:geoId/sch0622710'),
                    ('2024', 'dcid:geoId/sch0200070'),
                    ('2024', 'dcid:geoId/sch0622710'),
                ],
            )
            # Outer-joined columns absent for Aleutian serialize as empty cells.
            self.assertEqual(rows[0]['housing_owner_occupied_count'], '')

    def test_run_processing_matches_checked_in_test_data(self):
        raw_dir = os.path.join(_IMPORT_DIR, 'test_data', 'input')
        expected_csv = os.path.join(_IMPORT_DIR, 'test_data',
                                    'acsed_5yr_output.csv')
        with tempfile.TemporaryDirectory() as tmp:
            out_csv = os.path.join(tmp, 'acsed_5yr_output.csv')
            counts = process.run_processing(raw_dir=raw_dir, output_csv=out_csv)
            self.assertEqual(counts, {2017: 3, 2024: 1})
            with (
                    open(out_csv, encoding='utf-8') as actual_f,
                    open(expected_csv, encoding='utf-8') as expected_f,
            ):
                self.assertEqual(actual_f.read(), expected_f.read())


class ImportConfigConsistencyTest(unittest.TestCase):
    """Validates alignment across process.py, TMCF, goldens, and manifest."""

    def test_canonical_column_count(self):
        self.assertEqual(len(process.CONCEPT_SPECS), 31)
        self.assertEqual(len(process.CANONICAL_VALUE_COLUMNS), 114)

    def test_tmcf_golden_and_test_fixture_match_canonical_columns(self):
        tmcf_path = os.path.join(_IMPORT_DIR, 'acsed_5yr_output.tmcf')
        blocks = _parse_tmcf_blocks(tmcf_path)
        self.assertEqual(len(blocks), 114)

        tmcf_cols: list[str] = []
        tmcf_sv_units: dict[str, str] = {}
        for idx, block in enumerate(blocks):
            self.assertEqual(block['Node'], f'E:acsed_5yr_output->E{idx}')
            self.assertEqual(block['typeOf'], 'dcs:StatVarObservation')
            self.assertEqual(block['observationAbout'],
                             'C:acsed_5yr_output->geo_dcid')
            self.assertEqual(block['observationDate'],
                             'C:acsed_5yr_output->year')
            self.assertEqual(block['measurementMethod'],
                             'dcs:CensusACS5yrSurveyEducationTabulation')
            val_ref = block['value']
            self.assertTrue(val_ref.startswith('C:acsed_5yr_output->'))
            col = val_ref.removeprefix('C:acsed_5yr_output->')
            tmcf_cols.append(col)

            sv_ref = block['variableMeasured']
            self.assertTrue(sv_ref.startswith('dcid:'))
            dcid = sv_ref.removeprefix('dcid:')
            if col.endswith(('_dollars', '_dollars_moe')):
                self.assertEqual(block.get('unit'), 'dcs:USDollar')
                tmcf_sv_units[dcid] = '[USDollar]'
            else:
                self.assertNotIn('unit', block)
                tmcf_sv_units[dcid] = '[]'

        self.assertEqual(tmcf_cols, list(process.CANONICAL_VALUE_COLUMNS))
        self.assertEqual(len(tmcf_sv_units), 114)

        golden_path = os.path.join(_IMPORT_DIR, 'golden_data',
                                   'golden_summary_report.csv')
        with open(golden_path, encoding='utf-8', newline='') as f:
            golden_rows = list(csv.DictReader(f))
        self.assertEqual(len(golden_rows), 114)
        self.assertEqual(
            {r['StatVar']: r['Units'] for r in golden_rows},
            tmcf_sv_units,
        )
        for row in golden_rows:
            self.assertEqual(row['MinDate'], '2012')
            self.assertEqual(row['MeasurementMethods'],
                             '[CensusACS5yrSurveyEducationTabulation]')

        fixture_path = os.path.join(_IMPORT_DIR, 'test_data',
                                    'acsed_5yr_output.csv')
        with open(fixture_path, encoding='utf-8', newline='') as f:
            reader = csv.reader(f)
            header = next(reader)
            rows = list(reader)
        self.assertEqual(
            header,
            ['geo_dcid', 'year'] + list(process.CANONICAL_VALUE_COLUMNS),
        )
        self.assertEqual(len(rows), 4)
        for row in rows:
            for cell in row[2:]:
                self.assertEqual(cell, process.clean_numeric_value(cell))

    def test_manifest_and_validation_config_valid(self):
        manifest_path = os.path.join(_IMPORT_DIR, 'manifest.json')
        with open(manifest_path, encoding='utf-8') as f:
            manifest = json.load(f)
        specs = manifest['import_specifications']
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec['import_name'], 'ACSED5YrSurvey')
        self.assertEqual(spec['scripts'], ['download.py', 'process.py'])
        for script_cmd in spec['scripts']:
            self.assertTrue(
                os.path.exists(os.path.join(_IMPORT_DIR,
                                            script_cmd.split()[0])))
        self.assertEqual(
            spec['import_inputs'],
            [{
                'template_mcf': 'acsed_5yr_output.tmcf',
                'cleaned_csv': 'output/acsed_5yr_output.csv',
            }],
        )
        self.assertTrue(
            os.path.exists(os.path.join(_IMPORT_DIR, 'acsed_5yr_output.tmcf')))
        for src in spec['source_files']:
            if '*' not in src:
                self.assertTrue(
                    os.path.exists(os.path.join(_IMPORT_DIR, src)),
                    f'Missing source_file referenced in manifest: {src}',
                )

        # Verify raw_input_files source_files globs capture data, metadata,
        # non-data, and error artifacts as regular files (never directories).
        raw_patterns = [
            src for src in spec['source_files']
            if src.startswith('raw_input_files/')
        ]
        sample_rel_files = {
            'raw_input_files/2024/CDP02_105_USSchoolDistrictAll_1.txt',
            'raw_input_files/2024/ACS-ED_2024_RecordLayouts.xlsx',
            'raw_input_files/2024/ReadMe_2024.pdf',
            'raw_input_files/2024/notes.html',
            'raw_input_files/2024/README',
            'raw_input_files/metadata/dataset_dropdown.json',
            'raw_input_files/metadata/2024_CDP02_105_export.json',
            'raw_input_files/errors/dataset_dropdown.json.attempt_1.error',
            'raw_input_files/errors/2024_CDP02_105.zip.attempt_1.error',
            'raw_input_files/errors/2024_CDP02_105.zip.error',
        }
        with tempfile.TemporaryDirectory() as tmp:
            for rel in sample_rel_files:
                full = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, 'wb') as f:
                    f.write(b'x')
            matched = {
                os.path.relpath(p, tmp)
                for pat in raw_patterns
                for p in glob.glob(os.path.join(tmp, pat), recursive=True)
            }
            self.assertEqual(matched, sample_rel_files)
            for rel in matched:
                self.assertTrue(os.path.isfile(os.path.join(tmp, rel)))

        val_cfg_path = os.path.join(_IMPORT_DIR, spec['validation_config_file'])
        with open(val_cfg_path, encoding='utf-8') as f:
            val_cfg = json.load(f)
        self.assertEqual(val_cfg['schema_version'], '1.0')
        rules_by_id = {r['rule_id']: r for r in val_cfg['rules']}
        self.assertIn('check_goldens_summary_report', rules_by_id)
        golden_rel = rules_by_id['check_goldens_summary_report']['params'][
            'golden_files']
        # Cloud Batch saves merged_validation_config.json 4 levels under the
        # import directory: <import_name>/<version>/<input_prefix>/validation/.
        merged_dir = os.path.join(_IMPORT_DIR, spec['import_name'], '2026_01',
                                  'input0', 'validation')
        self.assertTrue(
            os.path.exists(
                os.path.normpath(os.path.join(merged_dir, golden_rel))))


if __name__ == '__main__':
    unittest.main()
