# Copyright 2022 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#         https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Wrapper utilities for Data Commons API.

It uses the DataCommonsClient library module for DC APIs and adds support for
batched requests, retries and HTTP caching.
DC API requires an environment variable set for DC_API_KEY and DC_API_ROOT.
Please refer to https://docs.datacommons.org/api/python/v2 for more details.
"""

from concurrent import futures
import contextlib
import os
import sys
from typing import Union
import urllib

from absl import logging
from datacommons_client.client import DataCommonsClient
from datacommons_client.utils.error_handling import APIError
from datacommons_client.utils.error_handling import DCConnectionError
from datacommons_client.utils.error_handling import DCStatusError
import requests
import requests_cache
from tenacity import RetryCallState
from tenacity import Retrying
from tenacity import retry_if_exception
from tenacity import stop_after_attempt
from tenacity import wait_fixed

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)

from download_util import request_url

# Resolve latlng coordinate
# https://api.datacommons.org/v2/resolve
_DC_API_PATH_RESOLVE_COORD = '/v2/resolve'
# Default API key for limited tests
_DEFAULT_DC_API_KEY = 'AIzaSyCTI4Xz-UW_G2Q2RfknhcfdAnTHq5X5XuI'

_DEFAULT_API_ROOT = 'https://api.datacommons.org'
_DEFAULT_BATCH_SIZE = 100
_DEFAULT_MAX_WORKERS = 4
_MAX_PAGES = 10000


def get_dc_api_max_workers(config: dict = None) -> int:
    """Returns the number of worker threads for batched DC API calls.

    Controlled by:
      1. config['dc_api_max_workers'] or config['max_workers'] if set.
      2. Environment variable DC_API_MAX_WORKERS if set.
      3. _DEFAULT_MAX_WORKERS (4).
    Falls back to 1 (single-threaded) when dc_api_use_cache is True.
    """
    if config is None:
        config = {}
    if config.get('dc_api_use_cache', False):
        return 1
    workers = config.get('dc_api_max_workers')
    if workers is None:
        workers = config.get('max_workers')
    if workers is None:
        env_workers = os.environ.get('DC_API_MAX_WORKERS', '').strip()
        if env_workers:
            try:
                workers = int(env_workers)
            except ValueError:
                logging.warning(f'Invalid DC_API_MAX_WORKERS="{env_workers}", '
                                f'using {_DEFAULT_MAX_WORKERS}.')
                workers = _DEFAULT_MAX_WORKERS
        else:
            workers = _DEFAULT_MAX_WORKERS
    try:
        return max(1, int(workers))
    except (TypeError, ValueError):
        return 1


def _validate_v2_config(config: dict = None) -> dict:
    """Returns config after validating only V2 API is requested."""
    if config is None:
        return {}
    dc_api_version = config.get('dc_api_version')
    if dc_api_version and dc_api_version != 'V2':
        raise ValueError(f'Unsupported dc_api_version "{dc_api_version}". '
                         'Only "V2" is supported.')
    return config


def _get_exception_status_code(exception):
    return getattr(exception, 'code', None) or getattr(exception, 'status_code',
                                                       None)


def _should_retry_exception(exception: Exception) -> bool:
    if isinstance(
            exception,
        (
            DCConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        ),
    ):
        return True
    if isinstance(exception, (urllib.error.HTTPError, DCStatusError, APIError)):
        status_code = _get_exception_status_code(exception)
        if status_code is None or status_code == 429 or status_code >= 500:
            return True
        # Retry only 429 and 5xx for HTTP status errors.
        logging.error(f'Got status: {status_code}, not retrying.')
    return False


def _log_retry_attempt(function, retry_state: RetryCallState) -> None:
    exception = retry_state.outcome.exception()
    if not exception:
        return
    wait_secs = retry_state.next_action.sleep if retry_state.next_action else 0
    logging.debug(
        f'Got exception {exception}, retrying API {function} after {wait_secs}...'
    )


def dc_api_wrapper(
    function,
    args: dict,
    retries: int = 3,
    retry_secs: int = 1,
    use_cache: bool = False,
):
    """Wrapper for a DC API call with retries and caching.

  Returns the result from the DC API call function. In case of errors, retries
  the function with a delay a fixed number of times.

  Args:
    function: The DataCommons API function.
    args: dictionary with any the keyword arguments for the DataCommons API
      function.
    retries: Maximum number of attempts (including the first attempt).
    retry_sec: Interval in seconds between retries for which caller is blocked.
    use_cache: If True, uses request cache for faster response.

  Returns:
    The response from the DataCommons API call.
  """
    max_attempts = retries
    if not max_attempts or max_attempts <= 0:
        max_attempts = 1
    # Setup scoped request cache (preferring DC_HTTP_CACHE_DIR if set).
    if use_cache:
        if requests_cache.is_installed():
            cache_context = contextlib.nullcontext()
        else:
            cache_dir = os.environ.get('DC_HTTP_CACHE_DIR', '')
            if cache_dir:
                os.makedirs(cache_dir, exist_ok=True)
                cache_name = os.path.join(cache_dir, 'http_cache')
            else:
                cache_name = 'http_cache'
            cache_context = requests_cache.enabled(cache_name=cache_name,
                                                   expire_after=3600)
        logging.debug(f'Using requests_cache for DC API {function}')
    else:
        if requests_cache.is_installed():
            cache_context = requests_cache.disabled()
        else:
            cache_context = contextlib.nullcontext()
        logging.debug(f'Disabling requests_cache for DC API {function}')
    retry_policy = Retrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_fixed(retry_secs),
        retry=retry_if_exception(_should_retry_exception),
        reraise=True,
        before_sleep=lambda retry_state: _log_retry_attempt(
            function, retry_state),
    )
    call_args = dict(args) if args else {}
    has_next_token = call_args.get('next_token')
    api_result = {}
    page_count = 0
    with cache_context:
        try:
            while page_count < _MAX_PAGES:
                for attempt in retry_policy:
                    with attempt:
                        attempt_number = attempt.retry_state.attempt_number
                        logging.debug(
                            f'Invoking DC API {function}, page:{page_count} '
                            f'attempt:{attempt_number}/{max_attempts} '
                            f'with {call_args}')

                        response = function(**call_args)
                        logging.debug(
                            f'Got API response {response} for {function}, {call_args}'
                        )
                        if has_next_token or response is None:
                            # Caller has set next token and expects to get one page,
                            # or the response was empty/None.
                            return response if page_count == 0 else api_result
                        next_token = get_next_token_from_response(response)
                        if not next_token:
                            if page_count == 0:
                                # Preserve original response object (e.g. NodeResponse)
                                # for single-page callers.
                                return response
                            dc_api_merge_results(api_result, response)
                            return api_result
                        dc_api_merge_results(api_result, response)
                        call_args['next_token'] = next_token
                        page_count += 1
                        logging.debug(
                            f'Fetching page {page_count} for {function}, {call_args}'
                        )
            logging.error(
                f'DC API pagination reached max pages limit ({_MAX_PAGES}) '
                f'for {function} with {call_args}; results may be truncated.')
            return api_result
        except KeyError as e:
            # Exception in case of missing dcid. Don't retry.
            logging.error(f'Got exception for api: {function}, {e}')
            return None
        except Exception as e:
            e.add_note(
                f'DC API call failed for {function} with max attempts {max_attempts}.'
            )
            raise


def dc_api_batched_wrapper(
    function,
    dcids: list,
    args: dict,
    dcid_arg_kw: str = 'dcids',
    headers: dict | None = None,
    config: dict = None,
    counters=None,
) -> dict:
    """A wrapper for DC API on dcids with batching support.

    Returns the dictionary result for the function call across all arguments.
  It batches the dcids to make multiple calls to the DC API and merges all
  results.

  Args:
    function: DC API to be invoked. It should have dcids as one of the arguments
      and should return a dictionary with dcid as the key.
    dcids: List of dcids to be invoked with the function. The namespace is
      stripped from the dcid before the call to the DC API.
    args: Additional arguments for the function call.
    config: dictionary of DC API configuration settings. The supported settings
      are:
        dc_api_batch_size: Number of dcids to invoke per API call.
        dc_api_retries: Number of times an API can be retried.
        dc_api_retry_sec: Interval in seconds between retries.
        dc_api_use_cache: Enable/disable request cache for the DC API call.
        dc_api_root: The server to use for the DC API calls.

  Returns:
    Merged function return values across all dcids.
  """
    if headers is None:
        headers = {}
    config = _validate_v2_config(config)
    api_result = {}
    num_dcids = len(dcids)
    if num_dcids == 0:
        return api_result

    api_batch_size = max(
        1, int(config.get('dc_api_batch_size', _DEFAULT_BATCH_SIZE)))
    max_workers = get_dc_api_max_workers(config)
    retries = config.get('dc_api_retries', config.get('dc_api_max_retries', 3))
    retry_secs = config.get('dc_api_retry_secs',
                            config.get('dc_api_retry_sec', 5))
    use_cache = config.get('dc_api_use_cache', False)

    batches = []
    for batch_idx, index in enumerate(range(0, num_dcids, api_batch_size)):
        dcids_batch = [
            _strip_namespace(x) for x in dcids[index:index + api_batch_size]
        ]
        batches.append((batch_idx, dcids_batch))

    logging.debug(
        f'Calling DC API {function} on {len(dcids)} dcids in {len(batches)}'
        f' batches of {api_batch_size} (max_workers={max_workers})'
        f' with args: {args}...')

    def _run_batch(batch_idx: int, dcids_batch: list):
        batch_args = dict(args) if args else {}
        batch_args[dcid_arg_kw] = dcids_batch
        batch_result = dc_api_wrapper(
            function,
            batch_args,
            retries,
            retry_secs,
            use_cache,
        )
        return batch_idx, len(dcids_batch), batch_result

    if max_workers <= 1 or len(batches) <= 1:
        for batch_idx, dcids_batch in batches:
            _, batch_len, batch_result = _run_batch(batch_idx, dcids_batch)
            if counters is not None:
                counters.add_counter('processed', batch_len)
            if batch_result:
                dc_api_merge_results(api_result, batch_result)
                logging.debug(
                    f'Got DC API result for {function}: {batch_result}')
    else:
        batch_results = {}
        with futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_list = [
                executor.submit(_run_batch, batch_idx, dcids_batch)
                for batch_idx, dcids_batch in batches
            ]
            for future in futures.as_completed(future_list):
                batch_idx, batch_len, batch_result = future.result()
                batch_results[batch_idx] = batch_result
                if counters is not None:
                    counters.add_counter('processed', batch_len)
        for batch_idx in sorted(batch_results.keys()):
            batch_result = batch_results[batch_idx]
            if batch_result:
                dc_api_merge_results(api_result, batch_result)
                logging.debug(
                    f'Got DC API result for {function}: {batch_result}')

    logging.debug(
        f'Returning response {api_result} for {function}, {dcids}, {args}')
    return api_result


def get_next_token_from_response(response: dict) -> str:
    """Returns the nextToken from the /v2 API response."""
    if response is None:
        return None
    if hasattr(response, 'to_dict'):
        # This is a V2 response. Extract the dict.
        response = response.to_dict()
    if isinstance(response, dict):
        return response.get('nextToken', response.get('next_token'))
    return None


def dc_api_merge_results(results: dict, new_result: dict) -> dict:
    """Returns the merged dictionary with new_result added into results."""
    if results is None:
        results = {}
    if not new_result:
        return results
    if hasattr(new_result, 'to_dict'):
        # This is a V2 response. Extract the dict.
        new_result = new_result.to_dict()
        if 'data' in new_result:
            new_result = new_result['data']
    # Update new_result into results if keys are different.
    for key, value in new_result.items():
        old_value = results.get(key)
        if not old_value:
            # New key, add it.
            results[key] = value
        else:
            if isinstance(old_value, dict) and isinstance(value, dict):
                # Merge the nested dicts.
                dc_api_merge_results(old_value, value)
            elif isinstance(old_value, list) and isinstance(value, list):
                # Append new list
                old_value.extend(value)
            else:
                # Replace with new value
                old_value = value
            results[key] = old_value

    return results


def get_dc_api_key(config: dict = None) -> str:
    """Returns the API key for DC API calls."""
    if config is None:
        config = {}
    api_key = config.get('dc_api_key', os.environ.get('DC_API_KEY'))
    if not api_key:
        logging.log_first_n(
            logging.WARNING,
            'Using default DC API key with limited quota. '
            'Please set an API key in the environment variable: DC_API_KEY.'
            'Refer https://docs.datacommons.org/api/python/v2/#authentication '
            'for more details.',
            n=1,
        )
        api_key = _DEFAULT_DC_API_KEY
    return api_key


def get_datacommons_client(config: dict = None) -> DataCommonsClient:
    """Returns a DataCommonsClient object initialized using config."""
    config = _validate_v2_config(config)
    api_key = get_dc_api_key(config)
    dc_instance = config.get('dc_api_root', os.environ.get('DC_API_ROOT'))
    url = None
    # Check if API root is a host or url endpoint.
    if dc_instance:
        if dc_instance.startswith('http'):
            parsed_url = urllib.parse.urlparse(dc_instance)
            if parsed_url and parsed_url.path and parsed_url.path != '/':
                # API endpoint is a URL.
                url = dc_instance
                dc_instance = None
            else:
                # DataCommonsClient uses custom DC path /core/api/v2
                # with dc_instance.
                # Set the URL to v2 prod endpoint.
                url = urllib.parse.urljoin(dc_instance, 'v2')
                dc_instance = None
    return DataCommonsClient(api_key=api_key, dc_instance=dc_instance, url=url)


def dc_api_is_defined_dcid(dcids: list, config: dict | None = None) -> dict:
    """Returns a dictionary with dcids mapped to True/False based on whether

  the dcid is defined in the API and has a 'typeOf' property.
     Uses the property_value() DC API to lookup 'typeOf' for each dcid.
     dcids not defined in KG get a value of False.
  Args:
    dcids: List of dcids. The namespace is stripped from the dcid.
    config: dictionary of configurationparameters for the wrapper. See
      dc_api_batched_wrapper and dc_api_wrapper for details.

  Returns:
    dictionary with each input dcid mapped to a True/False value.
  """
    if config is None:
        config = {}
    config = _validate_v2_config(config)
    # Set parameters for node API.
    client = get_datacommons_client(config)
    api_function = client.node.fetch_property_values
    api_result = dc_api_batched_wrapper(
        function=api_function,
        dcids=dcids,
        args={'properties': 'typeOf'},
        dcid_arg_kw='node_dcids',
        config=config,
    )
    response = {}
    for dcid in dcids:
        dcid_stripped = _strip_namespace(dcid)
        if dcid_stripped in api_result and api_result[dcid_stripped]:
            response[dcid] = True
        else:
            response[dcid] = False
    return response


def dc_api_get_node_property(dcids: list,
                             prop: Union[str, list],
                             config: dict | None = None) -> dict:
    """Returns a dictionary keyed by dcid with { prop:value } for each dcid.

     Uses the get_property_values() DC API to lookup the property for each dcid.

  Args:
    dcids: List of dcids. The namespace is stripped from the dcid.
    config: dictionary of configurationparameters for the wrapper. See
      dc_api_batched_wrapper and dc_api_wrapper for details.

  Returns:
    dictionary with each input dcid mapped to a property:value
  """
    if config is None:
        config = {}
    config = _validate_v2_config(config)
    if isinstance(prop, list):
        if not prop:
            raise ValueError('prop list is empty.')
        if len(prop) == 1:
            prop = prop[0]
    return _dc_api_get_node_property_v2(dcids=dcids, prop=prop, config=config)


def _dc_api_get_node_property_v2(dcids: list,
                                 prop: Union[str, list],
                                 config: dict | None = None) -> dict:
    # Set parameters for V2 node API.
    if config is None:
        config = {}
    client = get_datacommons_client(config)
    api_function = client.node.fetch_property_values
    args = {'properties': prop}
    dcid_arg_kw = 'node_dcids'
    api_result = dc_api_batched_wrapper(
        function=api_function,
        dcids=dcids,
        args=args,
        dcid_arg_kw=dcid_arg_kw,
        config=config,
    )
    response = {}
    for dcid in dcids:
        dcid_stripped = _strip_namespace(dcid)
        node_data = api_result.get(dcid_stripped)
        if not node_data:
            continue

        arcs = node_data.get('arcs', {})
        prop_list = prop if isinstance(prop, list) else [prop]
        for prop_name in prop_list:
            values = []
            prop_nodes = arcs.get(prop_name, {}).get('nodes', [])
            for node in prop_nodes:
                val_dcid = node.get('dcid')
                if val_dcid:
                    values.append(val_dcid)
                value = node.get('value')
                if value:
                    value = '"' + value + '"'
                    values.append(value)
            if values:
                if dcid not in response:
                    response[dcid] = {}
                response[dcid][prop_name] = ','.join(values)
    return response


def dc_api_get_node_property_values(dcids: list,
                                    config: dict | None = None) -> dict:
    """Returns all the property values for a set of dcids from the DC API.

  Args:
    dcids: list of dcids to lookup
    config: configuration parameters for the wrapper. See
      dc_api_batched_wrapper() and dc_api_wrapper() for details.

  Returns:
    dictionary with each dcid with the namspace 'dcid:' as the key
    mapped to a dictionary of property:value.
  """
    if config is None:
        config = {}
    config = _validate_v2_config(config)
    # Lookup node properties using V2 node API
    client = get_datacommons_client(config)
    api_function = client.node.fetch
    args = {'expression': '->*'}
    dcid_arg_kw = 'node_dcids'
    api_result = dc_api_batched_wrapper(
        function=api_function,
        dcids=dcids,
        args=args,
        dcid_arg_kw=dcid_arg_kw,
        config=config,
    )
    response = {}
    for dcid, arcs in api_result.items():
        pvs = {}
        for prop, node_values in arcs.get('arcs', {}).items():
            for node in node_values.get('nodes', []):
                # Get property value as reference to another node
                value = node.get('dcid')
                if not value:
                    # Property value is a string.
                    value = node.get('value')
                    if value:
                        value = '"' + value + '"'
                if value:
                    if prop in pvs:
                        value = pvs[prop] + ',' + value
                    pvs[prop] = value
            if len(pvs) > 0:
                if 'Node' not in pvs:
                    pvs['Node'] = _add_namespace(dcid)
                response[_add_namespace(dcid)] = pvs
    return response


def dc_api_resolve_placeid(dcids: list,
                           in_prop: str = 'placeId',
                           *,
                           config: dict | None = None) -> dict:
    """Returns the resolved dcid for each of the placeid.

  Args:
    dcids: list of placeids to be resolved.
    in_prop: The property of the input IDs.
    config: optional dictionary with DC API settings (uses 'dc_api_root' when
      provided).

  Returns:
    dictionary keyed by input placeid with reoslved dcid as value.
  """
    if config is None:
        config = {}
    config = _validate_v2_config(config)
    client = get_datacommons_client(config)
    api_function = client.resolve.fetch
    args = {'expression': f'<-{in_prop}->dcid'}
    dcid_arg_kw = 'node_ids'
    api_result = dc_api_batched_wrapper(
        function=api_function,
        dcids=dcids,
        args=args,
        dcid_arg_kw=dcid_arg_kw,
        config=config,
    )
    results = {}
    if api_result:
        for node in api_result.get('entities', []):
            place_id = node.get('node')
            if place_id:
                candidates = node.get('candidates', [])
                if candidates:
                    dcid = candidates[0].get('dcid')
                    if dcid:
                        results[place_id] = dcid
    return results


def dc_api_resolve_latlng(lat_lngs: list,
                          *,
                          return_v1_response: bool = False,
                          config: dict = None) -> dict:
    """Resolves geographic coordinates to Data Commons places.

    Each object in the list is of the form:

    {
        'latitude': lat,
        'longitude': lng,
    }

    if return_v1_response is True, a v1 response of this form is returned:

    {
      "placeCoordinates": [
          {
              "latitude": 37.42,
              "longitude": -122.08,
              "placeDcids": [
                  "geoId/0649670"
              ],
              "places": [
                  {
                      "dcid": "geoId/0649670",
                      "dominantType": "City"
                  }
              ]
          }
      ]
    }

    Otherwise, it returns a response of this form:

    {
        "37.42-122.08": {
            "latitude": 37.42,
            "longitude": -122.08,
            "placeDcids": ["geoId/0649670"],
            "places": [{
                "dcid": "geoId/0649670",
                "dominantType": "City"
            }]
        }
    }

  Args:
    latlngs: list of latlngs to be resolved.
    config: optional dictionary with DC API settings (uses 'dc_api_root' when
      provided).

  Returns:
    dictionary containing the resolved place information.
  """
    config = _validate_v2_config(config)
    api_root = config.get('dc_api_root',
                          os.environ.get('DC_API_ROOT', _DEFAULT_API_ROOT))
    v1_data = {}
    v1_data['coordinates'] = lat_lngs
    num_ids = len(lat_lngs)
    api_url = api_root + _DC_API_PATH_RESOLVE_COORD
    logging.debug(
        f'Looking up {api_url} coordinates for {num_ids} placeids: {v1_data}')
    v2_data = _convert_v1_to_v2_coordinate_request(v1_data)
    v2_resp = request_url(url=api_url,
                          params=v2_data,
                          method='POST',
                          output='json')
    # Extract the dcids for each place from the response
    results = {}
    if v2_resp:
        v1_resp = _convert_v2_to_v1_coordinate_response(v2_resp)

        if return_v1_response:
            return v1_resp

        for entity in v1_resp.get('placeCoordinates', []):
            latlngs = entity.get('placeDcids', '')
            lat = entity.get('latitude', '')
            lng = entity.get('longitude', '')
            place_id = f'{lat}{lng}'
            if place_id and latlngs:
                results[place_id] = entity
    return results


def _convert_v2_to_v1_coordinate_response(v2_response: dict) -> dict:
    """Converts a v2 coordinate resolution response to a v1 response."""
    v1_response = {'placeCoordinates': []}
    for entity in v2_response.get('entities', []):
        node = entity.get('node', '')
        if '#' not in node:
            continue
        lat_str, lng_str = node.split('#')
        try:
            lat = float(lat_str)
            lng = float(lng_str)
        except ValueError:
            continue

        place_coordinate = {
            'latitude': lat,
            'longitude': lng,
            'placeDcids': [
                candidate.get('dcid')
                for candidate in entity.get('candidates', [])
            ],
            'places': entity.get('candidates', []),
        }
        v1_response['placeCoordinates'].append(place_coordinate)
    return v1_response


def _convert_v1_to_v2_coordinate_request(v1_request: dict) -> dict:
    """Converts a v1 coordinate resolution request to a v2 request."""
    v2_request = {'nodes': [], 'property': '<-geoCoordinate->dcid'}
    for coordinate in v1_request.get('coordinates', []):
        lat = coordinate.get('latitude')
        lng = coordinate.get('longitude')
        if lat is not None and lng is not None:
            v2_request['nodes'].append(f'{lat}#{lng}')
    return v2_request


def _add_namespace(value: str, namespace: str = 'dcid') -> str:
    """Returns the value with a namespace prefix for references.

  Args:
    value: string to which namespace is to be added.

  Returns:
    value with the namespace prefix if the value is not a quoted string
    and doesn't have a namespace already.
    O/w return the value as is.

  Any sequence of letters followed by a ':' is treated as a namespace.
  Quoted strings are assumed to start with '"' and won't get a namespace.
  """
    if value and isinstance(value, str):
        if value[0].isalpha() and value.find(':') < 0:
            return f'{namespace}:{value}'
    return value


def _strip_namespace(value: str) -> str:
    """Returns the value without the namespace prefix.

  Args:
    value: string from which the namespace prefix is to be removed.

  Returns:
    value without the namespace prefix if there was a namespace

  Any sequence of letters followed by a ':' is treated as a namespace.
  Quoted strings are assumed to start with '"' and won't be filtered.
  """
    if value and isinstance(value, str) and value[0].isalnum():
        return value[value.find(':') + 1:].strip()
    return value
