"""Private stdin/stdout bridge from the live Vitest harness to GDK-04."""
import json
import sys
from bridge import FlatClaims
from coordinator import Refused


def execute(p):
    adapter = FlatClaims(p['base'], p['bearer'], p['project'], p['task'], p['actor'], p['connection'])
    op = p['op']
    try:
        if op == 'claim':
            return {'ok': True, 'claim': adapter.claim()}
        if op == 'renew':
            return {'ok': True, 'claim': adapter.renew(p['claim'])}
        if op == 'record':
            return {'ok': True, 'digest': adapter.receipt(p['claim'], p['evidence'].encode('utf8'))}
        if op == 'release':
            adapter.release(p['claim'])
            return {'ok': True}
        raise ValueError('unknown probe operation')
    except Refused:
        return {'ok': False}


if __name__ == '__main__':
    try:
        print(json.dumps(execute(json.load(sys.stdin))))
    except Exception:
        # Credentials and claim IDs must not appear in exception output.
        print('{"error":"probe execution failed"}')
        sys.exit(2)
