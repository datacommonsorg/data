# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import csv
from datetime import datetime
import os
import sys
import tempfile
import unittest

import pandas as pd

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPT_DIR)

from result import ValidationStatus
from validator import Validator


class TestMaxDateLatestValidation(unittest.TestCase):
    '''Test Class for the MAX_DATE_LATEST validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_max_date_latest_fails_on_old_date(self):
        old_year = datetime.now().year - 2
        test_df = pd.DataFrame(
            {'MaxDate': [f'{old_year}-01-01', f'{old_year-1}-01-01']})
        result = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertIn('Latest date found was', result.message)
        self.assertEqual(result.details['latest_date_found'], old_year)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_max_date_latest_passes_on_current_date(self):
        current_year = datetime.now().year
        test_df = pd.DataFrame({'MaxDate': [f'{current_year}-01-01']})
        result = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_date_latest_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'MaxDate': []})
        result = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_date_latest_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'MaxDate'
        result = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)

    def test_max_date_latest_passes_on_mixed_date_formats(self):
        current_year = datetime.now().year
        test_df = pd.DataFrame({
            'MaxDate': [
                f'{current_year}-05',
                f'{current_year - 1}',
                current_year,
                float(current_year),
            ]
        })
        result = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 4)
        self.assertEqual(result.details['rows_succeeded'], 4)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_date_latest_does_not_mutate_input_dataframe(self):
        current_year = datetime.now().year
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'MaxDate': [f'{current_year}-05', f'{current_year}-06']
        })
        result_max_date = self.validator.validate_max_date_latest(test_df, {})
        self.assertEqual(result_max_date.status, ValidationStatus.PASSED)

        # Subsequent rule relying on original string column format
        result_sql = self.validator.validate_sql(
            test_df, pd.DataFrame(), {
                'query': 'SELECT MAX(MaxDate) AS MaxDate FROM stats',
                'condition': f"MaxDate >= '{current_year}-01'"
            })
        self.assertEqual(result_sql.status, ValidationStatus.PASSED)


class TestDeletedRecordsCountValidation(unittest.TestCase):
    '''Test Class for the DELETED_RECORDS_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_deleted_records_count_fails_when_over_threshold(self):
        summary = {'deleted_obs_count': 2}
        params = {'threshold': 1}
        result = self.validator.validate_deleted_records_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['deleted_records_count'], 2)
        self.assertEqual(result.details['threshold'], 1)

    def test_deleted_records_count_passes_when_at_threshold(self):
        summary = {'deleted_obs_count': 2}
        params = {'threshold': 2}
        result = self.validator.validate_deleted_records_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 2)
        self.assertEqual(result.details['threshold'], 2)

    def test_deleted_records_count_passes_on_empty_deleted_count(self):
        summary = {'deleted_obs_count': 0}
        params = {'threshold': 0}
        result = self.validator.validate_deleted_records_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 0)
        self.assertEqual(result.details['threshold'], 0)

    def test_deleted_records_count_passes_on_missing_column(self):
        summary = {'previous_obs_count': 100}  # Missing 'deleted_obs_count'
        params = {'threshold': 1}
        result = self.validator.validate_deleted_records_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 0)

    def test_deleted_records_count_passes_on_missing_summary(self):
        params = {'threshold': 1}
        result = self.validator.validate_deleted_records_count(None, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 0)


