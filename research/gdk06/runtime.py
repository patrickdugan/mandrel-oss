"""Disposable worker lifecycle. The coordinator owns scope, evidence and publication."""

import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from uuid import uuid4


MAX_PACKET = 256 * 1024
MAX_EVENT = 24 * 1024 * 1024 + 4096


class RuntimeFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Evidence:
    worker_id: str
    exit_code: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class Termination:
    worker_id: str
    exit_code: int
    running: bool
    removed: bool
    killed: bool


@dataclass(eq=False)
class Worker:
    id: str
    _process: subprocess.Popen = field(repr=False)
    _buffer: bytearray = field(default_factory=bytearray, repr=False)
    _pending: bool = field(default=False, repr=False)


class GooseRuntime:
    """Controller only. An instance owns its Docker workers and no other containers."""

    def __init__(self, image, broker_socket, docker_host='unix:///var/run/docker.sock'):
        socket_path = Path(broker_socket).resolve(strict=True)
        if not socket_path.is_socket() or ',' in str(socket_path):
            raise ValueError('a Unix broker socket path is required')
        if not docker_host.startswith('unix:///'):
            raise ValueError('a local Unix Docker endpoint is required')
        self.socket = socket_path
        self.docker = ['docker', '--host', docker_host]
        self.env = {key: value for key, value in os.environ.items() if key not in {
            'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH',
        }}
        self.image = self._docker('image', 'inspect', '--format', '{{.Id}}', image)
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', self.image):
            raise RuntimeFailure('Docker did not resolve a single worker image')
        self._workers = set()
        self._terminations = {}

    def _docker(self, *args, timeout=30):
        try:
            result = subprocess.run(self.docker + list(args), env=self.env, text=True,
                                    stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeFailure(f'Docker {args[0]} could not be measured') from error
        if result.returncode:
            raise RuntimeFailure(f'Docker {args[0]} failed: {result.stderr.strip()[:1000]}')
        return result.stdout.strip()

    def _event(self, worker, timeout):
        deadline = time.monotonic() + timeout
        fd = worker._process.stdout.fileno()
        with selectors.DefaultSelector() as ready:
            ready.register(fd, selectors.EVENT_READ)
            while (end := worker._buffer.find(b'\n')) < 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not ready.select(remaining):
                    raise TimeoutError('worker did not return evidence before its deadline')
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise RuntimeFailure('worker attachment exited before evidence was available')
                worker._buffer.extend(chunk)
                if len(worker._buffer) > MAX_EVENT:
                    raise RuntimeFailure('worker evidence exceeded the transport limit')
        line = bytes(worker._buffer[:end])
        del worker._buffer[:end + 1]
        try:
            message = json.loads(line)
        except (UnicodeError, ValueError) as error:
            raise RuntimeFailure('worker did not emit a valid lifecycle event') from error
        if not isinstance(message, dict):
            raise RuntimeFailure('worker did not emit a lifecycle event object')
        return message

    def create(self):
        name = f'mandrel-gdk06-{uuid4().hex}'
        process = None
        try:
            container = self._docker(
                'create', '--interactive', '--name', name, '--network', 'none', '--read-only',
                '--user', '65534:65534', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--pids-limit', '128', '--memory', '512m', '--cpus', '1', '--log-driver', 'none',
                '--tmpfs', '/scratch:rw,nosuid,nodev,noexec,mode=1777,size=64m',
                '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,mode=1777,size=16m',
                '--mount', f'type=bind,src={self.socket},dst=/run/gdk06-broker.sock,readonly',
                '--workdir', '/scratch', self.image, timeout=90,
            )
            if not re.fullmatch(r'[0-9a-f]{64}', container):
                raise RuntimeFailure('Docker did not return a full container ID')
            with tempfile.TemporaryFile() as errors:
                process = subprocess.Popen(self.docker + ['start', '-a', '-i', container],
                                           env=self.env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=errors, bufsize=0)
                worker = Worker(container, process)
                try:
                    if self._event(worker, 30) != {'event': 'ready'}:
                        raise RuntimeFailure('worker did not initialize')
                    self._inspect_isolation(worker)
                except (TimeoutError, RuntimeFailure) as error:
                    errors.seek(0)
                    detail = errors.read(1000).decode('utf-8', errors='replace').strip()
                    if detail:
                        raise RuntimeFailure(f'worker initialization failed: {detail}') from error
                    raise
        except BaseException:
            try:
                if self._docker('ps', '-aq', '--filter', f'name=^/{name}$'):
                    self._docker('rm', '--force', name)
            finally:
                if process:
                    self._close_attachment(process)
            raise
        self._workers.add(worker)
        return worker

    def _inspect_isolation(self, worker):
        host, identity, mounts = (
            json.loads(line) for line in self._docker(
                'inspect', '--type', 'container', '--format',
                '{{json .HostConfig}}{{println}}{{json .Config.User}}{{println}}{{json .Mounts}}',
                worker.id,
            ).splitlines()
        )
        bind = [item for item in mounts if item['Type'] == 'bind']
        tmpfs = host.get('Tmpfs') or {}
        expected_tmpfs = {'/scratch', '/tmp'}
        checks = {
            'network_none': host['NetworkMode'] == 'none' and not host.get('PortBindings'),
            'nonroot': identity == '65534:65534' and not host['Privileged'],
            'read_only_root': host['ReadonlyRootfs'] is True,
            'capabilities_dropped': ('ALL' in host.get('CapDrop', [])
                                     and not host.get('CapAdd')
                                     and 'no-new-privileges' in host.get('SecurityOpt', [])),
            'broker_socket_only': (len(bind) == 1 and bind[0]['Source'] == str(self.socket)
                                   and bind[0]['Destination'] == '/run/gdk06-broker.sock'
                                   and not bind[0]['RW'] and all(
                                       item['Type'] == 'bind' or (
                                           item['Type'] == 'tmpfs' and item['Destination'] in expected_tmpfs
                                       ) for item in mounts)),
            'restricted_tmpfs': (set(tmpfs) == expected_tmpfs and all(
                {'noexec', 'nosuid', 'nodev'}.issubset(options.split(',')) for options in tmpfs.values()
            )),
        }
        if not all(checks.values()):
            failed = ', '.join(key for key, passing in checks.items() if not passing)
            raise RuntimeFailure(f'worker isolation failed: {failed}')
        return checks

    def isolation(self, worker):
        """Return sanitized checks against the runtime configuration Docker applied."""
        if worker not in self._workers:
            raise RuntimeFailure('worker is not owned by this runtime')
        return self._inspect_isolation(worker)

    def dispatch(self, worker, *, prompt, model, token):
        """Deliver one bounded prompt with a coordinator-issued attempt capability."""
        if worker not in self._workers or worker._pending:
            raise RuntimeFailure('a ready worker owned by this runtime is required')
        if not isinstance(prompt, str) or not prompt or not isinstance(model, str) or not model:
            raise ValueError('worker prompt and model must be nonempty text')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', token):
            raise ValueError('a scoped bearer credential is required')
        packet = json.dumps({'prompt': prompt, 'model': model, 'token': token},
                            ensure_ascii=False).encode('utf-8') + b'\n'
        if len(packet) > MAX_PACKET:
            raise ValueError('worker packet exceeds the transport limit')
        worker._pending = True
        try:
            # Use a buffered writer to handle short writes on the subprocess pipe.
            with os.fdopen(os.dup(worker._process.stdin.fileno()), 'wb') as stream:
                stream.write(packet)
        except OSError:
            raise RuntimeFailure('worker attachment refused the packet') from None

    def retrieve(self, worker, timeout=180):
        if worker not in self._workers or not worker._pending:
            raise RuntimeFailure('no evidence is pending for this worker')
        if not 0 < timeout <= 210:
            raise ValueError('a bounded evidence timeout is required')
        message = self._event(worker, timeout)
        worker._pending = False
        if (message.get('event') != 'evidence' or type(message.get('exit_code')) is not int
                or not all(isinstance(message.get(key), str) for key in ('stdout', 'stderr'))):
            raise RuntimeFailure('worker did not return valid evidence')
        return Evidence(worker.id, message['exit_code'], message['stdout'], message['stderr'])

    def deliver(self, worker, *, prompt, model, token, timeout=180):
        self.dispatch(worker, prompt=prompt, model=model, token=token)
        return self.retrieve(worker, timeout=timeout)

    @staticmethod
    def _close_attachment(process):
        process.stdin.close()
        process.stdout.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def _state(self, worker):
        return json.loads(self._docker('inspect', '--type', 'container', '--format',
                                       '{{json .State}}', worker.id))

    def terminate(self, worker):
        if worker in self._terminations:
            return self._terminations[worker]
        if worker not in self._workers:
            raise RuntimeFailure('worker is not owned by this runtime')
        killed = self._state(worker)['Running']
        if killed:
            self._docker('kill', '--signal', 'KILL', worker.id)
        state = self._state(worker)
        if state['Running'] or state['Pid'] != 0:
            raise RuntimeFailure('worker termination was not confirmed')
        self._docker('rm', worker.id)
        if self._docker('ps', '-aq', '--no-trunc', '--filter', f'id={worker.id}'):
            raise RuntimeFailure('worker removal was not confirmed')
        self._close_attachment(worker._process)
        self._workers.remove(worker)
        receipt = Termination(worker.id, state['ExitCode'], False, True, killed)
        self._terminations[worker] = receipt
        return receipt

    def replace(self, worker):
        self.terminate(worker)
        return self.create()


class LunaRuntime:
    """This execution environment exposes no documented Luna worker lifecycle API."""

    blocked = ('creation', 'isolation', 'scoped_task_delivery', 'evidence_retrieval',
               'termination', 'termination_confirmation', 'replacement')

    def _unavailable(self, *args, **kwargs):
        raise RuntimeFailure('blocked: no documented Luna worker lifecycle API is exposed')

    create = dispatch = retrieve = deliver = terminate = replace = isolation = _unavailable
