# US Census PEP: Population Estimate by Race

## About the Dataset
This import includes the Population Count Estimates by Race for the United States from the year 1900 to latest year data on a yearly basis.

The population is categorized by Race:
AmericanIndianAndAlaskaNativeAlone,AsianAlone,BlackOrAfricanAmericanAlone,WhiteAlone,NativeHawaiianAndOtherPacificIslanderAlone
 

### Download URL
The data in txt/csv formats are downloadable from within "https://www2.census.gov/programs-surveys/popest/tables" and "https://www2.census.gov/programs-surveys/popest/datasets". The actual URLs are listed in input_url.json.

#### API Output
These are the attributes that we will use
| Attribute      					| Description                                                 				|
|-------------------------------------------------------|---------------------------------------------------------------------------------------|
| Geographic Area  					| The Year and Month ofpopulation estimates provided. 					|
| Total  				          	| The total estimate  population by race in the US. 					|
| white                                       		| The Total EstimatIon of Population by White alone  in the US				|
| Black Or African American    				| Total Estimation of Population by Black Or African American  in the US. 		|
| American Indian and Alaska Native  		   	| Total Population Estimate by American Indian And Alaska Native in the US.  		|
| Asian                         			| Totol population estimation by Asian Alone in the US. 		        	|
| Native Hawailan and Other Pacific Islander    	| Total Population Estimation by Native Hawailan and Other Pacific Islander		|
| Two or More Races                             	| Population Estimation By Two or More Races						|
#### Cleaned Data
Cleaned data will be inside [Output/USA_Population_Count_by_Race.csv] as a CSV file with the following columns.

- Year
- geo_ID
- Count_Person_USAllRaces
- Count_Person_WhiteAlone
- Count_Person_BlackOrAfricanAmericanAlone
- Count_Person_AmericanIndianOrAlaskaNativeAlone
- Count_Person_AsianAlone
- Count_Person_NativeHawaiianAndOtherPacificIslanderAlone
- Count_Person_White
- Count_Person_Black
- Count_Person_AsianOrPacificIslander
- Count_Person_AmericanIndianOrAlaskaNative
- Count_Person_TwoOrMoreRace
- Count_Person_NonWhite

#### MCFs and Template MCFs
- [Output/USA_Population_Count_by_Race.mcf]
- [Output/USA_Population_Count_by_Race.tmcf]

### Running Tests

Run the test cases

```/bin/python3 scripts/us_census/pep/population_estimate_by_race/preprocess_test.py```

[Updated the script on November 06, 2024]
Downloading input files is now integrated into preprocess.py, eliminating the need to run the separate download.sh script. 
All source file URLs, including future URLs adhering to the same structure, are centrally managed in the input_url.json file.
All input files required for processing should be stored within the designated "input_files" folder.


### Downloading and Processing Data

To perform "download and process", run the below command:
    python3 preprocess.py 

Running this command generates input_fles and csv, mcf, tmcf files


   If you want to perform "only process", run the below command:

        python3 preprocess.py --mode=process
        
   If you want to perform "only download", run the below command:

        python3 preprocess.py --mode=download

## Historic Data Split & Refresh Verification

- **Frozen pre-2010 data (`--historic_before=2010`):** Automated runs pass `--historic_before=2010` in `manifest.json` so frozen pre-2010 Census decade buckets (`1900-2009`) are skipped during download/processing and served from the import's GCS `historic/` MCF folder (`<import_gcs_dir>/historic/*.mcf`). Years `2010+` are always fetched live with polite retries, WAF HTML detection, and retry-only `?_cb=` cache-busting (no raw CSV/TSV cache or silent fallback). Pass `--historic_before=0` to run a full historical download locally.
- **Input split change:** The `before_2000` `import_inputs` entry was removed from `manifest.json` because 100% of pre-2000 observations are served from `historic/`.
- **Combined `ImportDiffer` verification:** When changing the historic cutoff or input split, run `tools/import_differ/import_differ.py` comparing combined current (`input*` + `historic/`) against the previous prod baseline (`input*` + any prior `historic/`) to confirm `deleted_obs_count == 0` and verify any modified observations before promoting.