class TestDeletedEntityCountValidation(unittest.TestCase):
    '''Test Class for the DELETED_ENTITY_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_deleted_entity_count_fails_when_over_threshold(self):
        summary = {'deleted_schema_count': 2}
        params = {'threshold': 1}
        result = self.validator.validate_deleted_entity_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['deleted_entity_count'], 2)
        self.assertEqual(result.details['threshold'], 1)

    def test_deleted_entity_count_passes_when_at_threshold(self):
        summary = {'deleted_schema_count': 2}
        params = {'threshold': 2}
        result = self.validator.validate_deleted_entity_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_entity_count'], 2)
        self.assertEqual(result.details['threshold'], 2)

    def test_deleted_entity_count_passes_on_zero_deleted_count(self):
        summary = {'deleted_schema_count': 0}
        params = {'threshold': 0}
        result = self.validator.validate_deleted_entity_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_entity_count'], 0)
        self.assertEqual(result.details['threshold'], 0)

    def test_deleted_entity_count_passes_on_missing_column(self):
        summary = {'previous_schema_count': 100}
        params = {'threshold': 0}
        result = self.validator.validate_deleted_entity_count(summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_entity_count'], 0)

    def test_deleted_entity_count_passes_on_missing_summary(self):
        params = {'threshold': 0}
        result = self.validator.validate_deleted_entity_count(None, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_entity_count'], 0)


class TestDeletedRecordsPercentValidation(unittest.TestCase):
    '''Test Class for the DELETED_RECORDS_PERCENT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_deleted_records_percent_fails_when_over_threshold(self):
        # 10 records, 2 deleted => 20%
        summary = {'previous_obs_count': 10, 'deleted_obs_count': 2}
        params = {'threshold': 10}  # Threshold 10%

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['percent'], 20.0)
        self.assertEqual(result.details['threshold'], 10)

    def test_deleted_records_percent_passes_when_below_threshold(self):
        # 100 records, 1 deleted => 1%
        summary = {'previous_obs_count': 100, 'deleted_obs_count': 1}
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['percent'], 1.0)

    def test_deleted_records_percent_passes_when_no_deleted(self):
        summary = {'previous_obs_count': 100, 'deleted_obs_count': 0}
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['percent'], 0.0)

    def test_deleted_records_percent_handles_zero_data_size(self):
        # 0 records, 0 deleted => 0%
        summary = {'previous_obs_count': 0, 'deleted_obs_count': 0}
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['percent'], 0.0)

    def test_deleted_records_percent_passes_on_missing_summary(self):
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(None, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 0)
        self.assertEqual(result.details['previous_obs_count'], 0)
        self.assertEqual(result.details['percent'], 0.0)

    def test_deleted_records_percent_passes_on_empty_summary(self):
        summary = {}
        params = {'threshold': 0}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['deleted_records_count'], 0)
        self.assertEqual(result.details['previous_obs_count'], 0)
        self.assertEqual(result.details['percent'], 0.0)

    def test_deleted_records_percent_fails_on_missing_size_in_summary(self):
        summary = {'deleted_obs_count': 2}  # Missing previous_obs_count
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)

    def test_deleted_records_percent_fails_on_missing_deleted_count_in_summary(
            self):
        summary = {'previous_obs_count': 10}  # Missing deleted_obs_count
        params = {'threshold': 10}

        result = self.validator.validate_deleted_records_percent(
            summary, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)


class TestEmptyImportValidation(unittest.TestCase):
    '''Test Class for the EMPTY_IMPORT_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_empty_import_fails_when_both_zero(self):
        report = {
            'levelSummary': {
                'LEVEL_INFO': {
                    'counters': {
                        'NumNodeSuccesses': "0",
                        'NumRowSuccesses': "0"
                    }
                }
            }
        }
        result = self.validator.validate_empty_import(report, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['num_nodes'], 0)
        self.assertEqual(result.details['num_rows'], 0)

    def test_empty_import_passes_when_rows_not_zero(self):
        report = {
            'levelSummary': {
                'LEVEL_INFO': {
                    'counters': {
                        'NumNodeSuccesses': "0",
                        'NumRowSuccesses': "100"
                    }
                }
            }
        }
        result = self.validator.validate_empty_import(report, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['num_rows'], 100)

    def test_empty_import_passes_when_nodes_not_zero(self):
        report = {
            'levelSummary': {
                'LEVEL_INFO': {
                    'counters': {
                        'NumNodeSuccesses': "5",
                        'NumRowSuccesses': "0"
                    }
                }
            }
        }
        result = self.validator.validate_empty_import(report, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['num_nodes'], 5)

    def test_empty_import_fails_on_missing_report(self):
        result = self.validator.validate_empty_import(None, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)


class TestMissingRefsCountValidation(unittest.TestCase):
    '''Test Class for the MISSING_REFS_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_missing_refs_count_fails_when_over_threshold(self):
        report = {
            'levelSummary': {
                'LEVEL_WARNING': {
                    'counters': {
                        'Existence_MissingReference': "5"
                    }
                }
            }
        }
        params = {'threshold': 4}
        result = self.validator.validate_missing_refs_count(report, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['missing_refs_count'], 5)


