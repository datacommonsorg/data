## About the Dataset
This dataset has Population Estimates for the National, State and County geographic levels in United States from the year 1900 on a yearly basis till latest year.

The population is categorized by various set of combinations as below:
        
        1. Age, Sex.
        2. Age, Race.
        3. Age, Sex, Race.

### Download URL
The data in txt/csv formats are downloadable from within https://www2.census.gov/programs-surveys/popest/tables and https://www2.census.gov/programs-surveys/popest/datasets. The actual URLs are listed in national/state/county JSON files.


#### API Output
These are the attributes that we will use
| Attribute      					| Description                                                 				|
|-------------------------------------------------------|---------------------------------------------------------------------------------------|
| Year       					| The Year of the population estimates provided. 				|
| Age   				| The Individual Ages or Age Buckets of the population in the US. 						|
| Race   	| Races of the population in the US (https://www.census.gov/topics/population/race/about.html, https://www.census.gov/newsroom/blogs/random-samplings/2021/08/measuring-racial-ethnic-diversity-2020-census.html).  	|
| Sex   				| Gender either Male or Female. 							|



#### Cleaned Data
Cleaned data will be inside [output/usa_population_asr.csv] as a CSV file with the following columns.

- Year
- geo_ID
- SVs
- Measurement_Method
- observation



#### MCFs and Template MCFs
- [output/usa_population_asr.mcf]
- [output/usa_population_asr.tmcf]

### Running Tests

Run the test cases

`/bin/python3 -m unittest scripts/us_census/pep/Population_Estimate_by_ASR/process_test.py`




### Import Procedure

The below script will download the data and clean the data, Also generate final csv, mcf and tmcf files.

`/bin/python3 scripts/us_census/pep/Population_Estimate_by_ASR/process.py`

Execute the 'process.py' script by using the following commands:

  - if you want to perform "download and process", run the below command:

        `python3 process.py

  - if you want to perform "only process", run the below command:

        `python3 process.py --mode=process`
        
  - if you want to perform "only download", run the below command:

        `python3 process.py --mode=download`

### New Implentation:
- [Updated the script on October 29, 2024]
- Downloading input files is now integrated into preprocess.py, eliminating the need to run the separate download.sh script. 
- All source file URLs, including future URLs adhering to the same structure, are centrally managed in the input_url.json file.
- All input files required for processing should be stored within the designated "input_files" folder.

## Historic Data Split & Refresh Verification

- **Frozen pre-2010 data (`--historic_before=2010`):** Automated runs pass `--historic_before=2010` in `manifest.json` so frozen pre-2010 Census decade buckets (`1900-2009`) are skipped during download/processing and served from the import's GCS `historic/` MCF folder (`<import_gcs_dir>/historic/*.mcf`). Years `2010+` are always fetched live with polite retries, WAF HTML detection, and retry-only `?_cb=` cache-busting (no raw CSV/TSV cache or silent fallback). Pass `--historic_before=0` to run a full historical download locally.
- **Combined `ImportDiffer` verification:** When changing the historic cutoff or input split, run `tools/import_differ/import_differ.py` comparing combined current (`input*` + `historic/`) against the previous prod baseline (`input*` + any prior `historic/`) to confirm `deleted_obs_count == 0` and verify any modified observations before promoting.
