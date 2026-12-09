import base64
import concurrent.futures
from contextlib import closing
import json
import sqlite3
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from coordinator import Coordinator, Refused, digest
from runtime import LocalGit, worker_server, goose_container_args


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/'state.sqlite'
        self.t=100
        self.c=Coordinator(self.db,lambda:self.t)
        self.s=('project-a','task-a'); self.other=('project-b','task-a')
        self.h='a'*40; self.target='b'*40
        for scope in (self.s,self.other): self.c.create(scope,self.h)

    def claim(self): return self.c.claim(self.s,'worker',10)[0]
    def checkpoint(self,k,target=None):
        a=self.c.submit(self.s,k,self.h,b'artifact')
        self.c.review(self.s,k,a,target or self.target,b'independent receipt')
        return a

    def test_concurrent_claims(self):
        def claim(i):
            try: return self.c.claim(self.s,str(i),10)
            except Refused: return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            winners=[x for x in pool.map(claim,range(32)) if x]
        self.assertEqual(len(winners),1)
        self.assertEqual(winners[0][1],1)

    def test_restart_and_fence(self):
        old=self.claim(); self.checkpoint(old)
        self.c.refute(self.s,old,b'failed hypothesis',b'negative receipt')
        self.c.reserve(self.s,old,'old-call',1000)
        self.t=110
        self.c=Coordinator(self.db,lambda:self.t)
        new,e=self.c.claim(self.s,'replacement',10)
        r=self.c.recovery(self.s,new)
        self.assertEqual(e,2); self.assertEqual(r['artifact'],b'artifact')
        self.assertEqual(r['evidence'],b'independent receipt')
        self.assertEqual(r['refuted'],[dict(hypothesis=b'failed hypothesis',evidence=b'negative receipt')])
        self.assertEqual(r['remaining'],15000)
        for f in (lambda:self.c.renew(self.s,old,10),lambda:self.c.submit(self.s,old,self.h,b'late'),lambda:self.c.recovery(self.other,new),lambda:self.c.enqueue(self.s,old)):
            with self.assertRaises(Refused): f()
        self.assertTrue(self.c.settle(self.s,'old-call',700))
        self.assertEqual(self.c.recovery(self.s,new)['remaining'],15300)
        with self.assertRaises(Refused): self.c.refute(self.s,new,b'failed hypothesis',b'negative receipt')

    def test_clock_rollback(self):
        k=self.claim(); self.t=110
        with self.assertRaises(Refused): self.c.recovery(self.s,k)
        self.t=109
        with self.assertRaises(Refused): self.c.recovery(self.s,k)
        self.t=110
        self.assertEqual(self.c.claim(self.s,'new',10)[1],2)

    def test_candidates_and_corruption(self):
        k=self.claim(); a=self.checkpoint(k)
        self.assertEqual(a,self.c.submit(self.s,k,self.h,b'artifact'))
        with self.assertRaises(Refused): self.c.submit(self.s,k,self.h,b'changed')
        with self.assertRaises(Refused): self.c.submit(self.s,k,self.target,b'artifact')
        with self.assertRaises(Refused): self.c.review(self.s,k,digest(b'missing'),self.target,b'evidence')
        with closing(sqlite3.connect(self.db)) as db:
            with db: db.execute('UPDATE blob SET data=? WHERE hash=?',(b'corrupt',a))
        with self.assertRaises(RuntimeError): self.c.recovery(self.s,k)
        with self.assertRaises(RuntimeError): self.c.enqueue(self.s,k)

    def test_budget(self):
        k=self.claim(); self.checkpoint(k); self.c.reserve(self.s,k,'call',16000)
        with self.assertRaises(Refused): self.c.reserve(self.s,k,'other',1)
        with self.assertRaises(Refused): self.c.enqueue(self.s,k)
        self.assertTrue(self.c.settle(self.s,'call',1000))
        self.assertTrue(self.c.settle(self.s,'call',1000))
        with self.assertRaises(Refused): self.c.settle(self.s,'call',999)
        self.c.reserve(self.s,k,'next',15000)
        self.assertFalse(self.c.settle(self.s,'next',15001))
        self.assertTrue(self.c.inspect(self.s)['blocked'])
        with self.assertRaises(Refused): self.c.enqueue(self.s,k)

    def test_git_cas_lost_response(self):
        repo=Path(self.tmp.name)/'repo'; repo.mkdir()
        def git(*args): return subprocess.check_output(['git','-C',str(repo),*args],text=True).strip()
        git('init','-q','-b','main'); git('config','user.name','Test'); git('config','user.email','test@example.invalid')
        git('commit','--allow-empty','-qm','base'); h=git('rev-parse','HEAD')
        git('commit','--allow-empty','-qm','candidate'); target=git('rev-parse','HEAD')
        bare=Path(self.tmp.name)/'remote.git'
        subprocess.run(['git','clone','--bare','-q',str(repo),str(bare)],check=True)
        subprocess.run(['git','-C',str(bare),'update-ref','refs/heads/main',h,target],check=True)
        scope=('project','git-task'); self.c.create(scope,h); k=self.c.claim(scope,'worker',10)[0]
        a=self.c.submit(scope,k,h,b'candidate'); self.c.review(scope,k,a,target,b'checked')
        self.c.enqueue(scope,k); remote=LocalGit(bare,'refs/heads/main')
        class Lost:
            def read(self): return remote.read()
            def cas(self,expected,new): remote.cas(expected,new); raise OSError('lost response')
        with self.assertRaises(OSError): self.c.reconcile(scope,Lost())
        self.assertEqual(remote.read(),target)
        self.assertIsNotNone(self.c.inspect(scope)['outbox'])
        self.c=Coordinator(self.db,lambda:self.t)
        self.assertEqual(self.c.reconcile(scope,remote),'published')
        self.assertEqual(self.c.reconcile(scope,remote),'idle')
        self.assertEqual(len(self.c.inspect(scope)['accepted']),1)

    def test_foreign_head(self):
        k=self.claim(); self.checkpoint(k); self.c.enqueue(self.s,k)
        class Remote:
            def read(self): return 'c'*40
            def cas(self,*_): raise AssertionError('must not overwrite')
        self.assertEqual(self.c.reconcile(self.s,Remote()),'quarantined')
        with self.assertRaises(Refused): self.c.claim(self.s,'new',10)

    def test_loopback_capabilities(self):
        server=worker_server(self.c); thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        self.addCleanup(server.server_close); self.addCleanup(thread.join,2); self.addCleanup(server.shutdown)
        k=self.claim()
        def request(path,token,body):
            req=urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+path,data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            try:
                with urllib.request.urlopen(req,timeout=2) as r: return r.status,json.load(r)
            except urllib.error.HTTPError as e: return e.code,json.load(e)
        body={'project':self.s[0],'task':self.s[1]}
        self.assertEqual(request('/recovery',k,body)[0],200)
        self.assertEqual(request('/recovery','bad',body)[0],403)
        self.assertEqual(request('/recovery',k,{**body,'project':self.other[0]})[0],403)
        self.assertEqual(request('/submit',k,{**body,'parent':self.h,'artifact':base64.b64encode(b'candidate').decode()})[0],200)
        self.assertEqual(request('/submit',k,{**body,'parent':self.h,'artifact':'bad','verified':True})[0],400)
        self.assertEqual(request('/publish',k,body)[0],404)
        self.t=110
        self.assertEqual(request('/recovery',k,body)[0],403)

    def test_offline_container_command(self):
        args=goose_container_args('example.invalid/goose@sha256:'+'a'*64,'test-worker')
        self.assertIn('--read-only',args); self.assertEqual(args[args.index('--network')+1],'none')
        self.assertEqual(args[-1],'--version')
        with self.assertRaises(ValueError): goose_container_args('goose:latest','test-worker')


if __name__=='__main__': unittest.main(verbosity=2)