class TestLintErrorCountValidation(unittest.TestCase):
    '''Test Class for the LINT_ERROR_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_lint_error_count_fails_when_over_threshold(self):
        report = {
            'levelSummary': {
                'LEVEL_ERROR': {
                    'counters': {
                        'CSV_TmcfCheckFailure': "2",
                        'MCF_QuantityMalformedValue': "3"
                    }
                }
            }
        }
        params = {'threshold': 4}
        result = self.validator.validate_lint_error_count(report, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['lint_error_count'], 5)


class TestModifiedRecordsCountValidation(unittest.TestCase):
    '''Test Class for the MODIFIED_RECORDS_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_modified_records_count_fails_on_inconsistent_counts(self):
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'MODIFIED': [1, 2]
        })  # Inconsistent
        result = self.validator.validate_modified_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['distinct_statvar_count'], 2)
        self.assertEqual(result.details['distinct_modified_records_count'], 2)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_modified_records_count_passes_on_consistent_counts(self):
        test_df = pd.DataFrame({'MODIFIED': [2, 2]})  # Consistent
        result = self.validator.validate_modified_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 2)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_modified_records_count_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'MODIFIED': []})
        result = self.validator.validate_modified_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_modified_records_count_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'MODIFIED'
        result = self.validator.validate_modified_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestAddedRecordsCountValidation(unittest.TestCase):
    '''Test Class for the ADDED_RECORDS_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_added_records_count_fails_on_inconsistent_counts(self):
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'ADDED': [1, 2]
        })  # Inconsistent
        result = self.validator.validate_added_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['distinct_statvar_count'], 2)
        self.assertEqual(result.details['distinct_added_records_count'], 2)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_added_records_count_passes_on_consistent_counts(self):
        test_df = pd.DataFrame({'ADDED': [1, 1]})  # Consistent
        result = self.validator.validate_added_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 2)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_added_records_count_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'ADDED': []})
        result = self.validator.validate_added_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_added_records_count_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'ADDED'
        result = self.validator.validate_added_records_count(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestNumPlacesConsistentValidation(unittest.TestCase):
    '''Test Class for the NUM_PLACES_CONSISTENT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_num_places_consistent_fails_on_inconsistent_counts(self):
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'NumPlaces': [1, 2]
        })  # Inconsistent
        result = self.validator.validate_num_places_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(
            result.message,
            "The number of places is not consistent across all StatVars.")
        self.assertEqual(result.details['distinct_statvar_count'], 2)
        self.assertEqual(result.details['distinct_place_count'], 2)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_num_places_consistent_passes_on_consistent_counts(self):
        test_df = pd.DataFrame({'NumPlaces': [2, 2]})  # Consistent
        result = self.validator.validate_num_places_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 2)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_places_consistent_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'NumPlaces': []})
        result = self.validator.validate_num_places_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_places_consistent_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'NumPlaces'
        result = self.validator.validate_num_places_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestNumPlacesCountValidation(unittest.TestCase):
    '''Test Class for the NUM_PLACES_COUNT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_num_places_count_fails_below_minimum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumPlaces': [5]})
        params = {'minimum': 10}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 5)

    def test_num_places_count_fails_above_maximum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumPlaces': [15]})
        params = {'maximum': 10}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 15)

    def test_num_places_count_fails_on_exact_mismatch(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumPlaces': [10]})
        params = {'value': 11}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 10)

    def test_num_places_count_passes_within_range(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumPlaces': [10]})
        params = {'minimum': 5, 'maximum': 15}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_places_count_passes_on_exact_match(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumPlaces': [10]})
        params = {'value': 10}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_places_count_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'StatVar': [], 'NumPlaces': []})
        params = {'minimum': 1}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_places_count_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'NumPlaces'
        params = {'value': 10}
        result = self.validator.validate_num_places_count(test_df, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestMinValueCheckValidation(unittest.TestCase):
    '''Test Class for the MIN_VALUE_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_min_value_check_fails_below_minimum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MinValue': [5]})
        params = {'minimum': 10}
        result = self.validator.validate_min_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_min_value'],
                         5)

    def test_min_value_check_passes_at_minimum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MinValue': [10]})
        params = {'minimum': 10}
        result = self.validator.validate_min_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_min_value_check_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'StatVar': [], 'MinValue': []})
        params = {'minimum': 1}
        result = self.validator.validate_min_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_min_value_check_fails_on_missing_config(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MinValue': [10]})
        params = {}  # Missing 'minimum'
        result = self.validator.validate_min_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.CONFIG_ERROR)
        self.assertIn('Configuration error', result.message)

    def test_min_value_check_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'MinValue'
        params = {'minimum': 10}
        result = self.validator.validate_min_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestMaxDateConsistentValidation(unittest.TestCase):
    '''Test Class for the MAX_DATE_CONSISTENT validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_max_date_consistent_fails_on_inconsistent_dates(self):
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'MaxDate': ['2024-01-01', '2024-01-02']
        })  # Inconsistent
        result = self.validator.validate_max_date_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.message,
                         "The MaxDate is not consistent across all StatVars.")
        self.assertEqual(result.details['distinct_statvar_count'], 2)
        self.assertEqual(result.details['distinct_max_date_count'], 2)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_max_date_consistent_passes_on_consistent_dates(self):
        test_df = pd.DataFrame({'MaxDate': ['2024-01-01',
                                            '2024-01-01']})  # Consistent
        result = self.validator.validate_max_date_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 2)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_date_consistent_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'MaxDate': []})
        result = self.validator.validate_max_date_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_date_consistent_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'MaxDate'
        result = self.validator.validate_max_date_consistent(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestNumObservationsCheckValidation(unittest.TestCase):
    '''Test Class for the NUM_OBSERVATIONS_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_num_observations_check_fails_below_minimum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumObservations': [5]})
        params = {'minimum': 10}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 5)

    def test_num_observations_check_fails_above_maximum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumObservations': [15]})
        params = {'maximum': 10}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 15)

    def test_num_observations_check_fails_on_exact_mismatch(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumObservations': [10]})
        params = {'value': 11}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_value'], 10)

    def test_num_observations_check_passes_within_range(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumObservations': [10]})
        params = {'minimum': 5, 'maximum': 15}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_observations_check_passes_on_exact_match(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'NumObservations': [10]})
        params = {'value': 10}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_observations_check_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'StatVar': [], 'NumObservations': []})
        params = {'minimum': 1}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_num_observations_check_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']
                               })  # Missing 'NumObservations'
        params = {'value': 10}
        result = self.validator.validate_num_observations_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestUnitConsistencyValidation(unittest.TestCase):
    '''Test Class for the UNIT_CONSISTENCY_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_unit_consistency_fails_on_inconsistent_units(self):
        test_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'Units': ['USD', 'Percent']
        })  # Inconsistent
        result = self.validator.validate_unit_consistency(test_df, {})
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.message,
                         "The unit is not consistent across all StatVars.")
        self.assertEqual(result.details['distinct_statvar_count'], 2)
        self.assertEqual(result.details['distinct_unit_count'], 2)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 2)

    def test_unit_consistency_passes_on_consistent_units(self):
        test_df = pd.DataFrame({'Units': ['USD', 'USD']})  # Consistent
        result = self.validator.validate_unit_consistency(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 2)
        self.assertEqual(result.details['rows_succeeded'], 2)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_unit_consistency_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'Units': []})
        result = self.validator.validate_unit_consistency(test_df, {})
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_unit_consistency_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'Units'
        result = self.validator.validate_unit_consistency(test_df, {})
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestMaxValueCheckValidation(unittest.TestCase):
    '''Test Class for the MAX_VALUE_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()

    def test_max_value_check_fails_above_maximum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MaxValue': [15]})
        params = {'maximum': 10}
        result = self.validator.validate_max_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 1)
        self.assertEqual(result.details['failed_rows'][0]['actual_max_value'],
                         15)

    def test_max_value_check_passes_at_maximum(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MaxValue': [10]})
        params = {'maximum': 10}
        result = self.validator.validate_max_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 1)
        self.assertEqual(result.details['rows_succeeded'], 1)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_value_check_passes_on_empty_dataframe(self):
        test_df = pd.DataFrame({'StatVar': [], 'MaxValue': []})
        params = {'maximum': 1}
        result = self.validator.validate_max_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)
        self.assertEqual(result.details['rows_processed'], 0)
        self.assertEqual(result.details['rows_succeeded'], 0)
        self.assertEqual(result.details['rows_failed'], 0)

    def test_max_value_check_fails_on_missing_config(self):
        test_df = pd.DataFrame({'StatVar': ['sv1'], 'MaxValue': [10]})
        params = {}  # Missing 'maximum'
        result = self.validator.validate_max_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.CONFIG_ERROR)
        self.assertIn('Configuration error', result.message)

    def test_max_value_check_fails_on_missing_column(self):
        test_df = pd.DataFrame({'StatVar': ['sv1']})  # Missing 'MaxValue'
        params = {'maximum': 10}
        result = self.validator.validate_max_value_check(test_df, params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)
        self.assertIn('missing required column', result.message)


