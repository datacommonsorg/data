# Randolph Glacier Inventory — Surface Area (`RandolphGlacierInventory_Area`)

## 1. Overview & Provenance

| Field | Value |
| :--- | :--- |
| **Import Name** | `RandolphGlacierInventory_Area` |
| **Source Agency** | Global Land Ice Measurements from Space (GLIMS) / RGI Consortium |
| **Provenance URL** | `https://rgidata.org/` (legacy archive: `https://www.glims.org/RGI/rgi60_dl.html`) |
| **Data Download URL** | `https://cluster.klima.uni-bremen.de/~oggm/rgi/www.glims.org/RGI/rgi60_files/00_rgi60_attribs.zip` (official OGGM mirror of RGI v6.0, `CC-BY-4.0`) |
| **Category / Refresh Schedule** | `STATS` — biweekly check (`0 05 1,15 * *` UTC) |
| **Coverage** | `1,902` large glaciers (`Area >= 50` km²) across 19 RGI v6.0 O1 regions, `1970–2017` |
| **StatVar** | `dcid:SurfaceArea` (`unit: SquareKilometer`, `1,902` observations) |

> **Scope Note:** This import owns **only** the `StatVarObservation` surface-area measurements (`RandolphGlacierInventory_Area`). The sibling `PLACE` import `RandolphGlacierInventory` (which defines the `1,902` `dcs:Glacier` place entities `rgiId/RGI60-*` and their `containedInPlace` spatial containment) remains separate under `scripts/glims/rgi/`. RGI v6.0 is retained (rather than RGI v7.0, which changes all glacier IDs to `RGI2000-v7.0-G-*`) to preserve 100% DCID parity with `RandolphGlacierInventory`.

---

## 2. Architecture & Important Files

* `download.py`: Pure-Python downloader using `requests.Session` + `urllib3.Retry`. Downloads `00_rgi60_attribs.zip` from the live OGGM mirror (with an optional `--gcs_fallback_url` via `util/file_util.py`), rejects HTML soft-404 responses, verifies ZIP CRC integrity and Zip-Slip safety, preserves the unmodified ZIP and 19 raw regional `*_rgi60_*.csv` files under `input_files/raw/`, and writes NUL-sanitized copies (`b'\x00'` → `b'-9'`, checking required `{rgiid, enddate, area}` headers) atomically under `input_files/cleaned/` so `stat_var_processor.py`'s `csv.reader` can consume them directly without `_csv.Error: line contains NUL`. All domain filtering (`Area >= 50`), date extraction, and StatVar mapping remain in `stat_var_processor.py`.
  * *Why not `util/download_util.py` / `util/download_util_script.py`*: `download_util.py` lacks streaming ZIP downloads, HTML soft-404 rejection, Zip-Slip validation, atomic `os.replace`, and HTTP status/byte logging; `download_util_script.py` calls `absl.logging.fatal()` and skips downloads when `Last-Modified` is missing.
* `rgi_area_pvmap.csv`: Maps `rgiid` → `observationAbout: dcid:rgiId/{Data}` (explicit `dcid:` prefix required because `is_place_dcid()` rejects unprefixed IDs containing `-` and `.`), `enddate` → `#Eval` (`'2017'` when negative/empty else `Data[:4]`), and `area` → `value: {Number}`, `populationType: Thing`, `measuredProperty: area`, `statType: measuredValue`, `unit: SquareKilometer`, `#Filter: "Allow=float(value) >= 50"`.
* `rgi_area_metadata.csv`: Minimal non-default `stat_var_processor.py` config (`input_encoding=ISO-8859-1`, `header_rows=1`, `mapped_rows=1`, `word_delimiter=""`, `recon_property="variableMeasured,unit"`, `output_columns="observationAbout,observationDate,value,variableMeasured,unit"`).
* `rgi_area_statvar_remap.csv`: Maps `Area_Thing` → `SurfaceArea` (`key,dcid`) so offline runs resolve identically to `--existing_statvar_mcf=gs://unresolved_mcf/scripts/statvar/stat_vars.mcf`.
* `manifest.json` & `validation_config.json`: Cloud Batch / Airflow 2-step automation specification (`download.py` → `run.sh`) and import-specific validation rules (`MIN_VALUE_CHECK`, `NUM_PLACES_COUNT`, and non-vacuous aggregate `SQL_VALIDATOR`).
* `run.sh`: Processing entry point invoked by `manifest.json` (and locally with `--offline` or `--test-data`) to run `stat_var_processor.py` with `--existing_statvar_mcf`, `--statvar_dcid_remap_csv`, and `--output_counters`.
* `download_test.py` & `test_data/`: Hermetic unit tests for `download.py` (including NUL-byte sanitization), configs, and fixtures (never invoking `stat_var_processor.py`), plus `test_data/rgi_area_{input,output}.csv` and `test_data/rgi_area_output.tmcf`.

---

## 3. Prerequisites & How to Run

From the repository root (`data/`):

1. **Set up Python environment:**
   ```bash
   ./run_tests.sh -r
   source .env/bin/activate
   ```
