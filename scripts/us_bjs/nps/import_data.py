import os
import posixpath
import re
import sys

from absl import app
from absl import flags
from absl import logging
import pandas as pd

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
if _MODULE_DIR not in sys.path:
    sys.path.append(_MODULE_DIR)
_UTIL_DIR = os.path.join(_MODULE_DIR, '../../../util/')
if _UTIL_DIR not in sys.path:
    sys.path.append(_UTIL_DIR)

import file_util
import nps_statvar_writer
import preprocess_data

input_files = os.path.join(_MODULE_DIR, 'input_files')

FLAGS = flags.FLAGS


def _define_flags() -> None:
    """Defines command-line flags for this script."""
    flags.DEFINE_string(
        'input_file',
        '',
        'Optional input TSV filename in gs_path. When empty, the latest TSV '
        'file in gs_path is selected automatically.',
        short_name='i')
    flags.DEFINE_string(
        'gs_path', 'gs://unresolved_mcf/us_bjs/nps/semiautomation_files/',
        'GCS or local directory containing the input TSV file(s).')


AGGREGATE_COLUMNS = [
    "dc/lnp5g90fwpct8", "dc/03l0q0wyqrk39", "dc/hxsdmw575en24",
    "dc/wp843855b1r4c", "dc/0tn58fc77r0z6", "dc/zdb0f7sj2419d",
    "dc/fs27m9j4vpvc7", "dc/yksgwhwsbtv9c", "dc/510pv6eq2vtw7",
    "dc/rmwl11tzy7vkh", "dc/67ttwfn9dswch", "dc/xewq6n5r3nzch",
    "dc/3s7lndm5j3wp4", "dc/tn5kxlgy0shl4", "dc/jte92xq8qsgtd",
    "dc/80wsxnfj3secc", "dc/nz8kmke5yqvn", "dc/jtf63bh66k41g",
    "dc/3kk4xws30zxlb", "dc/62pg70d2beyh9", "dc/ljrjkp31x9ny2",
    "dc/g68w8e5hk1w2b", "dc/y01295f7b38n1", "dc/e3jblh1b616b5",
    "dc/n92hgh8ned7k5", "dc/qgv9d3frn35qc", "dc/r5ebll5x2zxfg",
    "dc/0mz1rg7mm3y66", "dc/91vy0sf20wlg9", "dc/b3jgznxenlrm2",
    "dc/ryhy4qxqv6hg6", "dc/x0l8799rm6xg4", "dc/eergc1rzgq61b",
    "dc/z6w4rxbxb4eg8"
]
FILENAME = 'national_prison_stats'


def _join_path(base_path: str, filename: str) -> str:
    """Joins a GCS or local directory path with a filename."""
    if file_util.file_is_gcs(base_path):
        return f'{base_path.rstrip("/")}/{filename.lstrip("/")}'
    return os.path.join(base_path, filename)


def _basename(file_path: str) -> str:
    """Returns the filename component of a GCS or local path."""
    if file_util.file_is_gcs(file_path):
        return posixpath.basename(file_path)
    return os.path.basename(file_path)


def _is_direct_child(file_path: str, base_path: str) -> bool:
    """Returns True if file_path is directly under base_path (not nested)."""
    if file_util.file_is_gcs(base_path):
        return (posixpath.dirname(
            file_path.rstrip('/')) == base_path.rstrip('/'))
    return os.path.normpath(
        os.path.dirname(file_path)) == os.path.normpath(base_path)


def _file_exists(file_path: str) -> bool:
    """Returns True if file_path refers to an exact existing GCS or local file."""
    if file_util.file_is_gcs(file_path):
        path_without_scheme = file_path[len('gs://'):]
        if '/' not in path_without_scheme or file_path.endswith('/'):
            return False
        bucket_name, object_path = path_without_scheme.split('/', 1)
        if not bucket_name or not object_path:
            return False
        return file_util.file_get_gcs_blob(file_path, exists=True) is not None
    return os.path.isfile(file_path)


def _input_file_sort_key(file_path: str):
    """Returns a sort key that orders newer ICPSR/NPS TSV files higher.

    ICPSR releases use monotonically increasing numeric study IDs
    (e.g., 38871-0001-Data.tsv -> 39657-0001-Data.tsv). Prioritize filenames
    starting with a numeric study ID and compare numeric tokens as integers
    (natural sort) on the stem (without extension) so newer releases and
    suffixed revisions (e.g., -v2, 2, (1)) win even if an older file is
    re-uploaded with a newer GCS timestamp.
    """
    basename = _basename(file_path)
    stem, _ = posixpath.splitext(basename)
    has_numeric_prefix = bool(re.match(r'^\d+', stem))
    tokens = [(0, int(part)) if part.isdigit() else (1, part.lower())
              for part in re.split(r'(\d+)', stem)
              if part]
    return (has_numeric_prefix, tokens, basename)