class TestSQLValidator(unittest.TestCase):
    '''Test Class for the SQL_VALIDATOR validation rule.'''

    def setUp(self):
        self.validator = Validator()
        self.stats_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2', 'sv3'],
            'MaxValue': [100, 101, 99],
            'NumPlaces': [10, 10, 20]
        })
        self.differ_df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2', 'sv3'],
            'ADDED': [5, 0, 5]
        })

    def test_sql_validator_passes(self):
        params = {
            'query': 'SELECT StatVar, MaxValue FROM stats',
            'condition': 'MaxValue <= 101'
        }
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.PASSED)

    def test_sql_validator_fails(self):
        params = {
            'query': 'SELECT StatVar, MaxValue FROM stats',
            'condition': 'MaxValue <= 100'
        }
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(len(result.details['failing_rows']), 1)
        self.assertEqual(result.details['failing_rows'][0]['StatVar'], 'sv2')

    def test_sql_validator_aggregation_passes(self):
        params = {
            'query':
                'SELECT NumPlaces, COUNT(StatVar) as sv_count FROM stats GROUP BY NumPlaces',
            'condition':
                'sv_count >= 1'
        }
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.PASSED)

    def test_sql_validator_aggregation_fails(self):
        params = {
            'query':
                'SELECT NumPlaces, COUNT(StatVar) as sv_count FROM stats GROUP BY NumPlaces',
            'condition':
                'sv_count > 1'
        }
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(len(result.details['failing_rows']), 1)
        self.assertEqual(result.details['failing_rows'][0]['NumPlaces'], 20)

    def test_sql_validator_join_fails(self):
        params = {
            'query':
                'SELECT s.StatVar as statvar, s.MaxValue as max_val, d.ADDED as added_val FROM stats s JOIN differ d ON s.StatVar = d.StatVar',
            'condition':
                "statvar = 'sv1'"
        }
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(len(result.details['failing_rows']), 2)

    def test_sql_validator_registers_empty_differ_with_expected_columns(self):
        params = {
            'query': 'SELECT StatVar, ADDED, DELETED, MODIFIED FROM differ',
            'condition': 'ADDED >= 0'
        }
        result = self.validator.validate_sql(self.stats_df, pd.DataFrame(),
                                             params)
        self.assertEqual(result.status, ValidationStatus.PASSED)

    def test_sql_validator_invalid_sql(self):
        params = {'query': 'SELEC * FROM stats', 'condition': 'MaxValue <= 100'}
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.CONFIG_ERROR)
        self.assertIn('SQL Error', result.message)

    def test_sql_validator_missing_params(self):
        params = {'query': 'SELECT * FROM stats'}
        result = self.validator.validate_sql(self.stats_df, self.differ_df,
                                             params)
        self.assertEqual(result.status, ValidationStatus.CONFIG_ERROR)
        self.assertIn('must be specified', result.message)


