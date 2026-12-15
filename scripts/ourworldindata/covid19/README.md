# Importing OurWorldInData Covid19 Data

> **[Archived]**: This import is no longer refreshed because the upstream repository (`owid/covid-19-data`) stopped publishing updates after 2024-08-19 (COVID-19 testing updates ceased after 2022-06-23). Historical data (`2020-01-01` through `2023-04-11`) remains live in Data Commons. Archived source files and metadata snapshots are available in the [public archive](https://console.cloud.google.com/storage/browser/datacommons_public/import/archive/scripts/ourworldindata/covid19/OWID_COVID19/2026_12_02/source_files).

This directory imports [OurWorldInData Covid19 Data](https://github.com/owid/covid-19-data/tree/master/public/data)
into Data Commons. 

The script generates:
- OurWorldInData_Covid19.csv
- OurWorldInData_Covid19.tmcf

and it relies on these statistic variables:
- dcs:CumulativeCount_Vaccine_COVID_19_Administered
- dcs:IncrementalCount_Vaccine_COVID_19_Administered
- dcs:CumulativeCount_MedicalConditionIncident_COVID_19_ConfirmedCase
- dcs:IncrementalCount_MedicalConditionIncident_COVID_19_ConfirmedCase
- dcs:CumulativeCount_MedicalConditionIncident_COVID_19_PatientDeceased
- dcs:IncrementalCount_MedicalConditionIncident_COVID_19_PatientDeceased
- dcs:Count_MedicalConditionIncident_COVID_19_PatientInICU
- dcs:Count_MedicalConditionIncident_COVID_19_PatientHospitalized
- dcs:CumulativeCount_MedicalTest_ConditionCOVID_19
- dcs:IncrementalCount_MedicalTest_ConditionCOVID_19

## Generating Artifacts:

`OurWorldInData_Covid19_StatisticalVariable.mcf` was handwritten.

To generate `OurWorldInData_Covid19.tmcf` and `OurWorldInData_Covid19.csv`, run:

```bash
python3 preprocess_csv.py
```

### Running Tests

```bash
python3 -m unittest preprocess_csv_test
```