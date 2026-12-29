# Ireland_Census
This import includes Ireland Demographics, Health and Economy data from Central Statistics Office(CSO) by country, county and city levels.

- source urls:
    - `https://data.cso.ie/table/FY002`
    - `https://data.cso.ie/table/VSD30`
    - `https://data.cso.ie/table/VSD31`
    - `https://data.cso.ie/table/VSA30`
    - `https://data.cso.ie/table/VSA09`
    - `https://data.cso.ie/table/VSD24` (historical archive 2007–2019 external causes)
    - `https://data.cso.ie/table/VSA101` (2020–latest finalized Deaths Occurring, external causes by county)
    - `https://data.cso.ie/table/VSD54` (2022–latest provisional Deaths Registered, external causes by county)
    - `https://data.cso.ie/table/VSD51` (2022–latest provisional Deaths Registered, national 6-cause external breakdown)
    - `https://data.cso.ie/table/VSA03`
    - `https://data.cso.ie/table/FY003B`
    - `https://data.cso.ie/table/FY001`
    - `https://data.cso.ie/table/FY031`
    - `https://data.cso.ie/table/CNA22` (historical archive 1981–2016 employment)
    - `https://data.cso.ie/table/FY047A` (Census 2022 employment by administrative county)

- how to download and preprocess data:
    - `download_script.py` downloads all 15 CSO PxStat CSV tables unmodified into `input_files/` using `util/download_util.py` and `config.py`.
    - `preprocess.py` writes three merged/deduplicated CSVs into `staged_inputs/` (leaving all raw downloads in `input_files/` unmodified):
        1. `staged_inputs/suicides_with_aa1_aa2.csv`: removes State-level 2008–2021 rows from `VSD30` that overlap with `VSD31` (1950–2021).
        2. `staged_inputs/population_by_employment.csv`: merges historical `CNA22` (1981–2016) with Census 2022 `FY047A` (filtered to `Population Aged 15 Years and Over` and `All ages`), normalizing CSO administrative county names (including CSO's double-spaced `Mayo  County Council` typo) to match `places_resolver.csv`.
        3. `staged_inputs/deaths_from_external_causes.csv`: merges historical `VSD24` (2007–2019), `VSA101` (2020–latest finalized Deaths Occurring), `VSD54` (latest provisional Deaths Registered by county), and `VSD51` (latest provisional Deaths Registered national 6-cause breakdown, filtered to `Both sexes` and `All ages`), dynamically prioritizing finalized occurrence data over provisional registrations without hardcoded year caps.

- type of place: Demographics, Administrative Area 1 and Administrative area 2 level.

- statvars: Demographics and Subnational.

- place_resolution: Places resolved to wikidataId in place_resolver sheet separately.

#### To Download the files, run:

`python3 download_script.py`

Notes: Raw source files are downloaded unmodified into `input_files/`.

`python3 preprocess.py`

Notes: Preprocessed merged files are written into `staged_inputs/`.

#### To Process the files, run:

`sh run.sh`

#### To Run unit and StatVar processor tests:

```bash
python3 -m unittest discover -v -s statvar_imports/ireland_census -p '*_test.py'
python3 statvar_imports/statvar_imports_test.py --test_root=statvar_imports/ireland_census
```
