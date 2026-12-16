# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#          https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Downloads Taiwan GDP from DGBAS and writes a tidy CSV.

The Directorate-General of Budget, Accounting and Statistics (DGBAS,
行政院主計總處) publishes national accounts on data.gov.tw as XML files with
one <Obs> element per (Item, TIME_PERIOD, TYPE). This script:

1. Looks up the current XML download URL of each dataset through the
   data.gov.tw metadata API, falling back to a known URL.
2. Saves each XML file unchanged under --source_dir.
3. Keeps these GDP series and drops chained-volume (real) amounts, expenditure
   components, deflators, GNI and the other growth rates:
   - from the headline indicators (常用資料): GDP at current prices and GDP per
     capita, both in NT$ and US$, and the economic growth rate, annual from
     1951;
   - from the national accounts: GDP in NT$ at current prices, quarterly from
     1981 (not seasonally adjusted).
4. Writes one tidy CSV for the StatVar processor.

Every series maps to an existing Data Commons StatVar and unit. GNI is not
imported because Data Commons has no nominal or real GNI StatVar.

A change in the labels, units or periods of these series fails the run.

Usage:
  python3 download_gdp.py
  python3 download_gdp.py --use_existing_source  # Reprocess saved XML files.
"""

import csv
import dataclasses
import decimal
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

from absl import app
from absl import flags
from absl import logging
import requests

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(_SCRIPT_DIR, '../../../util'))

import download_util  # pylint: disable=wrong-import-position

_FLAGS = flags.FLAGS
flags.DEFINE_string('source_dir', os.path.join(_SCRIPT_DIR, 'source_files'),
                    'Folder for the downloaded XML files.')
flags.DEFINE_string(
    'input_csv', os.path.join(_SCRIPT_DIR, 'input_files',
                              'dgbas_gdp_input.csv'),
    'Output path of the tidy CSV for the StatVar processor.')
flags.DEFINE_bool(
    'use_existing_source', False,
    'Process XML files already in --source_dir instead of downloading.')

_DATASET_API = 'https://data.gov.tw/api/v2/rest/dataset/{nid}'
_DGBAS_UPLOAD_URL = 'https://ws.dgbas.gov.tw/001/Upload/461/relfile/11525/230514/'

_DOWNLOAD_ATTEMPTS = 3
_RETRY_SECS = 10

# TYPE of the observed values; other types are growth rates.
_RAW_VALUE_TYPE = '原始值'
# Placeholders the source uses for a missing value.
_MISSING_VALUES = frozenset(['', '-', '…', '...', 'NA', 'N/A'])
_NUMBER_RE = re.compile(r'^-?\d+(\.\d+)?$')
_ANNUAL_RE = re.compile(r'^(\d{4})$')
_QUARTER_RE = re.compile(r'^(\d{4})Q([1-4])$')

ANNUAL = 'annual'
QUARTERLY = 'quarterly'
_SOURCE_FREQ = {ANNUAL: 'Y', QUARTERLY: 'Q'}


@dataclasses.dataclass(frozen=True)
class Series:
    """A GDP series to import."""
    stat: str  # Key in dgbas_gdp_pvmap.csv.
    unit: str  # Existing Data Commons unit, or '' for none.
    multiplier: int = 1  # Factor from the source unit to unit.


@dataclasses.dataclass(frozen=True)
class Dataset:
    """A DGBAS national accounts dataset on data.gov.tw."""
    nid: int
    fallback_url: str
    frequency: str
    # Series to import by source item label, normalized by _normalize_label().
    # The dataset must contain all of them; its other items are ignored.
    items: dict[str, Series]

    @property
    def source_file_name(self) -> str:
        return f'dgbas_nid{self.nid}.xml'


@dataclasses.dataclass(frozen=True)
class Row:
    """One observation; the fields are the columns of the tidy input CSV."""
    stat: str
    frequency: str
    unit: str
    date: str
    observation_value: str


DATASETS = [
    # 國民所得統計-常用資料-年 (headline indicators, 1951 onward)
    Dataset(
        44218,
        _DGBAS_UPLOAD_URL + 'na8101a1a.xml',
        ANNUAL,
        {
            '國內生產毛額GDP(名目值，百萬元)': Series('amount', 'TWD', 1000000),
            '國內生產毛額GDP(名目值，百萬美元)': Series('amount', 'USDollar', 1000000),
            '平均每人GDP(名目值，元)': Series('per_capita', 'TWD'),
            '平均每人GDP(名目值，美元)': Series('per_capita', 'USDollar'),
            # Real GDP growth over the previous year, in percent. It has no
            # unit, like the World Bank growth rates in Data Commons.
            '經濟成長率(%)': Series('growth_rate', ''),
        }),
    # 國民所得統計-國內生產毛額及平減指數依支出分-季(1981以後), not seasonally
    # adjusted
    Dataset(6801, _DGBAS_UPLOAD_URL + 'na8102a6q.xml', QUARTERLY, {
        '當期價格(新臺幣百萬元)、8.GDP': Series('amount', 'TWD', 1000000),
    }),
]

_LABEL_NORMALIZATION = str.maketrans({',': '，', '（': '(', '）': ')', ' ': None})


def _normalize_label(label: str) -> str:
    """Returns an item label with consistent punctuation and no spaces."""
    return label.translate(_LABEL_NORMALIZATION)


def scale_value(value: str, multiplier: int) -> str:
    """Returns value x multiplier, computed exactly, as a plain number."""
    scaled = decimal.Decimal(value) * multiplier
    if scaled == scaled.to_integral_value():
        return format(scaled.to_integral_value(), 'f')
    return format(scaled.normalize(), 'f')


def format_period(period: str, frequency: str) -> str:
    """Returns the observation date for a source TIME_PERIOD.

    A year stays as YYYY. A quarter becomes the last month of the quarter,
    for example 2024Q2 -> 2024-06, following the StatVar processor convention.
    """
    if frequency == ANNUAL:
        match = _ANNUAL_RE.match(period)
        if match:
            return match.group(1)
    else:
        match = _QUARTER_RE.match(period)
        if match:
            return f'{match.group(1)}-{int(match.group(2)) * 3:02d}'
    raise ValueError(f'Unexpected {frequency} TIME_PERIOD: "{period}"')


def read_observations(xml_path: str) -> list[dict]:
    """Returns the <Obs> elements of a DGBAS XML file as dicts.

    Raises:
      ValueError: if the file isn't a DGBAS XML data set.
    """
    try:
        root = ET.parse(xml_path).getroot()
    except ET.ParseError as e:
        raise ValueError(f'{xml_path} is not valid XML: {e}') from e
    observations = [{
        child.tag: (child.text or '').strip() for child in obs
    } for obs in root.iter('Obs')]
    if root.tag != 'DataSet' or not observations:
        raise ValueError(f'{xml_path} has no <DataSet> with <Obs> elements')
    return observations


def parse_dataset(xml_path: str, dataset: Dataset) -> list[Row]:
    """Returns the rows of one dataset's XML file.

    Raises:
      ValueError: if the file is missing an expected series, has values that
        aren't numbers, or has periods or frequencies that don't match the
        dataset.
    """
    values = {}  # Source value by (series, date).
    for obs in read_observations(xml_path):
        item = obs.get('Item', '')
        series = dataset.items.get(_normalize_label(item))
        if series is None or obs.get('TYPE') != _RAW_VALUE_TYPE:
            continue
        freq = obs.get('FREQ')
        if freq != _SOURCE_FREQ[dataset.frequency]:
            raise ValueError(f'Unexpected FREQ "{freq}" for item "{item}" in '
                             f'{xml_path}')
        date = format_period(obs.get('TIME_PERIOD', ''), dataset.frequency)
        value = obs.get('Item_VALUE', '').replace(',', '')
        if value in _MISSING_VALUES:
            continue
        if not _NUMBER_RE.match(value):
            raise ValueError(f'Value "{value}" is not a number for item '
                             f'"{item}", period {date} in {xml_path}')
        if values.setdefault((series, date), value) != value:
            raise ValueError(f'Conflicting values for item "{item}", period '
                             f'{date} in {xml_path}')

    found = {series for series, _ in values}
    missing = [i for i, series in dataset.items.items() if series not in found]
    if missing:
        raise ValueError(f'{xml_path} (nid {dataset.nid}) has no values for '
                         f'{missing}; the source labels may have changed')
    logging.info(f'Kept {len(values)} values from {xml_path}')
    return [
        Row(stat=series.stat,
            frequency=dataset.frequency,
            unit=series.unit,
            date=date,
            observation_value=scale_value(value, series.multiplier))
        for (series, date), value in values.items()
    ]


def resolve_download_url(dataset: Dataset) -> str:
    """Returns the current XML download URL of a data.gov.tw dataset.

    Falls back to the dataset's known URL when the metadata API fails or lists
    no XML resource, since the download itself is checked afterwards.
    """
    api_url = _DATASET_API.format(nid=dataset.nid)
    try:
        metadata = download_util.request_url(api_url, output='json')
        for resource in metadata['result']['distribution']:
            url = resource.get('resourceDownloadUrl', '')
            if (resource.get('resourceFormat', '').upper() == 'XML' and
                    url.startswith('https://')):
                if url != dataset.fallback_url:
                    logging.warning(f'nid {dataset.nid}: download URL changed '
                                    f'from {dataset.fallback_url} to {url}')
                return url
        reason = 'no XML resource'
    except Exception as e:  # pylint: disable=broad-exception-caught
        reason = repr(e)
    logging.warning(f'No download URL from {api_url} ({reason}); using '
                    f'{dataset.fallback_url}')
    return dataset.fallback_url


def _download_file(url: str, path: str) -> None:
    """Downloads url to path.

    download_util retries connection errors and HTTP error statuses. This also
    retries the errors it lets through, such as read timeouts and interrupted
    responses.

    Raises:
      RuntimeError: if the download fails.
    """
    for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
        try:
            if download_util.download_file_from_url(url,
                                                    output_file=path,
                                                    timeout=120,
                                                    retries=_DOWNLOAD_ATTEMPTS,
                                                    retry_secs=_RETRY_SECS):
                return
            break  # download_util has already retried.
        except requests.exceptions.RequestException as e:
            logging.warning(
                f'Attempt {attempt} to download {url} failed: {e!r}')
            if attempt < _DOWNLOAD_ATTEMPTS:
                time.sleep(_RETRY_SECS)
    raise RuntimeError(f'Failed to download {url}')


def download_dataset(dataset: Dataset, source_dir: str) -> str:
    """Downloads a dataset's XML file into source_dir and returns its path.

    The file is written under a temporary name and renamed after it has been
    parsed, so a failed or unusable download never replaces a good file.
    """
    url = resolve_download_url(dataset)
    os.makedirs(source_dir, exist_ok=True)
    output_path = os.path.join(source_dir, dataset.source_file_name)
    tmp_path = output_path + '.tmp'
    try:
        _download_file(url, tmp_path)
        parse_dataset(tmp_path, dataset)  # Raises if the file is unusable.
        os.replace(tmp_path, output_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    return output_path


def write_input_csv(rows: list[Row], path: str) -> None:
    """Writes the tidy input CSV for the StatVar processor."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(field.name for field in dataclasses.fields(Row))
        writer.writerows(dataclasses.astuple(row) for row in rows)
    logging.info(f'Wrote {len(rows)} rows to {path}')


def process(source_dir: str, input_csv: str, download: bool) -> None:
    """Downloads (optionally) and converts all datasets."""
    rows = []
    for dataset in DATASETS:
        if download:
            xml_path = download_dataset(dataset, source_dir)
        else:
            xml_path = os.path.join(source_dir, dataset.source_file_name)
            if not os.path.exists(xml_path):
                raise FileNotFoundError(
                    f'{xml_path} not found; run without --use_existing_source')
        rows.extend(parse_dataset(xml_path, dataset))
    write_input_csv(rows, input_csv)


def main(argv):
    if len(argv) > 1:
        raise app.UsageError(f'Unexpected arguments: {argv[1:]}')
    process(_FLAGS.source_dir,
            _FLAGS.input_csv,
            download=not _FLAGS.use_existing_source)


if __name__ == '__main__':
    app.run(main)
