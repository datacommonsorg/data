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
"""Unit tests for the ACSED5YrSurvey downloader and RecordLayouts normalizer."""

import csv
import io
import json
import os
import tempfile
import unittest
from unittest import mock
from xml.sax import saxutils
import zipfile

import requests

from statvar_imports.us_census.acsed_5yr_survey import download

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
    """Generates representative RecordLayouts rows for 2017, 2019, or 2024.

    Includes distractors (e.g., cohabiting households, living alone, sub-rows
    with own children) and reproduces known Census variable renumbering shifts.
    """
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


def _make_mock_response(
    status_code: int = 200,
    content: bytes = b'',
    json_data: object = None,
) -> mock.MagicMock:
    """Creates a mock requests.Response object."""
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    if json_data is not None:
        raw = json.dumps(json_data).encode('utf-8')
        resp.content = raw
        resp.text = raw.decode('utf-8')
        resp.json.return_value = json_data
    else:
        resp.content = content
        resp.text = content.decode('utf-8', errors='replace')
        resp.json.side_effect = ValueError('Not JSON')
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(
            f'HTTP {status_code}', response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class YearDiscoveryTest(unittest.TestCase):
    """Tests NCES DatasetDropdown HTML parsing and year range discovery."""

    def test_parse_available_years_html_sorted_and_future_years(self):
        html = ('<select>'
                '<option value="acsProfile/2027">2023-2027</option>'
                '<option value="acsProfile/2012">2008-2012</option>'
                '<option value="acsProfile/2024">2020-2024</option>'
                '<option value="acsProfile/2024">2020-2024 duplicate</option>'
                "<option value='acsProfile/2009'>2005-2009</option>"
                '</select>')
        self.assertEqual(
            download.parse_available_years_html(html),
            [2009, 2012, 2024, 2027],
        )

    def test_parse_available_years_html_empty_raises(self):
        with self.assertRaises(ValueError):
            download.parse_available_years_html('<select></select>')

    def test_discover_available_years_filters_range(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'dropdownHtml': ('<option value="acsProfile/2009"></option>'
                                 '<option value="acsProfile/2011"></option>'
                                 '<option value="acsProfile/2012"></option>'
                                 '<option value="acsProfile/2017"></option>'
                                 '<option value="acsProfile/2024"></option>'
                                 '<option value="acsProfile/2027"></option>')
            },
        )
        self.assertEqual(
            download.discover_available_years(session,
                                              start_year=2012,
                                              end_year=0),
            [2012, 2017, 2024, 2027],
        )
        self.assertEqual(
            download.discover_available_years(session,
                                              start_year=2012,
                                              end_year=2024),
            [2012, 2017, 2024],
        )

    def test_discover_available_years_missing_dropdown_raises(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(200, json_data={})
        with self.assertRaises(ValueError):
            download.discover_available_years(session)


class GeoIdParsingTest(unittest.TestCase):
    """Tests NCES GeoId to Data Commons school district DCID conversion."""

    def test_valid_geoids(self):
        self.assertEqual(download.parse_geo_dcid('9700000US0622710'),
                         'dcid:geoId/sch0622710')
        self.assertEqual(download.parse_geo_dcid(' 97000US7200030 '),
                         'dcid:geoId/sch7200030')

    def test_invalid_geoids_raise(self):
        for bad in ('0622710', '9700000US', '9700000US06ABC', ''):
            with self.assertRaises(ValueError):
                download.parse_geo_dcid(bad)


class RecordLayoutResolutionTest(unittest.TestCase):
    """Tests RecordLayouts.xlsx parsing and dynamic concept resolution."""

    def test_resolve_2017_per_table_sheets(self):
        era_rows = _make_era_layout_rows('2017')
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()),
                                       inline_strings=False)
        layout = download.read_record_layout_xlsx(xlsx_bytes)
        col_map = download.resolve_year_column_map(layout, 2017)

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
                         list(download.CANONICAL_VALUE_COLUMNS))

    def test_resolve_2019_reorganized_households(self):
        era_rows = _make_era_layout_rows('2019')
        combined = [row for rows in era_rows.values() for row in rows]
        xlsx_bytes = _build_xlsx_bytes([combined], inline_strings=False)
        layout = download.read_record_layout_xlsx(xlsx_bytes)
        col_map = download.resolve_year_column_map(layout, 2019)

        self.assertEqual(col_map['CDP02']['CDP02_2est'],
                         'household_married_couple_count')
        self.assertEqual(col_map['CDP02']['CDP02_4est'],
                         'household_single_father_count')
        self.assertEqual(col_map['CDP02']['CDP02_8est'],
                         'household_single_mother_count')
        # Cohabiting couple (CDP02_3) and Living alone (CDP02_5) must not match.
        self.assertNotIn('CDP02_3est', col_map['CDP02'])
        self.assertNotIn('CDP02_5est', col_map['CDP02'])
        self.assertEqual(col_map['PDP02']['PDP02_37pct'],
                         'parent_edu_high_school_or_higher_percent')

    def test_resolve_2024_inline_strings_and_language_shift(self):
        era_rows = _make_era_layout_rows('2024')
        combined = [row for rows in era_rows.values() for row in rows]
        xlsx_bytes = _build_xlsx_bytes([combined], inline_strings=True)
        layout = download.read_record_layout_xlsx(xlsx_bytes)
        col_map = download.resolve_year_column_map(layout, 2024)

        self.assertEqual(col_map['CDP02']['CDP02_2est'],
                         'household_married_couple_count')
        self.assertEqual(col_map['CDP02']['CDP02_54est'],
                         'child_lang_english_only_count')
        self.assertEqual(
            col_map['CDP02']['CDP02_56pctmoe'],
            'child_lang_speak_english_less_than_very_well_'
            'percent_moe')

    def test_missing_concept_raises(self):
        era_rows = _make_era_layout_rows('2024')
        era_rows['CDP04'] = [
            row for row in era_rows['CDP04']
            if not row[0].startswith('CDP04_47')
        ]
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()))
        layout = download.read_record_layout_xlsx(xlsx_bytes)
        with self.assertRaisesRegex(ValueError, 'housing_renter_occupied'):
            download.resolve_year_column_map(layout, 2024)

    def test_ambiguous_concept_raises(self):
        era_rows = _make_era_layout_rows('2024')
        for suf in ('est', 'moe', 'pct', 'pctmoe'):
            era_rows['CDP04'].append((
                f'CDP04_99{suf}',
                'Estimate; 105; HOUSING TENURE; Occupied housing units; '
                'Renter-occupied',
            ))
        xlsx_bytes = _build_xlsx_bytes(list(era_rows.values()))
        layout = download.read_record_layout_xlsx(xlsx_bytes)
        with self.assertRaisesRegex(ValueError, 'expected 1 match, got 2'):
            download.resolve_year_column_map(layout, 2024)

    def test_empty_xlsx_raises(self):
        xlsx_bytes = _build_xlsx_bytes([[('Header', 'Desc')]])
        with self.assertRaises(ValueError):
            download.read_record_layout_xlsx(xlsx_bytes)


