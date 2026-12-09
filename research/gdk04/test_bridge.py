import datetime as dt
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

from coordinator import Coordinator, Refused, digest
from bridge import FlatClaims, Attempt


class ContractStub:
    def __init__(self, scope):
        self.scope=scope; self.claim=None; self.fail=None; self.requests=[]; self.receipt=None
        self.bearer=secrets.token_hex(16)
        stub=self
        class H(BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def do_POST(self):
                tool=self.path.split('/')[-1]
                a=json.loads(self.rfile.read(int(self.headers['Content-Length'])))['arguments']
                stub.requests.append(tool)
                assert self.headers['Authorization']=='Bearer '+stub.bearer
                assert self.headers['X-Mandrel-Project']==stub.scope[0]
                assert self.headers['X-Actor-ID']=='controller'
                assert self.headers['X-Connection-ID']=='test-connection'
                assert (a['projectId'],a['taskId'])==stub.scope
                s={'ok':True,'taskId':stub.scope[1]}
                error=False
                if tool=='task_claim' and not stub.claim:
                    assert a['allowedStatuses']==['todo','in_progress']
                    stub.claim=str(uuid4()); s.update(claimed=True,claimId=stub.claim)
                elif tool=='task_renew' and a.get('claimId')==stub.claim and stub.claim:
                    s.update(claimed=True,claimId=stub.claim)
                elif tool=='task_release' and a.get('claimId')==stub.claim and stub.claim:
                    s.update(released=True,claimId=stub.claim); stub.claim=None
                elif tool=='task_update' and a.get('claimId')==stub.claim and stub.claim:
                    stub.receipt=a['metadata']['gdk04Receipt']
                    s={'action':'updated','task':{'id':stub.scope[1],'metadata':a['metadata']}}
                else:
                    s={'ok':False,'reason':'claim-lost'}; error=True
                if tool in ('task_claim','task_renew') and not error:
                    s['expiresAt']=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=60)).isoformat()
                if stub.fail==tool:
                    s={'ok':False,'reason':'claim-lost'}; error=True
                if stub.fail=='disabled-update' and tool=='task_update': s['claimFencing']='disabled'
                if stub.fail=='wrong-renew' and tool=='task_renew': s['claimId']=str(uuid4())
                b=json.dumps({'success':not error,'result':{'isError':error,'structuredContent':s}}).encode()
                self.send_response(200); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),H)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
    def close(self): self.server.shutdown(); self.server.server_close(); self.thread.join(2)
    def adapter(self):
        return FlatClaims('http://127.0.0.1:'+str(self.server.server_port), self.bearer,*self.scope,'controller','test-connection')


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.scope=(str(uuid4()),str(uuid4())); self.path=Path(self.tmp.name)/'state.sqlite'
        self.c=Coordinator(self.path); self.c.create(self.scope,'a'*40)
        self.stub=ContractStub(self.scope); self.addCleanup(self.stub.close)
    def start(self):
        a=Attempt(self.c,self.stub.adapter(),'worker'); self.addCleanup(a.close); return a
    def test_claim_renew_fenced_receipt_release(self):
        a=self.start(); self.assertEqual(a.invoke('one',100,lambda cap:('answer',40)),'answer')
        self.assertEqual(a.record(b'reviewed'),digest(b'reviewed')); self.assertEqual(self.stub.receipt,digest(b'reviewed'))
        a.close(); self.assertIsNone(self.stub.claim); self.assertIsNone(self.c.inspect(self.scope)['lease'])
    def test_renew_failure_kills_real_worker(self):
        a=self.start(); p=a.spawn_fixture([sys.executable,'-c','import time; time.sleep(60)'],self.tmp.name)
        self.assertIsNone(p.poll()); self.stub.fail='task_renew'
        with self.assertRaises(Refused): a.heartbeat()
        self.assertEqual(p.returncode,-9); self.assertTrue(a.closed)
        with self.assertRaises(Refused): a.record(b'late')
        self.assertNotIn('task_update',self.stub.requests)
    def test_wrong_renew_token_kills_worker(self):
        a=self.start(); p=a.spawn_fixture([sys.executable,'-c','import time; time.sleep(60)'],self.tmp.name)
        self.stub.fail='wrong-renew'
        with self.assertRaises(Refused): a.heartbeat()
        self.assertEqual(p.returncode,-9)
    def test_lost_lease_during_call_is_charged(self):
        a=self.start()
        def provider(cap): self.stub.claim=None; return 'late',73
        with self.assertRaises(Refused): a.invoke('late',100,provider)
        self.assertEqual(self.c.inspect(self.scope)['calls']['late']['actual'],73)
        replacement=self.start(); self.assertEqual(replacement.epoch,2)
        self.assertEqual(self.c.recovery(self.scope,replacement.token)['remaining'],15927)
    def test_unknown_usage_stays_reserved_across_restart(self):
        a=self.start()
        def provider(cap): raise TimeoutError('ambiguous')
        with self.assertRaises(TimeoutError): a.invoke('unknown',900,provider)
        self.c=Coordinator(self.path); b=self.start()
        self.assertEqual(self.c.recovery(self.scope,b.token)['remaining'],15100)
        with self.assertRaises(Refused): b.record(b'no usage')
    def test_overrun_quarantines(self):
        a=self.start()
        with self.assertRaises(Refused): a.invoke('over',10,lambda cap:('x',11))
        self.assertTrue(self.c.inspect(self.scope)['blocked']); self.assertTrue(a.closed)
        self.assertIsNone(self.stub.claim)
    def test_budget_refuses_before_provider(self):
        a=self.start(); a.invoke('full',16000,lambda cap:('ok',cap))
        def unexpected(_): self.fail('provider should not run')
        with self.assertRaises(Refused): a.invoke('extra',1,unexpected)
    def test_initial_refusal_creates_no_local_lease(self):
        self.stub.fail='task_claim'
        with self.assertRaises(Refused): self.start()
        self.assertIsNone(self.c.inspect(self.scope)['lease']); self.assertEqual(self.stub.requests,['task_claim'])
    def test_local_claim_conflict_releases_remote(self):
        self.c.claim(self.scope,'other',60)
        with self.assertRaises(Refused): self.start()
        self.assertIsNone(self.stub.claim)
    def test_non_loopback_rejected(self):
        with self.assertRaises(ValueError): FlatClaims('https://example.invalid','x',*self.scope,'controller','connection')
    def test_watch_deadline_kills_process(self):
        a=self.start(); p=a.spawn_fixture([sys.executable,'-c','import time; time.sleep(60)'],self.tmp.name)
        with self.assertRaises(TimeoutError): a.watch_fixture(0.1,0.02)
        self.assertEqual(p.returncode,-9); self.assertTrue(a.closed)
    def test_watch_success(self):
        a=self.start(); a.spawn_fixture([sys.executable,'-c','pass'],self.tmp.name)
        self.assertEqual(a.watch_fixture(2,0.02),0); self.assertFalse(a.closed)
    def test_disabled_fencing_response_refused(self):
        a=self.start(); self.stub.fail='disabled-update'
        with self.assertRaises(Refused): a.record(b'reviewed')
        self.assertTrue(a.closed)
    def test_receipt_refusal_closes_attempt(self):
        a=self.start(); self.stub.fail='task_update'
        with self.assertRaises(Refused): a.record(b'reviewed')
        self.assertTrue(a.closed)


if __name__=='__main__': unittest.main(verbosity=2)
