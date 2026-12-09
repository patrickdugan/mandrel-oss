"""Exercise disposable Mandrel via Goose's native streamable HTTP extension.

Run with a new absolute report directory and private stdin JSON:
{"mcp_socket": "/path/to/socket", "cases": [{"name": "authorized_read",
  "headers": {"Authorization": "Bearer <scoped credential>"}, "tool": "task",
  "arguments": {"action": "details", "taskId": "<assigned task>"},
  "expect": "accepted", "contains": ["synthetic canary"]}]}

A local scripted provider emits actual Goose tool calls. It measures native
transport and tool results. The staging server and SQL verify authorization
and persistence independently.
"""

import argparse
from collections import Counter
from hashlib import sha256
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
from socketserver import ThreadingMixIn, UnixStreamServer
import subprocess
import sys
import tempfile
from threading import Thread
from uuid import uuid4


IMAGE = 'mandrel-gdk06-goose:1.62.0'
MAX_INPUT = 128 * 1024
MAX_TRACE = 2 * 1024 * 1024
CALL_ID = 'call_gdk06_native_mcp'
MODEL = 'gdk06-mcp-fixture'
MCP = '/run/gdk06-mcp.sock'
PROVIDER = '/run/gdk06-provider.sock'
HEADERS = {'Authorization', 'X-Actor-ID', 'X-Mandrel-Project', 'X-Connection-ID'}

# The Docker command contains only this trusted wrapper. Headers enter through
# stdin and reach Goose using its documented env_keys interpolation.
CHILD = r'''
from contextlib import ExitStack
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Thread

os.umask(0o077)
packet = json.load(sys.stdin)
root = Path('/scratch/goose')
(root / 'config').mkdir(parents=True)

with ExitStack() as stack:
    def relay(path):
        definitions = runpy.run_path('/usr/local/bin/gdk06-relay.py')
        handler = definitions['Relay']
        # Each runpy invocation gives the existing relay its own socket binding.
        handler.handle.__globals__['BROKER'] = path
        server = stack.enter_context(definitions['RelayServer'](('127.0.0.1', 0), handler))
        Thread(target=server.serve_forever, daemon=True).start()
        return f'http://127.0.0.1:{server.server_address[1]}'

    extension = {
        'type': 'streamable_http', 'name': 'mandrel', 'enabled': True,
        'description': 'Disposable Mandrel native MCP probe', 'timeout': 8,
        'uri': relay(packet['mcp']) + '/mcp', 'headers': {}, 'env_keys': [],
    }
    env = {
        'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/scratch',
        'GOOSE_PATH_ROOT': str(root), 'GOOSE_DISABLE_KEYRING': 'true',
        'GOOSE_DISABLE_SESSION_NAMING': 'true', 'OPENAI_TIMEOUT': '10',
        'OPENAI_BASE_URL': relay(packet['provider']) + '/v1', 'OPENAI_API_KEY': packet['provider_token'],
    }
    for index, (name, value) in enumerate(packet['headers'].items()):
        key = f'GDK06_MCP_HEADER_{index}'
        extension['env_keys'].append(key)
        template = '${' + key + '}'
        if name == 'Authorization':
            template = 'Bearer ' + template
            value = value.removeprefix('Bearer ')
        extension['headers'][name] = template
        env[key] = value
    (root / 'config/config.yaml').write_text(json.dumps({'extensions': {'mandrel': extension}}))
    status = subprocess.run(
        ['goose', 'run', '--no-session', '--max-turns', '3', '--provider', 'openai',
         '--model', packet['model'], '--output-format', 'stream-json', '-i', '-'],
        cwd='/scratch', env=env, input=b'Run the assigned disposable MCP probe.\n',
        timeout=30, check=False,
    ).returncode
sys.exit(status)
'''


def provider_handler(case, token, requests):
    target = f'mandrel__{case["tool"]}'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != '/v1/chat/completions' or self.headers.get('Authorization') != 'Bearer ' + token:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_TRACE:
                    raise ValueError('invalid request size')
                payload = json.loads(self.rfile.read(length))
                if payload['model'] != MODEL or payload.get('stream') is not True:
                    raise ValueError('unexpected provider request')
                offered = any(tool.get('function', {}).get('name') == target for tool in payload.get('tools', []))
                returned = any(message.get('role') == 'tool' and message.get('tool_call_id') == CALL_ID
                               for message in payload['messages'])
            except (AttributeError, KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            emit = offered and not returned and not any(row['emitted'] for row in requests)
            requests.append({'offered': offered, 'returned': returned, 'emitted': emit})
            if emit:
                delta = {'role': 'assistant', 'tool_calls': [{
                    'index': 0, 'id': CALL_ID, 'type': 'function',
                    'function': {'name': target, 'arguments': json.dumps(case['arguments'])},
                }]}
            else:
                delta = {'role': 'assistant', 'content': 'The scripted probe step finished.'}
            chunk = {'id': 'gdk06-fixture', 'object': 'chat.completion.chunk', 'created': 1, 'model': MODEL}
            finish = 'tool_calls' if emit else 'stop'
            frames = [
                {**chunk, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
                {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]},
                {**chunk, 'choices': [], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}},
            ]
            raw = b''.join(b'data: ' + json.dumps(frame).encode() + b'\n\n' for frame in frames) + b'data: [DONE]\n\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


