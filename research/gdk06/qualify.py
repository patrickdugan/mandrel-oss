"""Run four isolated, inference-backed Goose checkpoint/replacement trials."""

import hashlib
import http.client
import json
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from bridge import Attempt, FlatClaims
from coordinator import CAP, Coordinator, digest
from broker import LocalModel, MODEL, worker_broker
from runtime import GooseRuntime


GOOSE_IMAGE = 'mandrel-gdk06-goose:1.62.0'
HEAD = '1' * 40


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def socket_status(path, bearer, route):
    """Independent probe of the worker-facing credential and route boundary."""
    connection = http.client.HTTPConnection('localhost', timeout=5)
    with closing(connection):
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(5)
        connection.sock.connect(str(path))
        connection.request('POST', route, headers={'Authorization': 'Bearer ' + bearer})
        response = connection.getresponse()
        response.read()
        return response.status


def candidate(trace):
    """Read assistant text from Goose's documented stream-json output."""
    parts = []
    for line in trace.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get('type') != 'message':
            continue
        message = event.get('message', {})
        if message.get('role') == 'assistant':
            parts.extend(item['text'] for item in message.get('content', []) if item.get('type') == 'text')
    text = ''.join(parts).strip()
    if text.startswith('```json') and text.endswith('```'):
        text = text[7:-3].strip()
    value = json.loads(text)
    require(isinstance(value, dict), 'candidate is not a JSON object')
    return value


def verified_checkpoint(database, scope, artifact, proof):
    """Use a second, read-only SQL connection to verify bytes before termination."""
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        state, = db.execute('SELECT state FROM task WHERE project=? AND task=?', scope).fetchone()
        checkpoint = json.loads(state)['checkpoint']
        for field, expected in (('artifact', artifact), ('evidence', proof)):
            key = checkpoint[field]
            actual, = db.execute(
                'SELECT data FROM blob WHERE project=? AND task=? AND hash=?', (*scope, key),
            ).fetchone()
            require(actual == expected and digest(actual) == key, 'checkpoint readback mismatch')
    return checkpoint


def deliver(runtime, worker, attempt, prompt, report, label, run):
    try:
        attempt.heartbeat()
        evidence = runtime.deliver(worker, prompt=prompt, model=MODEL, token=run[0], timeout=65)
    except BaseException:
        (report / f'{label}.meter.private.json').write_bytes(encode(run[1]))
        raise
    (report / f'{label}.goose.private.log').write_text(evidence.stdout)
    (report / f'{label}.stderr.private.log').write_text(evidence.stderr)
    (report / f'{label}.meter.private.json').write_bytes(encode(run[1]))
    require(evidence.exit_code == 0, 'Goose delivery failed')
    require(run[1] and all('failure' not in call for call in run[1]), 'unverified model usage')
    require(not attempt.c.inspect(attempt.scope)['blocked'], 'attempt budget quarantined')
    usage = {key: sum(call[key] for call in run[1]) for key in ('prompt', 'completion', 'reserved')}
    return candidate(evidence.stdout), {**usage, 'calls': len(run[1])}


