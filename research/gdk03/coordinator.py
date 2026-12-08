"""Single-host coordinator pilot. Trusted controller calls; scoped worker capabilities."""
import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

CAP = 16000
MAX_BYTES = 1048576


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git_id(value):
    return isinstance(value, str) and len(value) in (40, 64) and all(c in '0123456789abcdef' for c in value)


def payload(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError('invalid payload')
    return data


class Refused(Exception):
    pass


class Coordinator:
    def __init__(self, path, clock=lambda: int(time.time())):
        self.path, self.clock = str(path), clock
        with self.tx() as db:
            db.execute('CREATE TABLE IF NOT EXISTS task (project TEXT, task TEXT, state TEXT NOT NULL, PRIMARY KEY(project,task))')
            db.execute('CREATE TABLE IF NOT EXISTS blob (project TEXT, task TEXT, hash TEXT, data BLOB NOT NULL, PRIMARY KEY(project,task,hash))')
            db.execute('CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY CHECK(id=1), value INTEGER NOT NULL)')
            db.execute('INSERT OR IGNORE INTO clock VALUES (1,0)')

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except Refused:
            # Refusals commit only the observed clock watermark. Methods must check before writes.
            db.commit()
            raise
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def now(self, db):
        n = self.clock()
        last = db.execute('SELECT value FROM clock WHERE id=1').fetchone()[0]
        if type(n) is not int or n < last or n > 2**62:
            raise Refused('clock rollback or invalid clock')
        db.execute('UPDATE clock SET value=? WHERE id=1', (n,))
        return n

    def load(self, db, scope):
        row = db.execute('SELECT state FROM task WHERE project=? AND task=?', scope).fetchone()
        if row is None:
            raise Refused('unknown scope')
        return json.loads(row[0])

    def save(self, db, scope, s):
        db.execute('UPDATE task SET state=? WHERE project=? AND task=?', (json.dumps(s, sort_keys=True), *scope))

    def put(self, db, scope, data):
        h = digest(payload(data))
        db.execute('INSERT OR IGNORE INTO blob VALUES (?,?,?,?)', (*scope, h, data))
        if self.get(db, scope, h) != data:
            raise RuntimeError('blob mismatch')
        return h

    def get(self, db, scope, h):
        row = db.execute('SELECT data FROM blob WHERE project=? AND task=? AND hash=?', (*scope, h)).fetchone()
        if row is None or digest(row[0]) != h:
            raise RuntimeError('missing or corrupt blob')
        return row[0]

    def create(self, scope, head):
        if len(scope) != 2 or any(not isinstance(v, str) or not v or len(v)>128 for v in scope) or not git_id(head):
            raise ValueError('invalid scope or head')
        s = dict(head=head, epoch=0, lease=None, candidate=None, checkpoint=None, calls={}, refuted={}, outbox=None, accepted=[], blocked=False)
        with self.tx() as db:
            db.execute('INSERT INTO task VALUES (?,?,?)', (*scope, json.dumps(s, sort_keys=True)))

    def inspect(self, scope):
        with self.tx() as db:
            s = self.load(db, scope)
            if s['lease']:
                s['lease'].pop('key')
            return s

    def authorize(self, s, token, now):
        lease = s['lease']
        if not isinstance(token, str) or len(token)!=64 or not lease or now >= lease['until'] or not secrets.compare_digest(digest(token.encode()), lease['key']):
            raise Refused('claim lost')
        if s['blocked'] or s['outbox']:
            raise Refused('task quarantined or publishing')

    def claim(self, scope, actor, ttl):
        if not isinstance(actor, str) or not actor or len(actor)>128 or type(ttl) is not int or not 1<=ttl<=300:
            raise ValueError('invalid claim')
        with self.tx() as db:
            n, s = self.now(db), self.load(db, scope)
            if s['blocked'] or s['outbox'] or (s['lease'] and n<s['lease']['until']):
                raise Refused('held or quarantined')
            token = secrets.token_hex(32)
            s['epoch'] += 1
            s['lease'] = dict(actor=actor, until=n+ttl, key=digest(token.encode()))
            s['candidate'] = None
            self.save(db, scope, s)
            return token, s['epoch']

    def renew(self, scope, token, ttl):
        if type(ttl) is not int or not 1<=ttl<=300:
            raise ValueError('invalid ttl')
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            s['lease']['until']=n+ttl
            self.save(db,scope,s)

    def release(self, scope, token):
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            s['lease']=None
            self.save(db,scope,s)

    def recovery(self, scope, token):
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            cp=s['checkpoint']
            return dict(head=s['head'],epoch=s['epoch'],remaining=CAP-self.cost(s),refuted=[dict(hypothesis=self.get(db,scope,h),evidence=self.get(db,scope,e)) for h,e in s['refuted'].items()],checkpoint=cp,artifact=self.get(db,scope,cp['artifact']) if cp else None,evidence=self.get(db,scope,cp['evidence']) if cp else None)

    def submit(self, scope, token, parent, data):
        payload(data)
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            if parent!=s['head']:
                raise Refused('wrong parent')
            h=digest(data)
            if s['candidate'] and s['candidate']['artifact']!=h:
                raise Refused('one candidate per claim')
            self.put(db,scope,data)
            s['candidate']=dict(artifact=h,parent=parent,epoch=s['epoch'])
            self.save(db,scope,s)
            return h

    def review(self, scope, token, artifact, target, evidence):
        """Trusted controller has independently reviewed bytes and target binding."""
        payload(evidence)
        if not git_id(target):
            raise ValueError('invalid target')
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            c=s['candidate']
            if not c or c['artifact']!=artifact or c['epoch']!=s['epoch'] or c['parent']!=s['head'] or target==s['head'] or any(a['artifact']==artifact for a in s['accepted']):
                raise Refused('candidate mismatch')
            self.get(db,scope,artifact)
            s['checkpoint']={**c,'target':target,'evidence':self.put(db,scope,evidence)}
            self.save(db,scope,s)

    def refute(self, scope, token, hypothesis, evidence):
        """Trusted controller records an independently reviewed negative result."""
        payload(hypothesis); payload(evidence)
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            h=digest(hypothesis)
            if h in s['refuted']:
                raise Refused('already refuted')
            self.put(db,scope,hypothesis)
            s['refuted'][h]=self.put(db,scope,evidence)
            self.save(db,scope,s)

    @staticmethod
    def cost(s):
        return sum(c['reserved'] if c['actual'] is None else c['actual'] for c in s['calls'].values())

    def reserve(self, scope, token, call_id, maximum):
        if not isinstance(call_id,str) or not call_id or len(call_id)>128 or type(maximum) is not int or not 1<=maximum<=CAP:
            raise ValueError('invalid reservation')
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            if call_id in s['calls'] or self.cost(s)+maximum>CAP:
                raise Refused('duplicate call or budget')
            s['calls'][call_id]=dict(reserved=maximum,actual=None,epoch=s['epoch'])
            self.save(db,scope,s)

    def settle(self, scope, call_id, actual):
        """Trusted metering, including results arriving after lease loss."""
        if type(actual) is not int or actual<0:
            raise ValueError('invalid metering')
        with self.tx() as db:
            s=self.load(db,scope)
            c=s['calls'].get(call_id)
            if c is None or (c['actual'] is not None and c['actual']!=actual):
                raise Refused('unknown or conflicting settlement')
            c['actual']=actual
            if actual>c['reserved']:
                s['blocked']=True
            self.save(db,scope,s)
            return not s['blocked']

    def enqueue(self, scope, token):
        with self.tx() as db:
            n,s=self.now(db),self.load(db,scope)
            self.authorize(s,token,n)
            c=s['checkpoint']
            if not c or c['parent']!=s['head'] or any(v['actual'] is None for v in s['calls'].values()):
                raise Refused('no checkpoint or unsettled calls')
            self.get(db,scope,c['artifact']); self.get(db,scope,c['evidence'])
            s['outbox']={**c,'approved_epoch':s['epoch']}
            s['lease']=None
            self.save(db,scope,s)

    def reconcile(self, scope, remote):
        """Trusted scope-bound remote: read(), cas(expected,target). CAS must be atomic."""
        with self.tx() as db:
            s=self.load(db,scope)
            o=s['outbox']
            if not o:
                return 'idle'
            if s['blocked']:
                return 'quarantined'
            # Keep the write lock through remote operations in this single-host pilot.
            # On ambiguous failure rollback; the already committed outbox survives.
            if s['head']!=o['parent']:
                raise RuntimeError('outbox parent mismatch')
            self.get(db,scope,o['artifact']); self.get(db,scope,o['evidence'])
            current=remote.read()
            if current==o['parent']:
                remote.cas(o['parent'],o['target'])
                current=remote.read()
            if current==o['target']:
                s['head']=current
                s['accepted'].append(o)
                s['outbox']=s['checkpoint']=s['candidate']=None
                self.save(db,scope,s)
                return 'published'
            if current==o['parent']:
                return 'pending'
            s['blocked']=True
            self.save(db,scope,s)
            return 'quarantined'