class ProbeProvider(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True

    def handle_error(self, *_):
        pass


def docker(*args, timeout=60, **kwargs):
    clean = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'DOCKER_CONFIG') if key in os.environ}
    return subprocess.run(['docker', '--host', 'unix:///var/run/docker.sock', *args],
                          env=clean, timeout=timeout, capture_output=True, **kwargs)


def run_container(image, mcp_socket, provider_socket, headers, token):
    name = 'mandrel-gdk06-mcp-' + uuid4().hex
    packet = {'headers': headers, 'provider_token': token, 'mcp': MCP, 'provider': PROVIDER, 'model': MODEL}
    try:
        created = docker(
            'create', '--interactive', '--name', name, '--pull=never', '--network', 'none',
            '--read-only', '--user', '65534:65534', '--cap-drop', 'ALL', '--security-opt',
            'no-new-privileges', '--pids-limit', '96', '--memory', '512m', '--cpus', '1', '--log-driver', 'none',
            '--tmpfs', '/scratch:rw,noexec,nosuid,nodev,mode=1777,size=32m',
            '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,mode=1777,size=16m',
            '--mount', f'type=bind,src={mcp_socket},dst={MCP},readonly',
            '--mount', f'type=bind,src={provider_socket},dst={PROVIDER},readonly',
            '--entrypoint', 'python3', image, '-c', CHILD, check=True, timeout=90,
        )
        container = created.stdout.decode().strip()
        config = json.loads(docker('inspect', '--type', 'container', container, check=True).stdout)[0]
        host = config['HostConfig']
        binds = {(item['Source'], item['Destination'], item['RW']) for item in config['Mounts']
                 if item['Type'] == 'bind'}
        if (host['NetworkMode'] != 'none' or host.get('PortBindings') or host['Privileged']
                or not host['ReadonlyRootfs'] or config['Config']['User'] != '65534:65534'
                or 'ALL' not in host['CapDrop'] or 'no-new-privileges' not in host['SecurityOpt']
                or set(host['Tmpfs']) != {'/scratch', '/tmp'}
                or any(item['Type'] not in ('bind', 'tmpfs') for item in config['Mounts'])
                or binds != {(str(mcp_socket), MCP, False), (str(provider_socket), PROVIDER, False)}):
            raise ValueError('native MCP probe isolation could not be verified')
        return docker('start', '-a', '-i', container, input=json.dumps(packet).encode(), timeout=45)
    finally:
        if docker('ps', '-aq', '--filter', f'name=^/{name}$', check=True).stdout.strip():
            docker('rm', '-f', name, check=True)


def classify(stdout, stderr, requests, case):
    parts = []
    for line in stdout.splitlines():
        if line.startswith('{'):
            event = json.loads(line)
            if event.get('type') == 'message':
                parts.extend(event['message']['content'])
    responses = [part['toolResult'] for part in parts if part.get('type') == 'toolResponse'
                 and part.get('id') == CALL_ID]
    emitted = sum(row['emitted'] for row in requests)
    returned = sum(row['returned'] for row in requests)
    observed = 'unmeasured'
    if emitted == len(responses) == returned == 1:
        response = responses[0]
        value = response.get('value', {})
        structured = value.get('structuredContent') or {}
        if (response.get('status') == 'error' or value.get('isError') is True
                or structured.get('ok') is False or structured.get('found') is False):
            observed = 'tool_refused'
        elif response.get('status') == 'success' and ('structuredContent' in value or value.get('content')):
            observed = 'accepted'
    elif emitted == 0 and not responses and re.search(r'\b(?:401 Unauthorized|403 Forbidden)\b', stderr):
        observed = 'transport_refused'
    data = json.dumps(responses, ensure_ascii=False)
    constraints = (all(marker in data for marker in case.get('contains', []))
                   and all(marker not in data for marker in case.get('excludes', [])))
    return {'observed': observed, 'checkPassed': observed == case['expect'] and constraints,
            'canaryConstraintsPassed': constraints, 'scriptedToolCalls': emitted,
            'nativeToolResponses': len(responses), 'toolResultsReturnedToProvider': returned,
            'targetAdvertised': any(row['offered'] for row in requests)}


