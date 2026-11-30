# Indonesia Census - Health (`Indonesia_Census_Health`) StatVar Import Document

## 1. Overview & Provenance
* **Import Name:** `Indonesia_Census_Health`
* **Import Group:** `auto1w`, `country` (`international_stats`)
* **Source Agency:** Badan Pusat Statistik (BPS - Statistics Indonesia)
* **Provenance URL:** `https://webapi.bps.go.id/developer/` *(Official BPS WebAPI developer portal, HTTP 200 OK from GCP; human-browsable BPS HTML pages such as `https://www.bps.go.id/` and `https://www.bps.go.id/en/statistics-table?subject=519` return Cloudflare HTTP 403 `cf-mitigated: challenge` from GCP datacenter IPs.)*
* **Source Data URL:** `https://webapi.bps.go.id/developer/`
* **Data Download URL (BPS WebAPI):**
  * `https://webapi.bps.go.id/v1/api/list/model/th/domain/0000/var/{var_id}/lang/eng/`
  * `https://webapi.bps.go.id/v1/api/list/model/data/domain/0000/var/{var_id}/th/{th_ids}/lang/eng/`
  * `https://webapi.bps.go.id/v1/api/view/domain/0000/model/statictable/lang/ind/id/{table_id}/`
* **Release Frequency / Refresh Schedule:** Weekly check (`0 05 * * 1`, matching `Indonesia_Census_Demographics`, `Indonesia_Census_Crime`, `Indonesia_Census_Labor`, `Indonesia_Census_Education`, and `auto1w`; `P1Y` source release frequency)
* **Date Range in KG:** `2000` – `2025`
* **Total Observations:** `33,757` observations across `61` `StatisticalVariable` nodes (`16` existing KG StatVars + `45` new Health StatVars declared in `indonesia_statvar.mcf`) and `553` unique place DCIDs (`553` place-name rows in `indonesia_health_places_resolved.csv` covering `country/IDN`, `38` Provinces, and `514` Regencies/Cities).

---

## 2. Datasets Covered

1. **Mortality**
   - **Life Expectancy by Regency/City & Gender (`var_id=455`, `2010–2024`)**: `input_files/life_expectancy_by_regency_city_and_gender.csv` (`LifeExpectancy_Person_Male`, `LifeExpectancy_Person_Female`, `unit: dcid:Years`).
   - **Infant Mortality Rate by Province (`var_id=1584`, `2012, 2017`)**: `input_files/infant_mortality_rate_by_province.csv` (`Count_MortalityEvent_AsAFractionOf_Count_BirthEvent_LiveBirth`, `scalingFactor: 1000`).
2. **Disease**
   - **Disease Cases by Province (`var_id=42`, `2007–2015`)**: `input_files/disease_cases_by_province.csv` (`8` disease incident count StatVars: Malaria, Tuberculosis, Pneumonia, Leprosy, Tetanus Neonatorum, Measles, Diarrhea, DHF).
   - **Malaria Incidence per 1,000 Population (`var_id=1393`, `2010–2021`)**: `input_files/malaria_incidence_per_1000_population.csv` (`Count_MedicalConditionIncident_ConditionMalaria_AsAFractionOf_Count_Person`, `scalingFactor: 1000`).
   - **Tuberculosis Incidence per 100,000 Population (`var_id=1763`, `2015–2021`)**: `input_files/tuberculosis_incidence_per_100000_population.csv` (`Count_MedicalConditionIncident_ConditionTuberculosis_AsAFractionOf_Count_Person`, `scalingFactor: 100000`).
   - **AIDS Cases by Province (`table_id=1569`, `2008–2012`)**: `input_files/aids_cases_by_province.csv` (`5` AIDS StatVars: `Annual_Count_MedicalConditionIncident_AIDS_ConfirmedCase`, `Annual_CumulativeCount_MedicalConditionIncident_AIDS_ConfirmedCase`, `Annual_Count_MedicalConditionIncident_AIDS_PatientDeceased`, `Annual_Count_MedicalConditionIncident_AIDS_NewlyConfirmedCase`, and `Annual_CumulativeCount_MedicalConditionIncident_AIDS_ConfirmedCase_AsAFractionOf_Count_Person` with observation `scalingFactor: 100000`).
   - **Health Complaint by Province (`table_id=1617`, `2009–2025`)**: `input_files/health_complaint_by_province.csv` (`6` StatVars by sex and urban/rural classification with matching subgroup denominators `Count_Person_{Female,Male,Rural_Female,Urban_Female,Rural_Male,Urban_Male}`).