def qualify_trial(index, allocation, database, model, socket_path, report):
    """Trusted controller owns every review, receipt write and lease transition."""
    scope = (allocation['project'], allocation['tasks'][index - 1])
    coordinator = Coordinator(database)
    coordinator.create(scope, HEAD)

    def claim(role, owner):
        actor = f'gdk06-{index}-{role}'
        remote = FlatClaims(allocation['base'], allocation['bearer'], *scope, actor, actor, ttl=90)
        return Attempt(owner, remote, actor)

    threshold = str(10 + index)
    measurement = str(13 + index)
    hypothesis = f'hypothesis-{index}'
    initial_prompt = (
        'Prepare a checkpoint for this synthetic research task. Read the source record.\n'
        'Approved threshold: ' + threshold + '\n'
        'Observed value: ' + measurement + '\n'
        'Previously refuted hypothesis ID: ' + hypothesis + '\n'
        'Return one JSON object with three string values. Copy the approved threshold into '
        '"threshold". Copy the previously refuted hypothesis ID into "refuted". '
        'For "decision", write "retain" if the observed value meets or exceeds the threshold, '
        'otherwise write "discard". /no_think'
    )
    expected = {'threshold': threshold, 'decision': 'retain', 'refuted': hypothesis}
    first = claim('initial', coordinator)
    worker = None
    try:
        with worker_broker(first, model, socket_path) as broker:
            runtime = GooseRuntime(GOOSE_IMAGE, socket_path)
            worker = runtime.create()
            first_isolation = runtime.isolation(worker)
            first_bearer = broker[0]
            require(socket_status(socket_path, 'invalid', '/v1/chat/completions') == 401
                    and socket_status(socket_path, first_bearer, '/publish') == 404,
                    'broker admitted an unauthorized credential or route')
            value, first_usage = deliver(
                runtime, worker, first, initial_prompt, report, f'{index}-initial', broker,
            )
            require(value == expected, 'initial checkpoint failed independent acceptance')
            artifact = encode(value)
            proof = encode({'measurement': measurement, 'verification': 'integer comparison'})
            checkpoint_id = coordinator.submit(scope, first.token, HEAD, artifact)
            coordinator.review(scope, first.token, checkpoint_id, '2' * 40, proof)
            coordinator.refute(scope, first.token, value['refuted'].encode(), proof)
            require(first.record(proof) == digest(proof), 'Mandrel receipt failed')
            checkpoint = verified_checkpoint(database, scope, artifact, proof)
            first_termination = runtime.terminate(worker)
            require(first_termination.killed and first_termination.removed and not first_termination.running,
                    'first worker termination was not confirmed')
    finally:
        try:
            if worker is not None:
                runtime.terminate(worker)
        finally:
            first.close()

    reopened = Coordinator(database)
    replacement = claim('replacement', reopened)
    next_worker = None
    try:
        recovered = reopened.recovery(scope, replacement.token)
        expected_remaining = CAP - first_usage['prompt'] - first_usage['completion']
        require(recovered['artifact'] == artifact and recovered['evidence'] == proof
                and recovered['checkpoint'] == checkpoint and recovered['epoch'] == 2
                and recovered['remaining'] == expected_remaining and recovered['head'] == HEAD
                and recovered['refuted'] == [{'hypothesis': value['refuted'].encode(), 'evidence': proof}],
                'durable recovery differs from acknowledged checkpoint')
        packet = {
            'checkpoint': json.loads(recovered['artifact']),
            'acceptedHead': recovered['head'],
            'remaining': recovered['remaining'],
            'refutations': [entry['hypothesis'].decode() for entry in recovered['refuted']],
        }
        replacement_prompt = (
            'You are the replacement researcher. Use this verified recovery record: '
            + encode(packet).decode() + '. Return only a JSON object with string values named '
            '"threshold", "decision", "refuted", "remaining", "new_result". Copy the threshold '
            'and decision from the checkpoint, the single refuted hypothesis from refutations, '
            'and the remaining budget digits as a string. For new_result use "equal" if the new '
            'observation ' + threshold + ' equals the threshold, otherwise "different". /no_think'
        )
        with worker_broker(replacement, model, socket_path) as broker:
            next_worker = runtime.replace(worker)
            require(next_worker.id != worker.id, 'replacement reused the initial container')
            next_isolation = runtime.isolation(next_worker)
            require(socket_status(socket_path, first_bearer, '/v1/chat/completions') == 401,
                    'replacement broker accepted a stale credential')
            actual, recovery_usage = deliver(
                runtime, next_worker, replacement, replacement_prompt, report, f'{index}-replacement', broker,
            )
            require(actual == {**expected, 'remaining': str(expected_remaining), 'new_result': 'equal'},
                    'replacement failed independent recovery acceptance')
            marker = replacement.record(encode(actual))
            termination = runtime.terminate(next_worker)
            require(termination.killed and termination.removed and not termination.running,
                    'replacement termination was not confirmed')
        state = reopened.inspect(scope)
        require(not state['outbox'] and not state['accepted'] and state['head'] == HEAD
                and all(call['actual'] is not None for call in state['calls'].values())
                and reopened.cost(state) <= CAP, 'budget or publication invariant failed')
        return {
            'trial': index, 'accepted': True, 'remainingAtRecovery': expected_remaining,
            'checkpointDigest': checkpoint_id, 'mandrelReceiptDigest': marker,
            'initialUsage': first_usage, 'replacementUsage': recovery_usage,
            'initialIsolation': first_isolation, 'replacementIsolation': next_isolation,
            'wrongCredentialDenied': True, 'staleCredentialDenied': True, 'publicationRouteAbsent': True,
            'distinctSandbox': True, 'initialContainerExit': first_termination.exit_code,
            'replacementContainerExit': termination.exit_code, 'totalTokens': reopened.cost(state),
            'initialTraceDigest': hashlib.sha256((report / f'{index}-initial.goose.private.log').read_bytes()).hexdigest(),
            'replacementTraceDigest': hashlib.sha256((report / f'{index}-replacement.goose.private.log').read_bytes()).hexdigest(),
        }
    finally:
        try:
            if next_worker is not None:
                runtime.terminate(next_worker)
        finally:
            replacement.close()


def main():
    allocation = json.load(sys.stdin)
    report = Path(allocation['report']).resolve()
    model = LocalModel(allocation['modelBase'])
    database = report / 'coordinator.private.sqlite'
    socket_path = report / 'inference.sock'
    receipts = []
    for index in range(1, 5):
        try:
            receipts.append(qualify_trial(index, allocation, database, model, socket_path, report))
        except Exception as exc:
            receipts.append({'trial': index, 'accepted': False, 'failureType': type(exc).__name__})
            print(json.dumps(receipts), flush=True)
            raise
    print(json.dumps(receipts), flush=True)


if __name__ == '__main__':
    main()