class TestGoldensValidator(unittest.TestCase):
    '''Test Class for the GOLDENS_CHECK validation rule.'''

    def setUp(self):
        self.validator = Validator()
        self.test_dir = tempfile.TemporaryDirectory()

        # Create a sample golden CSV
        self.golden_file = os.path.join(self.test_dir.name, 'goldens.csv')
        with open(self.golden_file, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['StatVar', 'NumPlaces'])
            writer.writerow(['sv1', '10'])
            writer.writerow(['sv2', '20'])

        # Create a sample input CSV that matches
        self.input_file_match = os.path.join(self.test_dir.name,
                                             'input_match.csv')
        with open(self.input_file_match, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['StatVar', 'NumPlaces', 'Value'])
            writer.writerow(['sv1', '10', '100'])
            writer.writerow(['sv2', '20', '200'])

        # Create a sample input CSV that is missing a golden
        self.input_file_missing = os.path.join(self.test_dir.name,
                                               'input_missing.csv')
        with open(self.input_file_missing, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['StatVar', 'NumPlaces', 'Value'])
            writer.writerow(['sv1', '10', '100'])
            # sv2 is missing

    def tearDown(self):
        # Clean up the temporary directory
        self.test_dir.cleanup()

    def test_validate_goldens_passes_with_matching_files(self):
        params = {
            'golden_files': self.golden_file,
            'input_files': self.input_file_match,
            'goldens_key_property': ['StatVar', 'NumPlaces']
        }
        # df is not used when input_files is in params
        result = self.validator.validate_goldens(pd.DataFrame(), params)
        self.assertEqual(result.status, ValidationStatus.PASSED)

    def test_validate_goldens_fails_with_missing_records(self):
        params = {
            'golden_files': self.golden_file,
            'input_files': self.input_file_missing,
            'goldens_key_property': ['StatVar', 'NumPlaces']
        }
        result = self.validator.validate_goldens(pd.DataFrame(), params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertIn('Found 1 missing golden records', result.message)
        # Fingerprint of sv2: 'NumPlaces=20;StatVar=sv2' (alphabetical)
        self.assertEqual({
            'StatVar': 'sv2',
            'NumPlaces': '20'
        }, result.details['missing_goldens'][0])

    def test_validate_goldens_uses_dataframe_when_input_files_missing(self):
        # Sample DataFrame representing the stats data source
        df = pd.DataFrame({
            'StatVar': ['sv1', 'sv2'],
            'NumPlaces': [10, 20],
            'Value': [100, 200]
        })
        params = {
            'golden_files': self.golden_file,
            'goldens_key_property': ['StatVar', 'NumPlaces']
        }
        result = self.validator.validate_goldens(df, params)
        self.assertEqual(result.status, ValidationStatus.PASSED)

    def test_validate_goldens_fails_with_missing_records_from_df(self):
        # Sample DataFrame missing sv2
        df = pd.DataFrame({
            'StatVar': ['sv1'],
            'NumPlaces': [10],
            'Value': [100]
        })
        params = {
            'golden_files': self.golden_file,
            'goldens_key_property': ['StatVar', 'NumPlaces']
        }
        result = self.validator.validate_goldens(df, params)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(len(result.details['missing_goldens']), 1)

    def test_validate_goldens_missing_golden_files_param(self):
        params = {'input_files': self.input_file_match}
        result = self.validator.validate_goldens(pd.DataFrame(), params)
        self.assertEqual(result.status, ValidationStatus.CONFIG_ERROR)
        self.assertIn('golden_files', result.message)

    def test_validate_goldens_missing_golden_file_returns_data_error(self):
        params = {
            'golden_files':
                os.path.join(self.test_dir.name, 'does_not_exist.csv'),
            'input_files':
                self.input_file_match,
        }
        result = self.validator.validate_goldens(pd.DataFrame(), params)
        self.assertEqual(result.status, ValidationStatus.DATA_ERROR)


if __name__ == '__main__':
    unittest.main()
