# Importing FBI Hate Crime Data

This directory contains scripts to import FBI Hate Crime Data into Data Commons. It supports two main import processes:
1.  **FBIHateCrimePublications**: Processes individual data tables from the FBI's annual Hate Crime Statistics publications. This is a fully automated autorefresh import.
2.  **FBIHateCrime**: Generates detailed aggregations from a master hate crime incident file.

---

## 1. FBI Hate Crime Publications Import (`FBIHateCrimePublications` - Autorefresh)

This process imports data from specific tables published annually by the FBI (Tables 1 through 14, from 2020 onward).

### Details

#### Implementation
Each publication table (e.g., Table 1, Table 14) has a corresponding directory (`table1/`, `table14/`) containing a `preprocess.py` script. `download_fbi_publication_data.py` downloads each available year's publication ZIP from the FBI CDE signed-URL endpoint (`https://cde.ucr.cjis.gov/LATEST/s3/signedurl?key=additional-datasets/hate-crime/hate_crime_<YEAR>.zip`) and extracts the 14 national publication Excel files (supporting both 2020–2023 `Table_<N>_...` and 2024+ `Hate_Crime_Table_<N>_...` filenames while ignoring nested `State Cuts` subdirectories and unpublished years that return an empty JSON response).

#### Dynamic Table Discovery & Parsing (`table_parser.py`)
Rather than hardcoding per-year file paths, `header` row indices, `skipfooter` counts, or column layouts in `table_config.json`, all 14 preprocessing scripts use `table_parser.py` to:
- Discover every downloaded `hate_crime_publication_<YYYY>_data` directory dynamically.
- Detect header rows, data boundaries (stripping footnotes and trailing blank rows), and canonical column names directly from each Excel sheet's headers (raising an error if an unexpected column header appears in a future release).
- Automatically handle multi-year FBI schema variations, including:
  - Optional `Human trafficking` (2022–2024) and the 2025 split into `Human trafficking, Commercial sex acts` and `Human trafficking, Involuntary servitude` in Tables 2, 3, 4, 7, and 11.
  - Variable Federal/Territory trailing rows in Tables 11 and 12 (retaining `Total`, US states, DC, and US territories such as Guam while skipping `Territories`/`Federal` headers and federal agency rows).
  - Both `'Cities'` (2020–2023) and `'City'` (2024+) agency types and optional `Agency unit` (2020) / `Campus/Unit/Office` (2025+) columns in Tables 13 and 14. Note that starting in 2024, FBI removed per-state `Total` rows from Table 13; `table13/preprocess.py` emits source-present rows only (city rows for 2024+, plus state totals where present in 2020–2023).

`table_config.json` is retained only for backward compatibility with legacy unit-test helpers.

#### Running Unit Tests
From the repository root:

```bash
./run_tests.sh -p scripts/fbi/hate_crime
```

#### Golden Data & Annual Refresh Validation (`golden_data/`)
`validation_config.json` enforces nine `GOLDENS_CHECK` rules using CSV fixtures under `golden_data/`:
- `golden_summary_report_t1t10.csv` and `golden_summary_report_table11.csv`–`table14.csv` verify exact `StatVar`, `Units`, `MeasurementMethods`, `ScalingFactors`, `MinDate`, `observationPeriods`, and `NumPlaces` against `input0`–`input4` `genmcf/summary_report.csv`.
- `golden_observations_table11.csv`–`table14.csv` verify expected `Geo` place coverage against `table11_output.csv`–`table14_output.csv`.