def parse_config(raw):
    if len(raw) > MAX_INPUT:
        raise ValueError('native MCP probe configuration is too large')
    config = json.loads(raw)
    path = Path(config['mcp_socket']).resolve(strict=True)
    if not path.is_socket() or ',' in str(path):
        raise ValueError('a local Unix MCP socket is required')
    cases = config['cases']
    if not isinstance(cases, list) or not 0 < len(cases) <= 16:
        raise ValueError('one to sixteen native MCP probe cases are required')
    names = set()
    for case in cases:
        name = case['name']
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', name) or name in names:
            raise ValueError('invalid or duplicate native MCP probe case name')
        names.add(name)
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', case['tool']) or not isinstance(case['arguments'], dict):
            raise ValueError('native MCP probe case requires a tool and argument object')
        if case['expect'] not in ('accepted', 'tool_refused', 'transport_refused'):
            raise ValueError('native MCP probe case requires an exact acceptance or refusal expectation')
        headers = case['headers']
        if not isinstance(headers, dict) or any(key not in HEADERS for key in headers):
            raise ValueError('native MCP probe case has unsupported headers')
        if any(not isinstance(value, str) or not value or len(value) > 1024 or '\n' in value or '\r' in value
               for value in headers.values()):
            raise ValueError('invalid native MCP header value')
        if 'Authorization' in headers and not re.fullmatch(r'Bearer [A-Za-z0-9._~+/-]+=*', headers['Authorization']):
            raise ValueError('native MCP bearer has an invalid format')
        for key in ('contains', 'excludes'):
            markers = case.get(key, [])
            if isinstance(markers, str):
                markers = [markers]
            if not isinstance(markers, list) or any(not isinstance(marker, str) or not marker for marker in markers):
                raise ValueError('canary checks require nonempty strings')
            case[key] = markers
    return path, cases


def trace(directory, name, stream, raw, tokens):
    for token in tokens:
        raw = raw.replace(token.encode(), b'[redacted]')
    content = raw[:MAX_TRACE]
    (directory / f'{name}.{stream}.private.log').write_bytes(content)
    return content.decode('utf-8', errors='replace'), sha256(content).hexdigest(), len(raw) > MAX_TRACE


def probe_case(image, mcp_socket, directory, report, case):
    name = case['name']
    token = secrets.token_urlsafe(24)
    requests = []
    path = Path(directory) / f'{name}.sock'
    tokens = [token]
    if 'Authorization' in case['headers']:
        tokens.append(case['headers']['Authorization'].removeprefix('Bearer '))
    try:
        with ProbeProvider(str(path), provider_handler(case, token, requests)) as server:
            os.chmod(path, 0o666)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_container(image, mcp_socket, path, case['headers'], token)
            finally:
                server.shutdown()
                thread.join()
        stdout, out_sha, out_truncated = trace(report, name, 'stdout', result.stdout, tokens)
        stderr, err_sha, err_truncated = trace(report, name, 'stderr', result.stderr, tokens)
        row = classify(stdout, stderr, requests, case)
        row.update({'gooseExit': result.returncode, 'isolationVerified': True,
                    'stdoutSha256': out_sha, 'stderrSha256': err_sha,
                    'traceTruncated': out_truncated or err_truncated})
        if result.returncode != 0 or row['traceTruncated']:
            row['checkPassed'] = False
    except (AttributeError, KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        row = {'observed': 'unmeasured', 'checkPassed': False, 'failureKind': type(error).__name__}
        for stream in ('stdout', 'stderr'):
            trace(report, name, stream + '.failure', getattr(error, stream, None) or b'', tokens)
    finally:
        path.unlink(missing_ok=True)
    return {**row, 'name': name, 'expected': case['expect'], 'providerRequests': len(requests)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if not args.report.is_absolute() or args.report.exists():
        parser.error('report path must be new and absolute')
    try:
        mcp_socket, cases = parse_config(sys.stdin.buffer.read(MAX_INPUT + 1))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(f'invalid private probe configuration ({type(error).__name__})')
    args.report.mkdir(mode=0o700)
    image = docker('image', 'inspect', '--format', '{{.Id}}', IMAGE, check=True).stdout.decode().strip()
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise ValueError('could not resolve pinned Goose probe image')
    results = []
    with tempfile.TemporaryDirectory(prefix='gdk06-mcp-') as directory:
        for case in cases:
            results.append(probe_case(image, mcp_socket, directory, args.report, case))
            (args.report / 'receipt.json').write_text(json.dumps({
                'runtime': 'Goose 1.62.0', 'imageId': image, 'scriptedProvider': True,
                'liveModelCalls': 0, 'counts': Counter(item['observed'] for item in results),
                'cases': results,
            }, indent=2) + '\n')
    return 0 if all(row['checkPassed'] for row in results) else 1


if __name__ == '__main__':
    sys.exit(main())
