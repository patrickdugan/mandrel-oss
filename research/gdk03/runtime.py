"""Local Git CAS and loopback-only worker transport; no production deployment."""
import base64
import json
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from coordinator import MAX_BYTES, Refused, git_id


class LocalGit:
    def __init__(self, path, ref):
        if not ref.startswith('refs/heads/'):
            raise ValueError('branch ref required')
        self.path, self.ref = path, ref
        self.git('check-ref-format', ref)
        if self.git('rev-parse','--is-bare-repository')!='true':
            raise ValueError('bare repository required')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.path), *args], check=True, capture_output=True, text=True, timeout=10).stdout.strip()

    def read(self):
        return self.git('rev-parse', '--verify', self.ref)

    def cas(self, expected, target):
        if not git_id(expected) or not git_id(target) or self.git('rev-list', '--parents', '-n', '1', target).split() != [target, expected]:
            raise ValueError('target must be a direct single-parent commit')
        self.git('update-ref', self.ref, target, expected)


def worker_server(coordinator, port=0):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_):
            pass

        def reply(self, status, result):
            def encode(v):
                if isinstance(v, bytes):
                    return base64.b64encode(v).decode('ascii')
                raise TypeError('unexpected reply value')
            data=json.dumps(result, default=encode).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                if self.path not in ('/recovery','/submit'):
                    self.reply(404,{'error':'unknown operation'}); return
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<=2*MAX_BYTES or self.headers.get('Transfer-Encoding'):
                    raise ValueError('invalid request length')
                auth=self.headers.get('Authorization','')
                if not auth.startswith('Bearer '):
                    raise Refused('missing capability')
                body=json.loads(self.rfile.read(n))
                if not isinstance(body,dict) or not isinstance(body.get('project'),str) or not isinstance(body.get('task'),str):
                    raise ValueError('invalid scope')
                scope=(body['project'],body['task']); token=auth[7:]
                keys={'project','task'}
                if self.path=='/recovery' and set(body)==keys:
                    result=coordinator.recovery(scope,token)
                elif self.path=='/submit' and set(body)==keys|{'parent','artifact'}:
                    data=base64.b64decode(body['artifact'],validate=True)
                    result={'artifact':coordinator.submit(scope,token,body['parent'],data)}
                else:
                    raise ValueError('invalid request fields')
                self.reply(200,result)
            except Refused:
                self.reply(403,{'error':'refused'})
            except (ValueError,TypeError,KeyError):
                self.reply(400,{'error':'invalid request'})
            except Exception:
                self.reply(500,{'error':'controller failure'})
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    return server


def goose_container_args(image, name):
    """Offline disposable Goose CLI smoke argv, no mounts, credentials or network."""
    import re
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-f]{64}', image) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', name):
        raise ValueError('pinned image and safe name required')
    return ['docker','run','--rm','--name',name,'--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--user','65534:65534','--pids-limit','64','--memory','512m','--cpus','1','--tmpfs','/tmp:rw,noexec,nosuid,size=64m','--entrypoint','goose',image,'--version']
