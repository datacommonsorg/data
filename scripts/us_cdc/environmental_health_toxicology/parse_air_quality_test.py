# Copyright 2021 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
import os
import shutil
import sys
import unittest

_MODULE_DIR = os.path.dirname(__file__)
sys.path.insert(0, _MODULE_DIR)

try:
    from .parse_air_quality import clean_air_quality_data
except ImportError:
    from parse_air_quality import clean_air_quality_data

TEST_DATA_DIR = os.path.join(_MODULE_DIR, 'test_data')
INPUT_DIR = 'input_files'
OUTPUT_DIR = 'actual_output_files'
OUTPUT_FILES = 'expected_output_files'

# test data for each import type
TEST_DATA = [{
    "import_name":
        "CDC_PM25CensusTract",
    "input_dir":
        os.path.join(TEST_DATA_DIR, "CDC_PM25CensusTract", INPUT_DIR),
    "output_dir":
        os.path.join(TEST_DATA_DIR, "CDC_PM25CensusTract", OUTPUT_DIR),
    "expected_file":
        os.path.join(TEST_DATA_DIR, "CDC_PM25CensusTract", OUTPUT_FILES,
                     "PM2.5CensusTract_0.csv"),
    "files": [{
        "input_file_name":
            "PM2.5CensusTractPollution_input_0.csv",
        "output_file_name":
            os.path.join(TEST_DATA_DIR, "CDC_PM25CensusTract", OUTPUT_DIR,
                         "PM2.5CensusTract_0.csv")
    }]
}, {
    "import_name":
        "CDC_OzoneCensusTract",
    "input_dir":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCensusTract", INPUT_DIR),
    "output_dir":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCensusTract", OUTPUT_DIR),
    "expected_file":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCensusTract", OUTPUT_FILES,
                     "Census_Tract_Level_Ozone_Concentrations_0.csv"),
    "files": [{
        "input_file_name":
            "Census_Tract_Level_Ozone_Concentrations_input_0.csv",
        "output_file_name":
            os.path.join(TEST_DATA_DIR, "CDC_OzoneCensusTract", OUTPUT_DIR,
                         "Census_Tract_Level_Ozone_Concentrations_0.csv")
    }]
}, {
    "import_name":
        "CDC_PM25County",
    "input_dir":
        os.path.join(TEST_DATA_DIR, "CDC_PM25County", INPUT_DIR),
    "output_dir":
        os.path.join(TEST_DATA_DIR, "CDC_PM25County", OUTPUT_DIR),
    "expected_files": [
        os.path.join(TEST_DATA_DIR, "CDC_PM25County", OUTPUT_FILES,
                     f"PM25county_{i}.csv") for i in range(4)
    ],
    "files": [{
        "input_file_name": "PM2.5County_input_0.csv",
        "output_file_name": "PM25county.csv"
    }]
}, {
    "import_name":
        "CDC_OzoneCounty",
    "input_dir":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCounty", INPUT_DIR),
    "output_dir":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCounty", OUTPUT_DIR),
    "expected_file":
        os.path.join(TEST_DATA_DIR, "CDC_OzoneCounty", OUTPUT_FILES,
                     "OzoneCounty.csv"),
    "files": [{
        "input_file_name":
            "OzoneCounty_input.csv",
        "output_file_name":
            os.path.join(TEST_DATA_DIR, "CDC_OzoneCounty", OUTPUT_DIR,
                         "OzoneCounty.csv"),
    }]
}, {
    "import_name":
        "CDCPM25",
    "shard_by_year":
        True,
    "input_dir":
        os.path.join(TEST_DATA_DIR, "CDCPM25", INPUT_DIR),
    "output_dir":
        os.path.join(TEST_DATA_DIR, "CDCPM25", OUTPUT_DIR),
    "expected_files": [
        os.path.join(TEST_DATA_DIR, "CDCPM25", OUTPUT_FILES, f"CDCPM25_{i}.csv")
        for i in range(4)
    ],
    "files": [{
        "input_file_name": "CDCPM25_input_0.csv",
        "output_file_name": "CDCPM25.csv"
    }]
}]


