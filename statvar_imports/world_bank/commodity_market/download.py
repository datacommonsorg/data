import os
import re

from absl import logging
import pandas as pd
import requests
from retry import retry

WB_LANDING_URL = "https://www.worldbank.org/en/research/commodity-markets"
_MONTHLY_URL_PATTERN = re.compile(
    r'https://thedocs\.worldbank\.org/[^\s"\'<>]*CMO-Historical-Data-Monthly\.xlsx',
    re.IGNORECASE,
)
_ANNUAL_URL_PATTERN = re.compile(
    r'https://thedocs\.worldbank\.org/[^\s"\'<>]*CMO-Historical-Data-Annual\.xlsx',
    re.IGNORECASE,
)
_DOC_YEAR_PATTERN = re.compile(r'-\d*(\d{4})/related/', re.IGNORECASE)


def _select_latest_url(matches: list[str]) -> str:
    """Returns the URL with the newest embedded vintage year, preserving order."""
    unique = list(dict.fromkeys(matches))

    def _sort_key(url: str) -> int:
        year_match = _DOC_YEAR_PATTERN.search(url)
        return int(year_match.group(1)) if year_match else 0

    return max(unique, key=_sort_key)


@retry(tries=3, delay=2, backoff=2, exceptions=(requests.RequestException,))
def get_latest_cmo_urls(
    landing_url: str = WB_LANDING_URL,) -> tuple[str, str]:
    """Scrapes the latest Monthly and Annual CMO Excel URLs from World Bank."""
    logging.info(f"Fetching latest CMO Excel URLs from {landing_url}...")
    response = requests.get(landing_url, timeout=30)
    response.raise_for_status()

    monthly_matches = _MONTHLY_URL_PATTERN.findall(response.text)
    annual_matches = _ANNUAL_URL_PATTERN.findall(response.text)

    if not monthly_matches or not annual_matches:
        raise RuntimeError(
            f"Could not find CMO Historical Data Excel URLs on {landing_url} "
            f"(monthly={len(monthly_matches)}, annual={len(annual_matches)}).")

    monthly_url = _select_latest_url(monthly_matches)
    annual_url = _select_latest_url(annual_matches)
    logging.info(f"Resolved Monthly URL: {monthly_url}")
    logging.info(f"Resolved Annual URL: {annual_url}")
    return monthly_url, annual_url


# Retry decorator for downloads
@retry(tries=3, delay=2, backoff=2, exceptions=(requests.RequestException,))
def download_file(url, filename):
    try:
        os.makedirs(os.path.dirname(filename),
                    exist_ok=True)  # Ensure directory exists
        response = requests.get(url, timeout=30)
        response.raise_for_status()

        with open(filename, 'wb') as file:
            file.write(response.content)

        logging.info(f"Download successful: {filename}")
    except requests.RequestException as e:
        logging.error(f"Error downloading {filename} from {url}: {e}")
        raise


def clean_values(df):
    return df.map(lambda x: pd.NA if isinstance(x, str) and (
        "..." in x or "…" in x or x.strip() in ["...", "..", "…"]) else x)


