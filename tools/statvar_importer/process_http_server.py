# Copyright 2023 Google LLC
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
"""Class to create a web interface for a python script with commandline flags.

Creates a web form that accepts POST requests and launches
the python script on command line as a sub-process and
streams back the output on STDOUT and STDERR.

To create a web form for any script with commandline args, use it as follows:
  import process_http_server

  from absl import app
  from absl import flags

  _FLAGS = flags.FLAGS

  # FLAGs converted to HTML form inputs and passed to script invoked.
  def _define_flags():
      flags.DEFINE_string('input_file', '', 'File to process')

  ...

  def main(_):
      # Create a web interface the script with a form for command line args
      # that don't begin with 'http':
      #   File to process: < input-text-box >
      #   <Submit>
      # On Submit, this script is invoked without the http_port arg
      # with other args set from the form.
      server_config = process_http_server.HttpServerConfig.from_flags(_FLAGS)
      form_fields = {
          f.name: f.help for f in _FLAGS.get_flags_for_module(__name__)
      }
      if process_http_server.run_http_server(
              server_config=server_config,
              script=__file__,
              form_fields=form_fields,
      ):
          return

      # Run the process with command line parameters.
      MyProcess()

  if __name__ == '__main__':
      _define_flags()
      process_http_server.define_http_server_flags()
      app.run(main)


  Run it with commandline flags:
    python my_process.py --my_flag1=123 --my_flag2=def --http_port=8100

  This will create a form on localhost:8100 with an input for input_sheet.

  On form submit, the following script will be run and
  its stdout/strerr is returned:
    python my_process.py --my_flag1=123 --my_flag2=def
    --input_file=<form-value>
"""

import cgi
import dataclasses
from http import server
import os
import socket
import subprocess
import sys
import threading
import time

from absl import app
from absl import flags
from absl import logging

_FLAGS = flags.FLAGS

_DEFAULT_HTTP_PORT = 0
_DEFAULT_HTTP_SERVER_THREADS = 10
_DEFAULT_HTTP_CONFIG = ''
_DEFAULT_HTTP_SERVER_TIMEOUT = 86400 * 365


def define_http_server_flags():
    """Defines command-line flags for the HTTP server."""
    flags.DEFINE_integer('http_port', _DEFAULT_HTTP_PORT,
                         'HTTP port to listen for URLs.')
    flags.DEFINE_integer(
        'http_server_threads',
        _DEFAULT_HTTP_SERVER_THREADS,
        'Number of http listener threads for simultaneous requests.',
    )
    flags.DEFINE_string('http_config', _DEFAULT_HTTP_CONFIG,
                        'File with configurations for the HTTP server.')
    flags.DEFINE_integer(
        'http_server_timeout',
        _DEFAULT_HTTP_SERVER_TIMEOUT,
        'Maximum duration in seconds to run the web server.',
    )


@dataclasses.dataclass
class HttpServerConfig:
    """Configuration for running the local HTTP server."""

    port: int = _DEFAULT_HTTP_PORT
    threads: int = _DEFAULT_HTTP_SERVER_THREADS
    config_file: str = _DEFAULT_HTTP_CONFIG
    timeout: int = _DEFAULT_HTTP_SERVER_TIMEOUT
    config: dict | None = None

    @classmethod
    def from_flags(cls, flag_values: flags.FlagValues) -> 'HttpServerConfig':
        """Builds an HttpServerConfig from parsed CLI flags."""
        return cls(
            port=flag_values.http_port,
            threads=flag_values.http_server_threads,
            config_file=flag_values.http_config,
            timeout=flag_values.http_server_timeout,
        )


_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(_SCRIPT_DIR)
sys.path.append(os.path.dirname(_SCRIPT_DIR))
sys.path.append(os.path.dirname(os.path.dirname(_SCRIPT_DIR)))
sys.path.append(
    os.path.join(os.path.dirname(os.path.dirname(_SCRIPT_DIR)), 'util'))

from config_map import ConfigMap
import log_util
import redaction

# Config for HTTP Web Server.
# Note: this is modified to the form required at run time.
# Only one call to run_http_server() is supported.
_HTTP_CONFIG = {
    # List of Forms
    'script':
        '',  # Python script to be invoked when form is submitted.
    'forms': [
        # Form settings for one form.
        {
            'form_title':
                'SampleForm',  # Title for the form
            'form_input': [
                # List of form inputs
                {
                    'description':
                        ('Sample text input'),  # Text before the input.
                    'name': 'input',  # Form input element id.
                    'type': 'text',  # Type of input.
                },
            ],
        },
    ],
}


