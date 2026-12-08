"""GDK-04: controller-only flat Mandrel claims and metered local attempts."""
import datetime as dt
import json
import os
import signal
import subprocess
import time
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from uuid import UUID

from coordinator import Refused, digest


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class FlatClaims:
    """Staging loopback only. Tokens stay in the controller, never worker input."""
    def __init__(self, base, bearer, project, task, actor, connection, ttl=60, timeout=3):
        u = urlsplit(base)
        if u.scheme != 'http' or u.hostname != '127.0.0.1' or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment:
            raise ValueError('loopback staging endpoint required')
        if not bearer or not actor or not connection or not 60 <= ttl <= 300:
            raise ValueError('credentials, identity and bounded lease required')
        self.base, self.scope, self.ttl, self.timeout = base.rstrip('/'), (str(UUID(project)), str(UUID(task))), ttl, timeout
        self.headers = {'Authorization': 'Bearer '+bearer, 'X-Mandrel-Project': self.scope[0], 'X-Actor-ID': actor, 'X-Connection-ID': connection, 'Content-Type': 'application/json'}
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def call(self, tool, **args):
        body = {'arguments': {'projectId': self.scope[0], 'taskId': self.scope[1], **args}}
        req = urllib.request.Request(self.base+'/mcp/tools/'+tool, data=json.dumps(body).encode(), headers=self.headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as res:
                raw = res.read(1048577)
            if len(raw)>1048576:
                raise ValueError('oversized response')
            env = json.loads(raw)
            result = env['result']; s = result['structuredContent']
            if not isinstance(s, dict) or result.get('isError') is True or env.get('success') is not True or s.get('ok') is False:
                raise ValueError('negative result')
            return s
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # A claim might have been applied before its reply was lost. Never retry here.
            raise Refused('Mandrel refused or outcome uncertain') from None

    def checked_claim(self, s, previous=None):
        try:
            claim = str(UUID(s['claimId']))
            expires = dt.datetime.fromisoformat(s['expiresAt'].replace('Z', '+00:00')).timestamp()
            if s['ok'] is not True or s['claimed'] is not True or s['taskId'] != self.scope[1] or (previous and claim != previous) or expires <= time.time()+5:
                raise ValueError('bad claim')
            return claim
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise Refused('invalid claim receipt') from None

    def claim(self):
        return self.checked_claim(self.call('task_claim', allowedStatuses=['todo','in_progress'], leaseSeconds=self.ttl))

    def renew(self, claim):
        return self.checked_claim(self.call('task_renew', claimId=claim, leaseSeconds=self.ttl), claim)

    def release(self, claim):
        s = self.call('task_release', claimId=claim)
        if s.get('released') is not True or s.get('ok') is not True or s.get('taskId') != self.scope[1] or s.get('claimId') != claim:
            raise Refused('invalid release receipt')

    def receipt(self, claim, evidence):
        # Fixed metadata key, no force override or terminal stage change.
        marker = digest(evidence)
        s = self.call('task_update', claimId=claim, metadata={'gdk04Receipt': marker})
        task = s.get('task')
        if s.get('claimFencing') == 'disabled' or s.get('action') != 'updated' or not isinstance(task, dict) or task.get('id') != self.scope[1] or not isinstance(task.get('metadata'), dict) or task['metadata'].get('gdk04Receipt') != marker:
            raise Refused('unverified update receipt')
        return marker


class Attempt:
    """Single trusted controller. Local lease and remote lease are both required."""
    def __init__(self, coordinator, remote, actor):
        self.c, self.r, self.scope = coordinator, remote, remote.scope
        self.remote_claim = remote.claim()
        self.token = None
        self.child = None
        self.closed = False
        try:
            self.token, self.epoch = coordinator.claim(self.scope, actor, remote.ttl)
        except BaseException:
            self.close()
            raise

    def stop_child(self):
        p = self.child
        if p is not None:
            # Trusted POSIX fixture process group only; not a sandbox or escaped-descendant guarantee.
            try:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=5)
            self.child = None

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.stop_child()
        finally:
            try:
                if self.token:
                    self.c.release(self.scope, self.token)
            except Refused:
                pass
            finally:
                try:
                    self.r.release(self.remote_claim)
                except Refused:
                    # A remote lease can remain held until expiration. Never force or retry.
                    pass

    def heartbeat(self):
        if self.closed:
            raise Refused('closed attempt')
        try:
            self.r.renew(self.remote_claim)
            self.c.renew(self.scope, self.token, self.r.ttl)
        except BaseException:
            self.close()
            raise

    def spawn_fixture(self, argv, cwd):
        self.heartbeat()
        if self.child is not None:
            raise Refused('already started')
        self.child = subprocess.Popen(argv, cwd=cwd, env={'PATH': os.defpath, 'LANG': 'C'}, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return self.child

    def watch_fixture(self, timeout, interval=1):
        if self.child is None or not 0 < interval <= 5 or not 0 < timeout <= 300:
            raise ValueError('fixture and bounded watch required')
        deadline = time.monotonic()+timeout
        try:
            while self.child.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError('worker deadline')
                self.heartbeat()
                time.sleep(min(interval, max(0, deadline-time.monotonic())))
            code = self.child.returncode
            self.child = None
            if code != 0:
                raise Refused('worker failed')
            self.heartbeat()
            return code
        except BaseException:
            self.close()
            raise

    def invoke(self, call_id, maximum, provider):
        """Trusted broker callback must enforce maximum total tokens at provider boundary."""
        self.heartbeat()
        self.c.reserve(self.scope, self.token, call_id, maximum)
        try:
            result, actual = provider(maximum)
            # Always settle known usage, even if the lease was lost during inference.
            if not self.c.settle(self.scope, call_id, actual):
                raise Refused('provider overrun')
            self.heartbeat()
            return result
        except BaseException:
            # Uncertain calls keep their full durable reservation. No automatic retry.
            self.close()
            raise

    def record(self, evidence):
        """Only trusted reviewed receipt bytes. No shared Git publication in GDK-04."""
        self.heartbeat()
        try:
            state = self.c.inspect(self.scope)
            if state['blocked'] or any(v['actual'] is None for v in state['calls'].values()):
                raise Refused('unsettled or quarantined')
            return self.r.receipt(self.remote_claim, evidence)
        except BaseException:
            self.close()
            raise