3. **Risk Factors**
   - **Smoked Tobacco Aged 15+ by Province (`var_id=1435`, `2015–2025`)**: `input_files/smoked_tobacco_by_province.csv` (`Count_Person_15OrMoreYears_Smoking_AsFractionOf_Count_Person_15OrMoreYears`).
   - **Obesity Prevalence Aged 18+ by Urban/Rural (`var_id=1481`, `2007–2018`)**: `input_files/obesity_prevalence_by_urban_rural.csv` (`3` StatVars: `Percent_Person_Obesity`, `Count_Person_18OrMoreYears_Obesity_Urban_AsAFractionOf_Count_Person_18OrMoreYears_Urban`, `Count_Person_18OrMoreYears_Obesity_Rural_AsAFractionOf_Count_Person_18OrMoreYears_Rural`).
   - **Obesity Prevalence Aged 18+ by Sex (`var_id=1781`, `2007–2018`)**: `input_files/obesity_prevalence_by_gender.csv` (`2` StatVars: `Count_Person_18OrMoreYears_Male_Obesity_AsAFractionOf_Count_Person_18OrMoreYears_Male`, `Count_Person_18OrMoreYears_Female_Obesity_AsAFractionOf_Count_Person_18OrMoreYears_Female`).
   - **Contraception Method Among Married Women Aged 15–49 (`var_id=218`, `2000–2024`)**: `input_files/contraception_method_by_province.csv` (`Count_Person_15To49Years_ContraceptionMethod_Female_Married_AsAFractionOf_Count_Person_15To49Year_Female_Married`).
4. **Health Service Utilization**
   - **General Hospitals, Special Hospitals, & Public Health Centers (`var_id=232`, `2012–2015`)**: `input_files/hospitals_and_public_health_centers_by_province.csv` (`3` facility count StatVars: `Count_HealthEstablishment_GeneralHospitals`, `Count_HealthEstablishment_SpecialHospitals`, `Count_HealthEstablishment_PublicHealthCenters`).
   - **Unmet Need of Health Services by Province (`var_id=1402`, `2015–2025`)**: `input_files/unmet_need_of_health_services_by_province.csv` (`Percent_Person_UnmetNeedForHealthServices`, `populationType: dcid:Person`, `measuredProperty: dcid:percent`, `healthCareAccessStatus: dcid:UnmetNeedForHealthServices`, `unit: dcid:Percent`).
   - **Outpatient Treatment by Province & Sex (`table_id=1620`, `2009–2025`)**: `input_files/outpatient_treatment_male_by_province.csv` and `input_files/outpatient_treatment_female_by_province.csv` (`26` StatVars: `Percent_Person_{Female,Male}_OutpatientTreatment_<FacilityType>`, `populationType: dcid:Person`, `measuredProperty: dcid:percent`, `healthCareUtilization: dcid:OutpatientTreatment`, `healthEstablishmentType: dcid:<FacilityType>`, `unit: dcid:Percent`).

---

## 3. Custom Preprocessing, Schema Modeling, & Differ Notes

- **BPS WebAPI Normalization (`download.py`)**:
  - Archives raw JSON responses in `raw_files/` and writes normalized CSV tables into `input_files/`.
  - Prefixes 4-digit year column headers as `Year <YYYY>` (`Year 2000`–`Year 2030`) so `stat_var_processor.py` treats year headers purely as column headers and never matches data cells whose numeric values fall between `2000` and `2030`.
  - Normalizes Indonesian dot and space thousands separators (e.g., `4.969` -> `4969`, `2 727` -> `2727`) and comma decimal separators (e.g., `11,34` -> `11.34`), normalizes abbreviated province names (`KEP. BANGKA BELITUNG` -> `Kepulauan Bangka Belitung`, `Kep. Riau` -> `Kepulauan Riau`), and strips redundant `Jumlah` (`100.00%` total) columns in static table `1620`.