# Class for a Web server wrapper for a python script.
class ProcessHandler(server.SimpleHTTPRequestHandler):

    def do_GET(self):
        """Returns a HTML form to the client."""
        # Send the HTML form
        logging.info(f'HTTP GET: Generating form for config:'
                     f' {redaction.redact_dict(_HTTP_CONFIG)}')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        form_config = _HTTP_CONFIG.get('forms', [{}])[0]
        self.wfile.write(bytes(self.get_html_form(form_config), 'utf-8'))

    def do_POST(self):
        """Returns a HTML page with output from the script invoked for the form parameters."""
        # Get the form inputs to be used as command line arguments.
        form_config = _HTTP_CONFIG.get('forms', [{}])[0]
        form_data = self.parse_form_data(form_config)
        # Create args for child process, copying over any scripts args.
        args = ['python']
        sys_args = sys.argv
        script = _HTTP_CONFIG.get('script', None)
        if script:
            args.append(script)
            sys_args = sys_args[1:]
        # Add args from this invocation that doesn't begin with 'http'
        # All commandline flags that begin with 'http' are for the server
        # Any other params are for the processing script to be invoked.
        for arg in sys_args:
            if arg and not arg.startswith('--http'):
                args.append(arg)
        # Add args from the form that can override this script's invoked args.
        for key, value in form_data.items():
            args.append(f'--{key}={value}')
        safe_cmd = ' '.join(redaction.redact_cli_args(args))

        # Fork a process to run the script with the args from the form
        logging.info(f'Launching process: "{safe_cmd}"')
        start_time = time.perf_counter()
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        # Stream the output back to the client
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain')
        self.end_headers()
        self.wfile.write(bytes(f'Running script: "{safe_cmd}"\n\n', 'utf-8'))
        if process.stdout:
            for line in process.stdout:
                decoded = (line.decode('utf-8', errors='replace') if isinstance(
                    line, bytes) else str(line))
                safe_line = redaction.redact_text(decoded)
                logging.info(f'Process stdout: {safe_line.rstrip()}')
                self.wfile.write(safe_line.encode('utf-8'))
        if process.stderr:
            for line in process.stderr:
                decoded = (line.decode('utf-8', errors='replace') if isinstance(
                    line, bytes) else str(line))
                safe_line = redaction.redact_text(decoded)
                logging.info(f'Process stderr: {safe_line.rstrip()}')
                self.wfile.write(safe_line.encode('utf-8'))

        end_time = time.perf_counter()
        return_code = process.returncode
        end_msg = (
            f'Completed script: "{safe_cmd}", Return code: {return_code}, time:'
            f' {end_time - start_time:.3f} secs.\n')
        self.wfile.write(bytes(end_msg, 'utf-8'))
        logging.info(end_msg)

    def get_html_form(self, form_config: dict | None = None) -> str:
        """Returns the HTML form for the config."""
        if form_config is None:
            form_config = {}
        form_title = form_config.get('form_title', '')
        if not form_title:
            script = _HTTP_CONFIG.get('script', sys.argv[0])
            if script:
                form_title = os.path.basename(script)
        form_action = form_config.get('action', '/')
        form_params_html = ''
        for param in form_config.get('form_input', []):
            # Add HTML input tag for the form parameter.
            description = param.get('description', '')
            name = param.get('name', 'input')
            param_type = param.get('type', 'text')
            form_input = f"""
   <tr>
      <td>{description}</td>
      <td><input type="{param_type}" name="{name}"></td>
    </tr>
"""
            form_params_html += form_input
        form_params_html += """   <tr>
      <td colspan="2" style="text-align:center; vertical-align:middle">
        <input type="submit" value="Submit">
      </td>
    </tr>"""

        form_html = f"""
<!DOCTYPE html>
<html>
<head>
  <title>{form_title}</title>
</head>
<body>
  <form action="{form_action}" method="POST">
    <table>
     {form_params_html}
    </table>
  </form>
</body>
</html>"""
        return form_html

    def parse_form_data(self, form_config: dict | None = None):
        """Returns a dictionary with form input name as key and value from POST data

    for all the form inputs in the form_config.
    """
        if form_config is None:
            form_config = {}
        form = cgi.FieldStorage(fp=self.rfile,
                                headers=self.headers,
                                environ={'REQUEST_METHOD': 'POST'})
        form_input = {}
        for param in form_config.get('form_input', {}):
            param_name = param.get('name', '')
            if param_name:
                value = form.getvalue(param_name)
                if value:
                    form_input[param_name] = value
        logging.info(
            f'Got HTTP POST input: {redaction.redact_dict(form_input)}')
        return form_input


