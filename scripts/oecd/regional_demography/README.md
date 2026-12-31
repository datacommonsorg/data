# Importing OECD Regional Demography Statistics Datasets Into Data Commons

## About the Dataset

### Download URL

<https://stats.oecd.org/index.aspx?DataSetCode=REGION_DEMOGR> is the overall link for regional demographics dataset. You can click on export menu and get .csv files for the specific dataset.


Note: Downloaded data was truncated to 1M data points as the Export UI [suggests](https://user-images.githubusercontent.com/4375037/104984023-d068f900-59c2-11eb-9d0e-2d5cb4691677.png). For population, since its data is over 1M, download the [Ready-made files](https://user-images.githubusercontent.com/59888187/106089544-fa19d280-60dc-11eb-9fa9-744c4ca2c9de.png) instead, name it as REGION_DEMOGR_population.csv before running preporocess_csv. The current prod one is stored [here](https://pantheon.corp.google.com/storage/browser/_details/datcom-source-data/oecd/regional_demography/population/REGION_DEMOGR_population.csv?authuser=0&project=datcom-204919).


### Overview

There are multiple datasets under the Regional Demography database.
We have a subdirectory for each imported Regional Demography dataset:

- [deaths](../../../statvar_imports/oecd/regional_demography/deaths): Deaths by 5-year age groups, OECD countries (CTRY), large (TL2), and small (TL3) regions (migrated to StatVar Processor)
- [life_expectancy_and_mortality](life_expectancy_and_mortality): Life Expectancy and Mortality, large TL2 and small TL3 regions
- [mortality](mortality): **[Archived]** Legacy Regional Demography mortality rates by age and sex (retired endpoint; historical data through 2022 remains live)
- [pop_density](pop_density): Population density and area, large TL2 and small TL3 regions
- [population](population): Population by 5-year age groups, large TL2 and small TL3 regions


### Notes and Caveats

This import currently relies on place name resolver to map statistics to a place DCID.
This has some issues, which we are working on, but in the meantime, contact us for more information.

## Import Artifacts

### OECD ID to DCID mapping

[regid2dcid.json](regid2dcid.json): maps OECD IDs to DCIDs. See the section "Getting/Improving DCIDs for OECD geos" for updating the mapping.

### Raw Data

In each subdirectory, the source CSVs are saved as `REGION_DEMOGR_{subdirectory name}.csv`, except population. 

Population raw data is stored [here](https://pantheon.corp.google.com/storage/browser/_details/datcom-source-data/oecd/regional_demography/population/REGION_DEMOGR_population.csv?authuser=0&project=datcom-204919) since it's quite big. 
To copy raw CSV into the population directory, run:
```bash
gcloud storage cp gs://datcom-source-data/oecd/regional_demography/population/REGION_DEMOGR_population.csv .
```

Population raw CSV is missing data for region_id CL16. To add the missing data, we created manual_curated_population.csv with command 

```
awk 'BEGIN { FS = "," }; {if (NR==1 || $3=="\"CL16\"")  {print}}' REGION_DEMOGR_population_tl2.csv  > manual_curated_population.csv
```
REGION_DEMOGR_population_tl2.csv is downloaded from [here](
https://user-images.githubusercontent.com/59888187/106540945-d7f5cb00-64b5-11eb-97ee-f44348546672.png).

### Cleaned Data

In each subdirectory, the cleaned CSVs are saved as `OECD_{subdirectory name}_cleaned.csv`, except population. 

To re-generate population cleaned CSV, see Generating Artifacts section.


### StatisticalVariable MCF files

In each subdirectory, the StatisticalVariable MCF files are saved as `OECD_{subdirectory name}_stat_vars.mcf`.

IMPORTANT: These StatisticalVariable MCFs are only preliminary StatVar MCFs
for the import procedure--they use WDI indicators to distinguish DCIDs;
please contact support@datacommons.org to ask them to add the StatVars to
the human readable StatVar file `manual_wdi_stat_vars.mcf`.

### StatVarObservation Template MCF files

In each subdirectory, the StatVarObservation template MCF files are saved as `OECD_{subdirectory name}.tmcf`.

### Script

The script file `preprocess_csv.py` in each subdirectory is used to download, process and generate cleaned CSV and template MCF files.

## Generating Artifacts

To generate the cleaned csv and template MCF files, run

- To download the input file of the particular file run-
```bash
python3 preprocess_csv.py --mode=download
```

- To process the input file of the particular file run-
```bash
python3 preprocess_csv.py --mode=process
```

- To download and process the input file of the particular file run-
```bash
python3 preprocess_csv.py
```

- To run the test scripts
```bash
python3 -m unittest process_csv_test.py
```

For population, following the Raw Data section, first copy its raw data to population direction. 
Then run the same preprocess_csv command, it will generate artifacts as well as cleaned CSV.

## Getting/Improving DCIDs mappings for OECD geos

To update [regid2dcid.json](regid2dcid.json):

1. Download the List of regions and typologies xls file.

   NOTE: this is already done and saved as [geos.csv](geos.csv).
   Only do this step if for some reason you feel that file needs updating.

   The xls file can be found [in the info sidebar](https://screenshot.googleplex.com/4F5bJXpM7tqc7ba) of the regional
   demographics dataset
   [page](https://stats.oecd.org/index.aspx?DataSetCode=REGION_DEMOGR)

   Export the "List of regions" sheet to CSV and save it in this directory.

1. Clean the CSV: `python3 clean_geos_csv.py`

   - This is where we **append a place type to the place name**,
     such as "AdministrativeArea1", as a hint to the place name resolver.
   - This is also where we **remove regions that are statistical
     regions, non official regions, etc.** Essentially, we want to
     keep places that are real administrative areas.

     - Whether places are statistical, administrative, or
       other regions are determined based on the
       [OECD Regions at a Glance Documentation](https://www.oecd-ilibrary.org/sites/reg_glance-2016-en/1/3/1/index.html?itemId=/content/publication/reg_glance-2016-en&_csp_=c935435269a6598b27c5166da7d1ad21&itemIGO=oecd&itemContentType=book#ID1d8692e3-637b-4fdc-9097-245b08f9948a) and further Googling.

     Note: After further investigation/improved understanding of the regions,
     update the special casing logic in this file.
     E.g. when we realize that Japan TL2 is actually not an AdminArea,
     but TL3 is, we should add a special case to append "AdministrativeArea1"
     to the place names of TL3 regions, not the TL2 regions. (This is a TODO).

1. Use the `place_name_resolver` tool to add a `dcid` column to the CSV:

   ```
   go run ../../../tools/place_name_resolver/resolver.go --in_csv_path=geos_cleaned.csv --out_csv_path=geos_resolved.csv --maps_api_key=YOUR_API_KEY
   ```

1. Clean the resolved CSV: `python3 clean_geos_resolved_to_dict.py`

   - This is where we take the CSV result of the `place_name_resolver` tool
     and create [regid2dcid.json](regid2dcid.json).
   - Here, we **discard certain `dcid` column results** from `place_name_resolver`,
     when we know we can derive the DCIDs from OECD IDs.
     - For countries, we directly use `"country/" + OECDId`.
     - For NUTS regions (those present in [region_nuts_codes.json](region_nuts_codes.json)), we directly use `"nuts/" + OECDId`.
     - For US states, we directly use `"geoId/" + OECDId_without_the_US_prefix`.
   - Furthermore, if the `place_name_resolver` tool assigned the same DCID to multiple regions,
     we **remove the later occurrences so that there is no conflict**.

     Note: After further investigation/improved understanding of the regions,
     update the special casing logic in this file.
     E.g. when we realized that USA TL2 OECD IDs are based on FIPS codes,
     we added a special case to discard the resolver output in favor of
     creating DCIDs based on the OECD ID.

## Geo Resolution Tracking

Run `python3 gen_place_mapping_stats.py > stats.txt` to regenerate the
[geo resolution statistics](stats.txt). The diffs in [stats.txt](stats.txt) will help track
geo resolution changes. If the file is open in an IDE, remember to save
the edits from running the script.

To track changes to the final OECD region ID to DCID map (which uses the geo
resolution results but overwrites countries, NUTS, USA states, and other special
cases as specified in
[clean_geos_resolved_to_dict.py](clean_geos_resolved_to_dict.py)) just look at diffs in
[regid2dcid.json](regid2dcid.json).