- **Canonical Schema & StatVar Modeling (`indonesia_health_schema.mcf` & `statvar_remap.csv`)**:
  - Uses canonical (non-provisional) Google3 schema definitions (`dcschema.mcf`, `dcschema_enum_instances.mcf`, `schema.mcf`, `vertical_spec.textproto`, `stat_var_group_spec.mcf`, `indonesia_statvar.mcf`) — no `isProvisional: dcs:True` nodes and no `healthServiceType` workaround.
  - Models population-percentage metrics (`Unmet Need of Health Services` and `Outpatient Treatment` across 13 facility types × 2 sexes) under `populationType: dcid:Person` with `measuredProperty: dcid:percent` (`Percent_Person_UnmetNeedForHealthServices` and `Percent_Person_{Female,Male}_OutpatientTreatment_*`), while keeping genuine hospital/PHC facility counts under `populationType: dcid:HealthEstablishment` (`Count_HealthEstablishment_{GeneralHospitals,SpecialHospitals,PublicHealthCenters}`).
  - Uses single non-concatenated `Or`-joined `HealthEstablishmentTypeEnum` nodes (`DoctorPracticeOrPolyclinic`, `PracticingDoctorOrMidwife`, `JointClinicOrDoctorPractice`, `VillageMaternityClinicOrIntegratedServiceOrMedicalCenter`, `PracticeTraditionalOrAlternativeMedicine`).
  - `manifest.json` scopes `import_inputs[0].node_mcf` strictly to `output_files/*_stat_vars.mcf` (keeping `indonesia_health_schema.mcf` in `--existing_schema_mcf` and `source_files`) so schema nodes and auto-generated `Property` nodes from `*_stat_vars_schema.mcf` are not re-ingested as instance nodes.
  - Uses `statvar_remap.csv` to map generated StatVars to canonical `Indonesia_Census` prod StatVar DCIDs for Smoked Tobacco (`Count_Person_15OrMoreYears_Smoking_AsFractionOf_Count_Person_15OrMoreYears`), Obesity (`Percent_Person_Obesity`, `Count_Person_18OrMoreYears_{Male,Female,Urban,Rural}_Obesity_...`), and Contraception (`Count_Person_15To49Years_ContraceptionMethod_Female_Married_AsAFractionOf_Count_Person_15To49Year_Female_Married`), and resolves existing KG StatVars via `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.
- **Place Resolution & Production Differ Verification (`prod_indonesia_census_baseline`)**:
  - Includes the 4 newly established Papua provinces (`wikidataId/Q115253263` Papua Barat Daya, `wikidataId/Q112810104` Papua Pegunungan, `wikidataId/Q61439296` Papua Selatan, and `wikidataId/Q12486766` Papua Tengah).
  - Disambiguates Gorontalo Province (`vervar['val'] = '7500'`, `wikidataId/Q5067`) vs. Gorontalo Regency (`vervar['val'] = '7502'`, mapped to `Kab. Gorontalo` / `wikidataId/Q24578250`) by BPS `vervar['val']` code.
  - Diffed against live production `dc/base/Indonesia_Census` Health data (`prod_indonesia_census_baseline`, built verbatim from all 14 live prod Health CSVs in `/cns/jv-d/home/datcom/v3_mcf/country/indonesia/` totaling `582` SVOs across 9 StatVars — exact 1-to-1 match with BigQuery `spanner_dc_graph_prod_DEFAULT.KeyValueStore`):
    - **`582` -> `33,757` observations**: `+33,175` added, **`0` modified**, **`0` deleted (`0.0%`)**, `0` deleted schema nodes (`check_deleted_records_percent`: **PASSED**).
    - All 27 remodeled percentage StatVars (`Percent_Person_UnmetNeedForHealthServices` and 26 `Percent_Person_{Female,Male}_OutpatientTreatment_*`) had `0` observations in live production KG (they only existed in unpromoted `20240402` staging CNS), so remodeling causes `0` production KG deletions.
    - Legacy retirement note: The monolithic `Indonesia_Census.textproto` is being split into category-specific imports (Crime, Labor, Demographics, Health, Education) and will be deprecated/removed in a follow-up cleanup CL under `b/575343372` once all category slices have landed.

---

## 4. How to Run

1. **Configure BPS WebAPI Credentials and Download Source Data:**
   Set the `BPS_API_KEY` environment variable (or pass `--api_key=<KEY>` / `--api_key_gcs_path=<PATH>`):
   ```bash
   export BPS_API_KEY="<YOUR_BPS_API_KEY>"
   python3 statvar_imports/indonesia_census/health/download.py \
     --output_dir=statvar_imports/indonesia_census/health/input_files \
     --raw_output_dir=statvar_imports/indonesia_census/health/raw_files
   ```

2. **Run `stat_var_processor.py` to generate CSV, TMCF, and StatVar MCF outputs:**
   ```bash
   python3 tools/statvar_importer/stat_var_processor.py \
     --input_data=statvar_imports/indonesia_census/health/input_files/*.csv \
     --pv_map=statvar_imports/indonesia_census/health/indonesia_health_pvmap.csv \
     --config_file=statvar_imports/indonesia_census/health/indonesia_health_metadata.csv \
     --places_resolved_csv=statvar_imports/indonesia_census/health/indonesia_health_places_resolved.csv \
     --statvar_dcid_remap_csv=statvar_imports/indonesia_census/health/statvar_remap.csv \
     --existing_schema_mcf=statvar_imports/indonesia_census/health/indonesia_health_schema.mcf \
     --existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf \
     --output_path=statvar_imports/indonesia_census/health/output_files/indonesia_health_output \
     --output_counters=statvar_imports/indonesia_census/health/counters/indonesia_health_counters.csv
   ```

3. **Run Unit Tests:**
   ```bash
   ./run_tests.sh -p statvar_imports/indonesia_census/health
   ```