**Important for future annual FBI releases (2026+):**
- **Keep `NumPlaces` and add new data to the golden files rather than dropping columns.**
- Tables 13–14 report city and law-enforcement agency participation, whose `NumPlaces` count legitimately grows with each annual FBI release (e.g., `4,096`/`4,045` → `4,877`/`4,826` on Table 13 and `10,131` → `10,675` on Table 14 for 2024–2025). Tables 11–12 can also grow when additional US territories begin reporting (e.g., Guam `geoId/66` added in 2024–2025, `52` → `53`), and new FBI offense/bias categories can introduce new StatVars (e.g., the 2025 `HumanTraffickingInvoluntaryServitude` split).
- When a new annual release triggers `check_goldens_table11`–`table14` mismatches on `NumPlaces`:
  1. Confirm via `differ_summary.json` and `genmcf/report.json` that there are no unintended deletions, missing references, or parser regressions.
  2. Update `NumPlaces` and append any newly introduced StatVars in `golden_summary_report_t1t10.csv` and `golden_summary_report_table11.csv`–`table14.csv` from the verified `input0`–`input4` `genmcf/summary_report.csv` outputs.
  3. Append any newly reporting states or territories to `golden_observations_table11.csv` and `golden_observations_table12.csv`.
  4. Note: `manifest.json` `source_files` does not need to list `golden_data/*`; `import-automation/validator/staging.py` symlinks golden files directly from the repository.

#### Combining Tables 1-10
A shell script, `run.sh`, is provided to combine the cleaned CSV outputs from `table1/` through `table10/` into a single file: `tables1-10/t1tot10_combined.csv`. It also copies the TMCF file from `table1/` to serve as the template for the combined data, as these tables represent a single logical dataset in the manifest.

#### Data Caveats
- The output MCF generated from these files is not used due to the change in populationType from 'CriminalIncidents' to 'HateCrimeIncidents' and removal of the 'isHateCrime' property in the statvar definitions. The definitions for the statvars come from the hate crime aggregation scripts.
- New Jersey is missing data for the year 2012 in publications 11 and 12.
- Data for a few locations of crime (publication 10) are missing for certain years.

### Steps

#### Step 1: Download Raw Data
Run the script to download the latest hate crime publication tables. This script will create a `hate_crime_publication_data` directory and place the downloaded files inside.

```bash
python3 download_fbi_publication_data.py
```

#### Step 2: Preprocess Publication Tables
For each publication table you want to import, run its preprocessing script.

```bash
# Navigate to the table's directory
cd table<publication_number>

# Run the preprocessing script
python3 preprocess.py
```

#### Step 3: Combine Tables 1-10
After preprocessing tables 1 through 10, run the combination script from the `hate_crime` directory:

```bash
sh run.sh
```

---

## 2. FBI Hate Crime Aggregations Import (`FBIHateCrime` - Full Autorefresh)

This process generates a wide range of statistical aggregations from a single, master CSV file containing individual hate crime incidents.

### Details

#### Implementation
The `preprocess_aggregations.py` script reads the master `hate_crime.csv` file from the local `hate_crime_data/` directory. It processes this file to create numerous aggregations based on different facets like bias motivation, location, offender demographics, etc.

The script outputs individual CSV files for each aggregation to ease debugging, along with a final combined `aggregation.csv` file. All outputs are placed in the `aggregations/` directory.

#### Final MCF Modifications
The output MCF file requires manual changes to align with the final StatVar definitions:
- Drop the `isHateCrime` property.
- Change `populationType` to `HateCrimeIncidents`.
- Convert `biasMotivation: dcs:TransgenderOrGenderNonConforming` to `biasMotivation: dcs:gender` and add `targetedGender: dcs:TransgenderOrGenderNonConforming`.
- Add the `offenderType` property with values from `KnownOffender`, `KnownOffenderRace`, `KnownOffenderEthnicity`, or `KnownOffenderAge` where applicable.

### Steps

#### Step 1: Download Master Data File
Run the script to download the master hate crime data file. This will download and place the `hate_crime.csv` file into the `hate_crime_data/` directory.

```bash
python3 download_fbi_hate_crime_data.py
```

#### Step 2: Run Aggregation Script
To generate all aggregations from the master file:

```bash
python3 preprocess_aggregations.py
```

---

## Future Improvements & TODOs : b/433653837

* Automate MCF modifications : Current output MCF requires manual modifications to use it further, need to make the script do these manaul changes.
* Test script creation : Create test script for preprocess_aggregation.py