def process_xlsx(file_path):
    try:
        logging.info(f"Reading file: {file_path}")
        df_dict = pd.read_excel(file_path,
                                sheet_name=None,
                                header=None,
                                engine="openpyxl")

        for sheet_name in df_dict:
            logging.info(f"Found sheet: {sheet_name}")

            base_name = sheet_name.replace("(", "_").replace(")", "").replace(
                " ", "_").replace("__", "_").lower()
            output_csv_name = f"{base_name}_data.csv"
            output_csv_path = os.path.join("input", output_csv_name)

            df_dict[sheet_name] = clean_values(df_dict[sheet_name])

            if sheet_name == "Monthly Prices":
                logging.info("Processing Monthly Prices sheet...")

                df = df_dict[sheet_name].copy()
                header_row1 = df.iloc[4, 1:].astype(str).tolist()
                header_row2 = df.iloc[5, 1:].astype(str).tolist()
                df = df.iloc[6:].copy()
                df = df.reset_index(drop=True)

                first_col = df.iloc[:, 0].astype(str)
                year_col = first_col.str.extract(r'(\d{4})')[0]
                month_col = first_col.str.extract(r'(M\d{2})')[0]
                df.insert(0, 'Year', year_col)
                df.insert(1, 'Month', month_col)
                df = df.drop(columns=[df.columns[2]])

                new_columns = ['Year', 'Month'] + header_row1
                df.columns = new_columns
                header_df = pd.DataFrame([['', ''] + header_row2],
                                         columns=new_columns)
                df = pd.concat([header_df, df], ignore_index=True)

                df.to_csv(output_csv_path, index=False)
                logging.info(f"Saved processed sheet to {output_csv_path}")

            elif sheet_name == "Monthly Indices":
                logging.info("Processing Monthly Indices sheet...")

                raw_df = df_dict[sheet_name].copy()
                header_rows = raw_df.iloc[5:9].copy()
                data_df = raw_df.iloc[9:].copy()

                header_rows = header_rows.ffill(
                    axis=0).astype(object).fillna('').astype(str)
                header_rows = header_rows.map(lambda x: ' '.join(x.split()))
                combined_header = header_rows.apply(
                    lambda x: ' '.join(dict.fromkeys(x)).strip(), axis=0)
                combined_header = combined_header.str.replace(' +',
                                                              ' ',
                                                              regex=True)
                data_df.columns = combined_header.tolist()

                first_col = data_df.iloc[:, 0].astype(str)
                data_df.insert(0, 'Year', first_col.str.extract(r'(\d{4})')[0])
                data_df.insert(1, 'Month',
                               first_col.str.extract(r'(M\d{2})')[0])
                data_df = data_df.drop(columns=[data_df.columns[2]])

                data_df.to_csv(output_csv_path, index=False)
                logging.info(f"Saved processed sheet to {output_csv_path}")

            elif sheet_name in [
                    "Annual Indices (Nominal)", "Annual Indices (Real)"
            ]:
                logging.info(f"Processing {sheet_name} sheet...")

                raw_df = df_dict[sheet_name].copy()
                header_rows = raw_df.iloc[5:9].copy()
                data_df = raw_df.iloc[9:].copy()

                header_rows = header_rows.ffill(
                    axis=0).astype(object).fillna('').astype(str)
                header_rows = header_rows.map(lambda x: ' '.join(x.split()))
                combined_header = header_rows.apply(
                    lambda x: ' '.join(dict.fromkeys(x)).strip(), axis=0)
                combined_header = combined_header.str.replace(' +',
                                                              ' ',
                                                              regex=True)
                cols = combined_header.tolist()
                cols[0] = 'Year'
                data_df.columns = cols

                data_df.to_csv(output_csv_path, index=False)
                logging.info(f"Saved processed sheet to {output_csv_path}")

            elif sheet_name in [
                    "Annual Prices (Nominal)", "Annual Prices (Real)"
            ]:
                logging.info(f"Processing {sheet_name} sheet...")
                df = df_dict[sheet_name].copy()
                df = clean_values(df)
                df = df.astype(object)
                df.iloc[6,
                        0] = "Year"  # Set column A of 7th row as header "Year"
                df.to_csv(output_csv_path, index=False, header=False)
                logging.info(f"Saved processed sheet to {output_csv_path}")

            else:
                logging.info(f"Skipping unrecognized sheet: {sheet_name}")

    except Exception:
        logging.exception(f"Failed to process {file_path}")
        raise


def main():
    logging.set_verbosity(logging.DEBUG)

    input_dir = "input"
    output_dir = "output"

    download_dir = os.path.join(input_dir, "downloaded_files")
    monthly_file = os.path.join(download_dir, "monthly_worldbank.xlsx")
    annual_file = os.path.join(download_dir, "annual_worldbank.xlsx")

    os.makedirs(output_dir, exist_ok=True)

    monthly_url, annual_url = get_latest_cmo_urls()

    logging.info("Starting file downloads...")
    download_file(monthly_url, monthly_file)
    download_file(annual_url, annual_file)
    logging.info("All downloads completed.")

    process_xlsx(monthly_file)
    process_xlsx(annual_file)


if __name__ == "__main__":
    main()