# Class to launch a listener per thread.
# Handler has to support methods such as do_GET() or do_POST() to support
# requests.
class ThreadedHTTPListner(threading.Thread):

    def __init__(self, sock, thread_num, addr, handler):
        threading.Thread.__init__(self)
        self._sock = sock
        self._thread_num = thread_num
        self._addr = addr
        self._handler = handler
        self.daemon = True
        self._httpd = None
        self.start()

    def run(self):
        self._httpd = server.HTTPServer(self._addr, self._handler, False)
        # Prevent the HTTP server from re-binding every handler.
        # https://stackoverflow.com/questions/46210672/
        self._httpd.socket = self._sock
        self._httpd.server_bind = self.server_close = lambda self: None
        logging.info(
            f'Created http listener {self._thread_num} with {self._handler} on'
            f' address {self._addr}')
        self._httpd.serve_forever()

    def shutdown(self):
        if self._httpd is not None:
            logging.info(f'Shutting down listener {self._thread_num}')
            self._httpd.shutdown()
            logging.info(f'Listener {self._thread_num} terminated')
            self._httpd = None


# WebServer with multiple threads to handle requests in parallel.
class ThreadedHTTPServer:

    def __init__(self, http_port, handler, num_threads: int = 10):
        self._num_threads = num_threads
        self._handler = handler
        # Create a single socket for all threads.
        self._addr = ('', http_port)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(self._addr)
        self._sock.listen(5)

    def serve_forever(self, timeout: int = sys.maxsize):
        """Launch the server with listener threads and block."""
        threads = []
        for i in range(self._num_threads):
            logging.info(f'Launching thread: {i}')
            thread = ThreadedHTTPListner(self._sock, i, self._addr,
                                         self._handler)
            threads.append(thread)

        # Block forever.
        time.sleep(timeout)

        # Shutdown the server threads.
        for thread in threads:
            thread.shutdown()


def _get_form_config(config: dict = None) -> dict:
    """Returns the config for the form."""
    if not config:
        config = _HTTP_CONFIG
    if 'forms' not in config:
        config['forms'] = [{}]
    return config.get('forms', [{}])[0]


def run_http_server(
    server_config: HttpServerConfig,
    script: str = '',
    form_fields: dict[str, str | None] | None = None,
):
    """Runs a HTTP server that accepts a form for the given config.

  This is a blocking call that doesn't return to the caller.
  """
    if server_config.port <= 0:
        return False
    config = {} if server_config.config is None else server_config.config
    log_util.install_redacting_filter()
    global _HTTP_CONFIG
    if not config:
        config = ConfigMap(server_config.config_file).get_configs()
    if server_config.port:
        config['http_port'] = server_config.port
    if script:
        config['script'] = script

    # Add form inputs for fields passed by the caller.
    form_config = _get_form_config(config)
    form_inputs = form_config.get('form_input', [])
    for name, description in (form_fields or {}).items():
        if not name.startswith('http'):
            form_inputs.append({
                'name': name,
                'description': description,
                'type': 'text',
            })
    form_config['form_input'] = form_inputs

    logging.info(f'Starting HTTP server with config:'
                 f' {redaction.redact_dict(config)}')

    # TODO: find a way to pass config to handler.
    _HTTP_CONFIG = dict(config)
    httpd = ThreadedHTTPServer(
        http_port=config.get('http_port', server_config.port),
        handler=ProcessHandler,
        num_threads=config.get('http_threads', server_config.threads),
    )
    httpd.serve_forever(server_config.timeout)
    return True


def main(_):
    log_util.install_redacting_filter()
    server_config = HttpServerConfig.from_flags(_FLAGS)
    form_fields = {
        f.name: f.help for f in _FLAGS.get_flags_for_module('__main__')
    }
    run_http_server(
        server_config=server_config,
        form_fields=form_fields,
    )


if __name__ == '__main__':
    define_http_server_flags()
    app.run(main)