2. **Download raw RGI v6.0 ZIP, extract unmodified CSVs (`input_files/raw/`), and write NUL-sanitized CSVs (`input_files/cleaned/`):**
   ```bash
   python3 statvar_imports/glims/rgi/download.py \
     --output_dir=statvar_imports/glims/rgi/input_files/raw \
     --cleaned_dir=statvar_imports/glims/rgi/input_files/cleaned
   ```
3. **Generate observations directly with `stat_var_processor.py`:**
   ```bash
   bash statvar_imports/glims/rgi/run.sh
   # Or offline without GCS/DC API:
   bash statvar_imports/glims/rgi/run.sh --offline
   ```
4. **Verify `test_data/` fixtures:**
   ```bash
   bash statvar_imports/glims/rgi/run.sh --test-data
   ```
5. **Run unit tests and code lint:**
   ```bash
   ./run_tests.sh -p statvar_imports/glims/rgi
   ./run_tests.sh -l
   ```

---

## 4. Local Lint, GenMCF & Validation

From the repository root (`data/`), verify the generated TMCF/CSV using the Data Commons import tool and validation runner:

```bash
# 1. Lint & generate resolved instance MCFs + summary_report.csv + report.json
./import-automation/executor/scripts/run_import_tool.sh \
  -o=statvar_imports/glims/rgi/lint_reports lint \
  statvar_imports/glims/rgi/output/rgi6_glaciers_area.tmcf \
  statvar_imports/glims/rgi/output/rgi6_glaciers_area.csv

./import-automation/executor/scripts/run_import_tool.sh \
  -o=statvar_imports/glims/rgi/genmcf_reports -n=4 genmcf \
  statvar_imports/glims/rgi/output/rgi6_glaciers_area.tmcf \
  statvar_imports/glims/rgi/output/rgi6_glaciers_area.csv

# 2. Merge base + import validation configs and run ValidationRunner
MERGED_CFG="$(python3 -c "
from tools.import_validation.validation_config import merge_and_save_config
print(merge_and_save_config(
    'tools/import_validation/validation_config.json',
    'statvar_imports/glims/rgi/validation_config.json',
    'statvar_imports/glims/rgi/genmcf_reports',
))
")"
python3 -m tools.import_validation.runner \
  --validation_config="${MERGED_CFG}" \
  --stats_summary=statvar_imports/glims/rgi/genmcf_reports/summary_report.csv \
  --lint_report=statvar_imports/glims/rgi/genmcf_reports/report.json \
  --validation_output=statvar_imports/glims/rgi/genmcf_reports/validation_output.csv
```

*Expected output profile*: `1,902` observations, `1,902` unique `Glacier` places, `1` StatVar (`SurfaceArea`), `Units = [SquareKilometer]`, dates `1970–2017`, `0` lint errors, and `0` missing references.

---

## 5. Refresh & Maintenance

* Automated refreshes run on the 1st and 15th of each month at `05:00 UTC` (`0 05 1,15 * *`) via Cloud Batch, publishing outputs to `gs://datcom-prod-imports/statvar_imports/glims/rgi/RandolphGlacierInventory_Area/`.
* Every scheduled run fetches `00_rgi60_attribs.zip` fresh from the live OGGM mirror (no stale local cache) and applies no `end_date` cutoff in `rgi_area_pvmap.csv` or `rgi_area_metadata.csv`, so any in-place RGI v6.0 archive update is picked up automatically.
* Unchanged refreshes are automatically marked `SKIP` by the validator.
* If the OGGM mirror URL changes or experiences downtime, pass `--gcs_fallback_url=gs://datcom-prod-imports/statvar_imports/glims/rgi/RandolphGlacierInventory_Area/<version>/source_files/input_files/raw/00_rgi60_attribs.zip` (using a previously published version's retained raw archive or another operator-uploaded GCS copy) or update `DEFAULT_RGI_URL` in `download.py`.

### Why RGI v6.0 Is Intentionally Pinned (No Auto-Discovery of Future Major Versions)

`download.py` intentionally pins the RGI v6.0 attribute archive (`00_rgi60_attribs.zip`) rather than attempting to auto-discover newer major releases (such as RGI v7.0, released September 2023 under `NSIDC-0770`):

* **Static snapshot, not a periodic feed:** RGI is not an annual/rolling time series; major versions are released infrequently (~every 5–6 years) as standalone baseline snapshots under new dataset IDs rather than predictable year-based URLs.
* **Lockstep `PLACE` entity DCID dependency:** `RandolphGlacierInventory_Area` (`STATS`) attaches observations to the `1,902` `Glacier` places defined by the sibling `PLACE` import `RandolphGlacierInventory` using RGI v6.0 DCIDs (`dcid:rgiId/RGI60-XX.XXXXX`). RGI v7.0 replaces those identifiers with `RGI2000-v7.0-G-...`, so auto-upgrading stats alone would cause 100% unresolved place references and 100% deleted series.
* **Breaking URL layout, auth, and schema:** RGI v7.0 distributes per-region archives with renamed columns (`rgi_id`, `area_km2`, etc.) behind NASA Earthdata OAuth on NSIDC, so upgrading requires coordinated changes across the downloader, PV map, and schema.
* **Future upgrade path:** Migrating to RGI v7.0 (or later) should be done as a coordinated migration updating **both** `RandolphGlacierInventory` (`PLACE`) and `RandolphGlacierInventory_Area` (`STATS`) together.
