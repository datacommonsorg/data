import os
import sys

# Allows module imports to work when running as a script
sys.path.append(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))

_TESTDIR = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                        'test_data')

import tempfile
import unittest

from us_fema.national_risk_index.generate_schema_and_tmcf import generate_schema_and_tmcf_from_file

# module_dir_ is the path to where this test is running from.
module_dir_ = os.path.dirname(__file__)


def check_function_on_file_gives_goldens(fn, inp_f, golden_f_1, golden_f_2,
                                         golden_f_3):
    """
    Given a function fn that takes an input file location inp_f and an output
    location, calls the function with the input file path string and 3 temporary
    output locations.

    Checks if the output files are equivalent to the golden_fs passed in

    Returns True if the check passes, False otherwise.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        test_csv_file = os.path.join(module_dir_, inp_f)

        result_csv_file_1 = os.path.join(tmp_dir, "temp_test_output1.tmp")
        result_csv_file_2 = os.path.join(tmp_dir, "temp_test_output2.tmp")
        result_csv_file_3 = os.path.join(tmp_dir, "temp_test_output3.tmp")

        expected_csv_file_1 = os.path.join(module_dir_, golden_f_1)
        expected_csv_file_2 = os.path.join(module_dir_, golden_f_2)
        expected_csv_file_3 = os.path.join(module_dir_, golden_f_3)

        tuples_to_test = [(result_csv_file_1, expected_csv_file_1),
                          (result_csv_file_2, expected_csv_file_2),
                          (result_csv_file_3, expected_csv_file_3)]

        fn(test_csv_file, result_csv_file_1, result_csv_file_2,
           result_csv_file_3)

        check_is_good = True
        for result_csv_file, expected_csv_file in tuples_to_test:
            with open(result_csv_file, "r") as result_f:
                result_str: str = result_f.read()
                with open(expected_csv_file, "r") as expect_f:
                    expect_str: str = expect_f.read()
                    if not (result_str == expect_str):
                        print(result_csv_file, expected_csv_file)
                        print(expect_str, result_str)
                        check_is_good = False

        return check_is_good


class ProcessFemaNriFileTest(unittest.TestCase):

    def test_main(self):
        assertion = check_function_on_file_gives_goldens(
            fn=generate_schema_and_tmcf_from_file,
            inp_f=os.path.join(_TESTDIR, "test_data_dictionary.csv"),
            golden_f_1=os.path.join(_TESTDIR, "expected_data_schema.mcf"),
            golden_f_2=os.path.join(_TESTDIR, "expected_data_tmcf.mcf"),
            golden_f_3=os.path.join(_TESTDIR, "expected_csv_columns.json"))
        self.assertTrue(assertion)

    def test_semantic_version_uses_obser_date_column(self):
        """Verifies semantic Version values (e.g. 1.20.0) are not parsed as dates."""
        csv_content = (
            "Sort,Field Name,Field Alias,Type,Length,Relevant Layer,"
            "Metric Type,Version,Version Date\n"
            "1,OBJECTID,OBJECTID,Integer,4,n/a,n/a,1.20.0,December 2025\n"
            "20,RISK_SCORE,National Risk Index - Score - Composite,Double,8,"
            "National Risk Index,Score,1.20.0,December 2025\n")
        with tempfile.TemporaryDirectory() as tmp_dir:
            dd_file = os.path.join(tmp_dir, "NRIDataDictionary.csv")
            schema_file = os.path.join(tmp_dir, "schema.mcf")
            tmcf_file = os.path.join(tmp_dir, "out.tmcf")
            cols_file = os.path.join(tmp_dir, "cols.json")
            with open(dd_file, "w", encoding="utf-8") as f:
                f.write(csv_content)

            generate_schema_and_tmcf_from_file(dd_file, schema_file, tmcf_file,
                                               cols_file)

            with open(tmcf_file, "r", encoding="utf-8") as f:
                tmcf = f.read()

        self.assertIn("observationDate: C:FEMA_NRI_Counties->OBSER_DATE", tmcf)
        self.assertNotIn("2000-01", tmcf)


if __name__ == "__main__":
    unittest.main()
