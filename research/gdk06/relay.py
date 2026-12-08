"""Worker entrypoint. Relay Goose HTTP to the single mounted broker socket."""

import json
import os
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading


BROKER = '/run/gdk06-broker.sock'
MAX_PACKET = 256 * 1024
MAX_TRACE = 2 * 1024 * 1024
READ_TIMEOUT = 210


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
            upstream.settimeout(READ_TIMEOUT)
            self.request.settimeout(READ_TIMEOUT)
            upstream.connect(BROKER)
            peers = {self.request: upstream, upstream: self.request}
            while peers:
                readable, _, _ = select.select(tuple(peers), (), (), READ_TIMEOUT)
                if not readable:
                    return
                for source in readable:
                    target = peers[source]
                    data = source.recv(65536)
                    if data:
                        target.sendall(data)
                    else:
                        del peers[source]
                        target.shutdown(socket.SHUT_WR)


class RelayServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A peer can disconnect between select and send, including at termination.
        # Goose receives a connection failure without dumping request headers.
        pass


def emit(event):
    print(json.dumps(event, separators=(',', ':')), flush=True)


def run_step(packet, port):
    prompt, model, token = (packet[key] for key in ('prompt', 'model', 'token'))
    if not all(isinstance(value, str) and value for value in (prompt, model, token)):
        raise ValueError('malformed worker packet')
    environment = {
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'LANG': 'C.UTF-8',
        'HOME': '/scratch',
        'XDG_CONFIG_HOME': '/scratch/config',
        'XDG_DATA_HOME': '/scratch/data',
        'XDG_STATE_HOME': '/scratch/state',
        'GOOSE_DISABLE_KEYRING': 'true',
        'GOOSE_DISABLE_SESSION_NAMING': 'true',
        'OPENAI_BASE_URL': f'http://127.0.0.1:{port}/v1',
        'OPENAI_API_KEY': token,
        'OPENAI_TIMEOUT': '180',
    }
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        status = subprocess.run(
            ['goose', 'run', '--no-profile', '--no-session', '--max-turns', '1',
             '--provider', 'openai', '--model', model, '--output-format', 'stream-json',
             '--instructions', '-'],
            cwd='/scratch', env=environment, input=prompt.encode(), stdout=out, stderr=err,
        ).returncode
        result = {'event': 'evidence', 'exit_code': status}
        for name, file in (('stdout', out), ('stderr', err)):
            file.seek(0)
            value = file.read(MAX_TRACE + 1)
            if len(value) > MAX_TRACE:
                raise ValueError('worker evidence limit exceeded')
            result[name] = value.decode('utf-8', errors='replace').replace(token, '[redacted]')
        emit(result)


def main():
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(3)
        probe.connect(BROKER)
    with RelayServer(('127.0.0.1', 0), Relay) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        emit({'event': 'ready'})
        # The worker lives across steps. Goose executes one headless step per packet.
        # A controller can kill the entire container during inference or while it awaits
        # further work after an independently verified checkpoint.
        while packet := sys.stdin.buffer.readline(MAX_PACKET + 1):
            if len(packet) > MAX_PACKET:
                return 2
            try:
                run_step(json.loads(packet), server.server_address[1])
            except (KeyError, OSError, TypeError, ValueError):
                emit({'event': 'error', 'message': 'worker step or evidence collection failed'})
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