class HttpRetryAndValidationTest(unittest.TestCase):
    """Tests HTTP retry backoff, permanent errors, and soft-404 checks."""

    @mock.patch.object(download.time, 'sleep')
    def test_post_json_retries_transient_503_and_succeeds(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.post.side_effect = [
            _make_mock_response(503, content=b'Service Unavailable'),
            _make_mock_response(429, content=b'Too Many Requests'),
            _make_mock_response(200, json_data={'filename': 'ok.zip'}),
        ]
        result = download.post_json_with_retry(
            session,
            'https://example.test/api',
            {'iYear': 2024},
            max_retries=4,
            backoff_secs=1.0,
        )
        self.assertEqual(result, {'filename': 'ok.zip'})
        self.assertEqual(session.post.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    def test_post_json_permanent_404_fails_without_retry(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(404,
                                                        content=b'Not Found')
        with self.assertRaisesRegex(RuntimeError, 'Permanent HTTP 404'):
            download.post_json_with_retry(
                session,
                'https://example.test/api',
                {'iYear': 2024},
                max_retries=4,
            )
        self.assertEqual(session.post.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, 'sleep')
    def test_download_bytes_rejects_soft_404_html(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_mock_response(
            200,
            content=(
                b'<!DOCTYPE html><html><head><title>404 - File or directory '
                b'not found</title></head><body>Page Not Found</body></html>'),
        )
        with self.assertRaisesRegex(ValueError, 'Soft-404'):
            download.download_bytes_with_retry(session,
                                               'https://example.test/file.zip')
        mock_sleep.assert_not_called()

    @mock.patch.object(download.time, 'sleep')
    def test_download_bytes_timeout_exhausts_retries(self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = requests.exceptions.ReadTimeout('timed out')
        with self.assertRaisesRegex(RuntimeError, 'failed after 3 attempts'):
            download.download_bytes_with_retry(
                session,
                'https://example.test/file.zip',
                max_retries=3,
                backoff_secs=0.5,
            )
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    def test_request_and_download_table_zip_validates_payload_and_zip(self):
        session = mock.MagicMock(spec=requests.Session)
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('CDP02_105_USSchoolDistrictAll_1.txt', 'GeoId\n')
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'filename': 'export.zip',
                'path': r'\programs\edge\tmp',
            },
        )
        session.get.return_value = _make_mock_response(
            200, content=zip_buf.getvalue())

        result = download.request_and_download_table_zip(
            session, 2024, '105', 'CDP02')
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(result)))
        session.post.assert_called_once()
        posted_json = session.post.call_args.kwargs['json']
        self.assertEqual(posted_json['iYear'], 2024)
        self.assertEqual(posted_json['sDataset'], 'acsprofile')
        self.assertEqual(
            posted_json['sTableAttrSets'],
            'CDP02---105-USSchoolDistrictAll-USSchoolDistrictAll',
        )
        session.get.assert_called_once()
        self.assertEqual(
            session.get.call_args.args[0],
            'https://nces.ed.gov/programs/edge/tmp/export.zip',
        )

    def test_request_and_download_table_zip_rejects_corrupt_zip(self):
        session = mock.MagicMock(spec=requests.Session)
        session.post.return_value = _make_mock_response(
            200,
            json_data={
                'filename': 'bad.zip',
                'path': '/programs/edge/tmp',
            },
        )
        session.get.return_value = _make_mock_response(200,
                                                       content=b'not a zip')
        with self.assertRaisesRegex(ValueError, 'not a valid ZIP archive'):
            download.request_and_download_table_zip(session, 2024, '105',
                                                    'CDP02')

    def test_invalid_max_retries_raises(self):
        session = mock.MagicMock(spec=requests.Session)
        with self.assertRaisesRegex(ValueError, 'max_retries must be >= 1'):
            download.post_json_with_retry(
                session,
                'https://example.test/api',
                {'iYear': 2024},
                max_retries=0,
            )
        with self.assertRaisesRegex(ValueError, 'max_retries must be >= 1'):
            download.download_bytes_with_retry(
                session,
                'https://example.test/file.zip',
                max_retries=0,
            )


class NormalizationAndPipelineTest(unittest.TestCase):
    """Tests ZIP extraction, multi-table normalization, and pipeline runs."""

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

        layout = download.read_record_layout_xlsx(xlsx_bytes)
        col_map = download.resolve_year_column_map(layout, year)

        table_paths: dict[str, str] = {}
        for pop_code, tbl in download.TABLE_SPECS:
            src_cols = sorted(col_map[tbl].keys())
            header = ['Iteration', 'GeoId', 'Geography'] + src_cols
            rows = []
            # District 1: complete numeric values + top-coded median income.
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

            # District 2: suppressed placeholders ('-', '**'), present in
            # CDP02 only to verify outer-join behavior across tables.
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

    def test_extract_zip_to_year_dir_preserves_raw_files(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('sub/CDP02_105_USSchoolDistrictAll_1.txt', 'a|b\n1|2\n')
            zf.writestr('sub/ACS-ED_RecordLayouts.xlsx', b'xlsx-bytes')
            zf.writestr('sub/ReadMe_2024.pdf', b'%PDF-1.4')

        with tempfile.TemporaryDirectory() as tmp:
            extracted = download.extract_zip_to_year_dir(
                zip_buf.getvalue(), tmp, 'CDP02')
            self.assertEqual(set(extracted.keys()), {'txt', 'xlsx', 'pdf'})
            with open(extracted['txt'], 'rb') as f:
                self.assertEqual(f.read(), b'a|b\n1|2\n')
            with open(extracted['pdf'], 'rb') as f:
                self.assertEqual(f.read(), b'%PDF-1.4')

    def test_extract_zip_missing_xlsx_raises(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('CDP02_105.txt', 'a|b\n')
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'Missing RecordLayouts'):
                download.extract_zip_to_year_dir(zip_buf.getvalue(), tmp,
                                                 'CDP02')

    def test_normalize_year_tables_outer_join_and_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_csv = os.path.join(tmp, 'acsed_5yr_2024.csv')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')

            count = download.normalize_year_tables(2024, xlsx_path, table_paths,
                                                   out_csv)
            self.assertEqual(count, 2)

            with open(out_csv, encoding='utf-8', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)
            self.assertEqual(
                list(rows[0].keys()),
                ['geo_dcid', 'year'] + list(download.CANONICAL_VALUE_COLUMNS),
            )
            # Sorted by geo_dcid: Aleutian (0200070) precedes LA Unified
            # (0622710).
            self.assertEqual(rows[0]['geo_dcid'], 'dcid:geoId/sch0200070')
            self.assertEqual(rows[0]['year'], '2024')
            self.assertIn(rows[0]['household_married_couple_count'],
                          ('-', '**'))
            # Outer-joined columns missing from CDP03/04/PDP02/03 are blank.
            self.assertEqual(rows[0]['housing_owner_occupied_count'], '')

            self.assertEqual(rows[1]['geo_dcid'], 'dcid:geoId/sch0622710')
            self.assertEqual(rows[1]['household_median_income_dollars'],
                             '250,000+')
            self.assertEqual(rows[1]['household_median_income_dollars_moe'],
                             '***')
            self.assertTrue(rows[1]['housing_owner_occupied_count'].isdigit())

    def test_normalize_year_tables_missing_geoid_column_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_csv = os.path.join(tmp, 'acsed_5yr_2024.csv')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')
            with open(table_paths['CDP04'], 'w', encoding='utf-8') as f:
                f.write('Iteration|Geography\n105|LA\n')
            with self.assertRaisesRegex(ValueError,
                                        'Missing required "GeoId" column'):
                download.normalize_year_tables(2024, xlsx_path, table_paths,
                                               out_csv)

    def test_normalize_year_tables_missing_column_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_csv = os.path.join(tmp, 'acsed_5yr_2024.csv')
            xlsx_path, table_paths = self._create_year_raw_fixture(raw_dir,
                                                                   2024,
                                                                   era='2024')
            with open(table_paths['CDP04'], 'w', encoding='utf-8') as f:
                f.write('Iteration|GeoId|Geography\n105|9700000US0622710|LA\n')
            with self.assertRaisesRegex(ValueError, 'Missing expected columns'):
                download.normalize_year_tables(2024, xlsx_path, table_paths,
                                               out_csv)

    def test_run_pipeline_skip_download_cleans_stale_csvs(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_dir = os.path.join(tmp, 'input')
            os.makedirs(out_dir, exist_ok=True)
            stale_csv = os.path.join(out_dir, 'acsed_5yr_2010.csv')
            with open(stale_csv, 'w', encoding='utf-8') as f:
                f.write('stale\n')

            self._create_year_raw_fixture(raw_dir, 2017, era='2017')
            self._create_year_raw_fixture(raw_dir, 2024, era='2024')

            counts = download.run_pipeline(
                raw_dir=raw_dir,
                output_dir=out_dir,
                skip_download=True,
            )
            self.assertEqual(counts, {2017: 2, 2024: 2})
            self.assertFalse(os.path.exists(stale_csv))
            self.assertTrue(
                os.path.exists(os.path.join(out_dir, 'acsed_5yr_2017.csv')))
            self.assertTrue(
                os.path.exists(os.path.join(out_dir, 'acsed_5yr_2024.csv')))

    def test_download_year_raw_files_closes_sessions(self):
        created_sessions: list[mock.MagicMock] = []

        def _fake_build_session() -> mock.MagicMock:
            session = mock.MagicMock(spec=requests.Session)
            created_sessions.append(session)
            return session

        def _fake_request_zip(_session, _year, pop_code, table_code):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr(f'{table_code}_{pop_code}_test.txt', 'GeoId\n')
                zf.writestr('ACS-ED_2024_RecordLayouts.xlsx', b'xlsx-bytes')
            return buf.getvalue()

        with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(download,
                                  'build_session',
                                  side_effect=_fake_build_session),
                mock.patch.object(download,
                                  'request_and_download_table_zip',
                                  side_effect=_fake_request_zip),
        ):
            xlsx_path, table_paths = download.download_year_raw_files(
                2024, tmp, max_workers=2)
            self.assertTrue(os.path.exists(xlsx_path))
            self.assertEqual(len(table_paths), len(download.TABLE_SPECS))

        self.assertGreaterEqual(len(created_sessions), 1)
        for session in created_sessions:
            session.close.assert_called_once()


class ImportConfigConsistencyTest(unittest.TestCase):
    """Validates config and fixture alignment without stat_var_processor."""

    def test_canonical_column_count(self):
        self.assertEqual(len(download.CONCEPT_SPECS), 31)
        self.assertEqual(len(download.CANONICAL_VALUE_COLUMNS), 114)

    def test_pvmap_and_test_data_cover_all_canonical_columns(self):
        expected_cols = ['geo_dcid', 'year'] + list(
            download.CANONICAL_VALUE_COLUMNS)

        pvmap_path = os.path.join(_IMPORT_DIR, 'acsed_5yr_pvmap.csv')
        with open(pvmap_path, encoding='utf-8', newline='') as f:
            pvmap_keys = {row['key'] for row in csv.DictReader(f)}
        self.assertEqual(pvmap_keys, set(expected_cols))

        test_input_path = os.path.join(_IMPORT_DIR, 'test_data',
                                       'acsed_5yr_input.csv')
        with open(test_input_path, encoding='utf-8', newline='') as f:
            header = next(csv.reader(f))
        self.assertEqual(header, expected_cols)

    def test_manifest_and_validation_config_valid_json(self):
        manifest_path = os.path.join(_IMPORT_DIR, 'manifest.json')
        with open(manifest_path, encoding='utf-8') as f:
            manifest = json.load(f)
        specs = manifest['import_specifications']
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec['import_name'], 'ACSED5YrSurvey')
        for script_cmd in spec['scripts']:
            script_rel = script_cmd.split()[0]
            self.assertTrue(
                os.path.exists(os.path.join(_IMPORT_DIR, script_rel)),
                f'Missing script referenced in manifest: {script_rel}',
            )
        svp_cmds = [
            cmd for cmd in spec['scripts'] if 'stat_var_processor.py' in cmd
        ]
        self.assertEqual(len(svp_cmds), 1)
        self.assertIn(
            '--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/'
            'stat_vars.mcf',
            svp_cmds[0],
        )
        for src in spec['source_files']:
            if '*' not in src:
                self.assertTrue(
                    os.path.exists(os.path.join(_IMPORT_DIR, src)),
                    f'Missing source_file referenced in manifest: {src}',
                )
        val_cfg_rel = spec['validation_config_file']
        val_cfg_path = os.path.join(_IMPORT_DIR, val_cfg_rel)
        self.assertTrue(os.path.exists(val_cfg_path))
        with open(val_cfg_path, encoding='utf-8') as f:
            val_cfg = json.load(f)
        self.assertEqual(val_cfg['schema_version'], '1.0')
        self.assertGreaterEqual(len(val_cfg['rules']), 4)


if __name__ == '__main__':
    unittest.main()