class TestParseAirQuality(unittest.TestCase):

    def __init__(self, methodName: str = ...) -> None:
        super().__init__(methodName)

    def test_clean_air_quality_data(self):
        """
        Tests the clean_air_quality_data function for all configured imports.
        """
        for data in TEST_DATA:
            output_dir = data["output_dir"]
            os.makedirs(output_dir, exist_ok=True)
            clean_air_quality_data(TEST_DATA, data["import_name"],
                                   data["input_dir"], output_dir)
            if "expected_files" in data:
                for expected_file in data["expected_files"]:
                    file_name = os.path.basename(expected_file)
                    actual_file = os.path.join(output_dir, file_name)
                    with open(actual_file, encoding="utf-8") as actual_csv_file:
                        actual_csv_data = actual_csv_file.read().strip()
                    with open(expected_file,
                              encoding="utf-8") as expected_csv_file:
                        expected_csv_data = expected_csv_file.read().strip()
                    self.assertEqual(expected_csv_data, actual_csv_data)
            else:
                for data1 in data["files"]:
                    with open(data1["output_file_name"],
                              encoding="utf-8") as actual_csv_file:
                        actual_csv_data = actual_csv_file.read().strip()
                    with open(data["expected_file"],
                              encoding="utf-8") as expected_csv_file:
                        expected_csv_data = expected_csv_file.read().strip()

                    self.assertEqual(expected_csv_data, actual_csv_data)

    def test_cdcpm25_mismatched_five_digit_fips_cleans_temp_files(self):
        import tempfile
        from unittest import mock
        try:
            from . import parse_air_quality as paq
        except ImportError:
            import parse_air_quality as paq

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "in")
            out_dir = os.path.join(tmpdir, "out")
            os.makedirs(in_dir)
            os.makedirs(out_dir)
            bad_csv = os.path.join(in_dir, "CDCPM25_input_0.csv")
            with open(bad_csv, "w", encoding="utf-8") as f:
                f.write("year,date,statefips,countyfips,pm25_mean_pred\n"
                        "2022,01JAN2022,6,48301,9.5\n")
            cfg = [{
                "import_name":
                    "CDCPM25",
                "shard_by_year":
                    True,
                "files": [{
                    "input_file_name": "CDCPM25_input_0.csv",
                    "output_file_name": "CDCPM25.csv",
                }],
            }]
            with mock.patch.object(paq.logging,
                                   "fatal",
                                   side_effect=RuntimeError("fatal")):
                with self.assertRaises(RuntimeError):
                    clean_air_quality_data(cfg, "CDCPM25", in_dir, out_dir)
            self.assertEqual(os.listdir(out_dir), [])

    def test_cdcpm25_all_non_numeric_rows_raises_and_cleans_temp_files(self):
        import tempfile
        from unittest import mock
        try:
            from . import parse_air_quality as paq
        except ImportError:
            import parse_air_quality as paq

        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "in")
            out_dir = os.path.join(tmpdir, "out")
            os.makedirs(in_dir)
            os.makedirs(out_dir)
            bad_csv = os.path.join(in_dir, "CDCPM25_input_0.csv")
            with open(bad_csv, "w", encoding="utf-8") as f:
                f.write("year,date,statefips,countyfips,pm25_mean_pred\n"
                        "2022,01JAN2022,6,37,.\n")
            cfg = [{
                "import_name":
                    "CDCPM25",
                "shard_by_year":
                    True,
                "files": [{
                    "input_file_name": "CDCPM25_input_0.csv",
                    "output_file_name": "CDCPM25.csv",
                }],
            }]
            with mock.patch.object(paq.logging,
                                   "fatal",
                                   side_effect=RuntimeError("fatal")):
                with self.assertRaises(RuntimeError):
                    clean_air_quality_data(cfg, "CDCPM25", in_dir, out_dir)
            self.assertEqual(os.listdir(out_dir), [])

    def test_cdcpm25_year_shard_boundaries_keep_all_rows(self):
        import csv
        import tempfile

        years = [
            2001, 2005, 2006, 2010, 2011, 2015, 2016, 2020, 2021, 2022, 2026
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            in_dir = os.path.join(tmpdir, "in")
            out_dir = os.path.join(tmpdir, "out")
            os.makedirs(in_dir)
            os.makedirs(out_dir)
            in_csv = os.path.join(in_dir, "CDCPM25_input_0.csv")
            with open(in_csv, "w", encoding="utf-8") as f:
                f.write("year,date,statefips,countyfips,pm25_mean_pred\n")
                for y in years:
                    f.write(f"{y},01JAN{y},6,37,10.0\n")
            cfg = [{
                "import_name":
                    "CDCPM25",
                "shard_by_year":
                    True,
                "files": [{
                    "input_file_name": "CDCPM25_input_0.csv",
                    "output_file_name": "CDCPM25.csv",
                }],
            }]
            clean_air_quality_data(cfg, "CDCPM25", in_dir, out_dir)

            expected_years = {
                0: ["2001", "2005"],
                1: ["2006", "2010"],
                2: ["2011", "2015"],
                3: ["2016", "2020", "2021", "2022", "2026"],
            }
            total_rows = 0
            for idx, exp in expected_years.items():
                shard_path = os.path.join(out_dir, f"CDCPM25_{idx}.csv")
                with open(shard_path, encoding="utf-8") as sf:
                    got = [row["year"] for row in csv.DictReader(sf)]
                self.assertEqual(got, exp)
                total_rows += len(got)
            self.assertEqual(total_rows, len(years))

    def tearDown(self):
        for data in TEST_DATA:
            shutil.rmtree(data["output_dir"], ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