def resolve_input_file(gs_path: str, input_file: str = '') -> str:
    """Resolves the source TSV path from an explicit filename or latest match.

    Args:
      gs_path: GCS or local directory containing the input TSV file(s).
      input_file: Optional filename (or full GCS/absolute path). When empty,
        automatically selects the latest direct `.tsv` child under gs_path.

    Returns:
      The resolved source file path or GCS URI.

    Raises:
      FileNotFoundError: If the requested file or any `.tsv` file cannot be
        found under gs_path.
    """
    explicit_file = (input_file or '').strip()
    if explicit_file:
        if file_util.file_is_gcs(explicit_file) or os.path.isabs(explicit_file):
            source_path = explicit_file
        else:
            source_path = _join_path(gs_path, explicit_file)
        if not _file_exists(source_path):
            raise FileNotFoundError(f'Input file not found at {source_path}')
        logging.info('Using explicit input file: %s', source_path)
        return source_path

    pattern = _join_path(gs_path, '*')
    candidates = [
        path for path in file_util.file_get_matching(pattern)
        if _is_direct_child(path, gs_path) and path.lower().endswith('.tsv') and
        (file_util.file_is_gcs(path) or os.path.isfile(path))
    ]
    if not candidates:
        raise FileNotFoundError(
            f'No .tsv input files found under {gs_path} (pattern: {pattern})')
    selected = max(candidates, key=_input_file_sort_key)
    logging.info('Found %d .tsv candidate(s) under %s; selected latest: %s',
                 len(candidates), gs_path, selected)
    return selected


def generate_tmcf(df, output_dir: str = _MODULE_DIR):
    template = """
Node: E:{filename}->E{i}
typeOf: dcs:StatVarObservation
variableMeasured: dcs:{stat_var}
measurementMethod: dcs:{mmethod}
observationAbout: C:{filename}->GeoId
observationDate: C:{filename}->YEAR
value: C:{filename}->{stat_var}
"""

    tmcf_path = os.path.join(output_dir, f'{FILENAME}.tmcf')
    with open(tmcf_path, 'w') as tmcf_f:
        col_num = 0
        for col in list(df.columns):
            if not col == "GeoId" and not col == "YEAR":
                if col in AGGREGATE_COLUMNS:
                    tmcf_f.write(
                        template.format_map({
                            'i': col_num,
                            'stat_var': col,
                            'filename': FILENAME,
                            'mmethod': 'dcAggregate/NationalPrisonerStatistics'
                        }))
                else:
                    tmcf_f.write(
                        template.format_map({
                            'i': col_num,
                            'stat_var': col,
                            'filename': FILENAME,
                            'mmethod': 'NationalPrisonerStatistics'
                        }))
            col_num += 1


def save_csv(df, filename):
    df.to_csv(filename + '.csv', index=False)


def get_input_file(gs_path: str,
                   input_file: str = '',
                   output_dir: str = input_files) -> str:
    """Resolves and copies the input TSV into output_dir and returns its path."""
    source_path = resolve_input_file(gs_path, input_file)
    os.makedirs(output_dir, exist_ok=True)
    local_path = os.path.join(output_dir, _basename(source_path))
    real_local_path = os.path.realpath(local_path)
    real_output_dir = os.path.realpath(output_dir)
    same_dir = (file_util.file_is_local(gs_path) and
                os.path.realpath(gs_path) == real_output_dir)
    source_in_output_dir = (file_util.file_is_local(source_path) and
                            os.path.dirname(os.path.realpath(source_path))
                            == real_output_dir)
    if not (file_util.file_is_local(source_path) and
            os.path.realpath(source_path) == real_local_path):
        logging.info('Copying input file %s to %s', source_path, local_path)
        file_util.file_copy(source_path, local_path)
    if not same_dir and not source_in_output_dir:
        for entry in os.listdir(output_dir):
            entry_path = os.path.join(output_dir, entry)
            if (entry.lower().endswith('.tsv') and
                    os.path.isfile(entry_path) and
                    os.path.realpath(entry_path) != real_local_path):
                os.remove(entry_path)
    return local_path


def run(input_file: str, gs_path: str, output_dir: str = _MODULE_DIR) -> None:
    """Copies input_file from gs_path, processes it, and writes the outputs."""
    input_files_dir = os.path.join(output_dir, 'input_files')
    input_file_path = get_input_file(gs_path,
                                     input_file,
                                     output_dir=input_files_dir)
    try:
        df = pd.read_csv(input_file_path, delimiter='\t')
    except pd.errors.EmptyDataError as e:
        raise ValueError(
            f"Input file '{input_file_path}' is empty. No data to process."
        ) from e
    if df.empty:
        raise ValueError(
            f"Input file '{input_file_path}' contains no rows to process.")
    logging.info('Input file read successfully from %s (%d rows).',
                 input_file_path, len(df))

    processed_df = preprocess_data.preprocess_df(df)
    os.makedirs(output_dir, exist_ok=True)
    save_csv(processed_df, os.path.join(output_dir, FILENAME))
    generate_tmcf(processed_df, output_dir=output_dir)

    statvar_mcf_path = os.path.join(output_dir, 'nps_statvars.mcf')
    with open(statvar_mcf_path, 'w') as f:
        nps_statvar_writer.write_sv(f)


def main(args):
    del args  # Unused.
    run(FLAGS.input_file, FLAGS.gs_path)


if __name__ == '__main__':
    _define_flags()
    app.run(main)
