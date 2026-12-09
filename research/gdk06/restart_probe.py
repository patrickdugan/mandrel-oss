"""Qualify a GDK-03 checkpoint across a coordinator process SIGKILL."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing

from coordinator import Coordinator, Refused

SCOPE = ('restart-project', 'restart-task')
HEAD = 'a' * 40
TARGET = 'b' * 40
ARTIFACT = b'{"approvedDecision":"preserve the control group","observed":15}'
EVIDENCE = b'independently checked control fixture'
HYPOTHESIS = b'control group has fewer than 15 records'
REFUTATION = b'enumeration counted exactly 15 control records'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def seed(path, capability_fd):
    coordinator = Coordinator(path, clock=lambda: 100)
    coordinator.create(SCOPE, HEAD)
    lease, epoch = coordinator.claim(SCOPE, 'initial', 10)
    require(epoch == 1, 'initial epoch')
    artifact = coordinator.submit(SCOPE, lease, HEAD, ARTIFACT)
    coordinator.review(SCOPE, lease, artifact, TARGET, EVIDENCE)
    coordinator.refute(SCOPE, lease, HYPOTHESIS, REFUTATION)
    coordinator.reserve(SCOPE, lease, 'settled', 1_000)
    coordinator.settle(SCOPE, 'settled', 700)
    coordinator.reserve(SCOPE, lease, 'pending', 300)
    with os.fdopen(capability_fd, 'w', encoding='ascii') as capability:
        capability.write(lease + '\n')
    signal.pause()


def verify_storage(path):
    with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as db:
        state_json, = db.execute(
            'SELECT state FROM task WHERE project=? AND task=?', SCOPE
        ).fetchone()
        state = json.loads(state_json)
        checkpoint = state['checkpoint']
        artifact = hashlib.sha256(ARTIFACT).hexdigest()
        evidence = hashlib.sha256(EVIDENCE).hexdigest()
        hypothesis = hashlib.sha256(HYPOTHESIS).hexdigest()
        refutation = hashlib.sha256(REFUTATION).hexdigest()
        require(checkpoint == {
            'artifact': artifact, 'evidence': evidence, 'epoch': 1,
            'parent': HEAD, 'target': TARGET
        }, 'checkpoint metadata')
        require(state['refuted'] == {hypothesis: refutation}, 'refuted map')
        require(state['calls'] == {
            'settled': {'actual': 700, 'epoch': 1, 'reserved': 1_000},
            'pending': {'actual': None, 'epoch': 1, 'reserved': 300}
        }, 'budget ledger')
        rows = db.execute(
            'SELECT hash,data FROM blob WHERE project=? AND task=?', SCOPE
        )
        require(dict(rows) == {
            artifact: ARTIFACT, evidence: EVIDENCE, hypothesis: HYPOTHESIS,
            refutation: REFUTATION
        }, 'durable bytes')
        return artifact


def recover(path):
    coordinator = Coordinator(path, clock=lambda: 110)
    replacement, epoch = coordinator.claim(SCOPE, 'replacement', 10)
    old_lease = sys.stdin.readline().strip()
    try:
        coordinator.submit(SCOPE, old_lease, HEAD, b'stale')
    except Refused:
        pass
    else:
        raise RuntimeError('stale submission accepted')
    packet = coordinator.recovery(SCOPE, replacement)
    require(epoch == 2 and packet['epoch'] == 2, 'replacement epoch')
    require(packet['head'] == HEAD, 'recovered accepted head')
    require(packet['artifact'] == ARTIFACT, 'recovered artifact and decision')
    require(packet['evidence'] == EVIDENCE, 'recovered checkpoint evidence')
    require(packet['refuted'] == [
        {'hypothesis': HYPOTHESIS, 'evidence': REFUTATION}
    ], 'recovered refutation and negative evidence')
    require(packet['remaining'] == 15_000, 'recovered remaining budget')
    print(json.dumps({
        'pid': os.getpid(),
        'replacement_epoch': epoch,
        'remaining_tokens': packet['remaining'],
        'stale_submission_denied': True,
        'decision_recovered': True,
        'refutation_recovered': True,
    }))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--child', choices=('seed', 'recover'))
    parser.add_argument('--database', type=Path)
    parser.add_argument('--capability-fd', type=int)
    options = parser.parse_args()
    if options.child == 'seed':
        if options.database is None or options.capability_fd is None or options.capability_fd < 3:
            parser.error('seed requires a database and a private capability descriptor')
        seed(options.database, options.capability_fd)
    elif options.child == 'recover':
        if options.database is None or options.capability_fd is not None:
            parser.error('recover requires a database')
        recover(options.database)
    else:
        if options.database is not None or options.capability_fd is not None:
            parser.error('child options require a child mode')
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch, 'coordinator.sqlite')
            prefix = [sys.executable, __file__, '--database', str(path)]
            read_fd, write_fd = os.pipe()
            with (
                os.fdopen(read_fd, 'r', encoding='ascii') as capability,
                os.fdopen(write_fd, 'w', encoding='ascii') as child_capability,
                subprocess.Popen(
                    prefix + ['--child', 'seed', '--capability-fd', str(write_fd)],
                    pass_fds=(write_fd,),
                ) as first,
            ):
                child_capability.close()
                try:
                    readable, _, _ = select.select([capability], [], [], 10)
                    require(readable, 'first coordinator checkpoint timed out')
                    old_lease = capability.readline()
                    require(len(old_lease.strip()) == 64, 'first coordinator did not checkpoint')
                    artifact = verify_storage(path)
                finally:
                    first.kill()
                    first.wait(timeout=10)
            require(first.returncode == -signal.SIGKILL, 'termination was not SIGKILL')
            require(verify_storage(path) == artifact, 'checkpoint changed after termination')
            second = subprocess.run(
                prefix + ['--child', 'recover'], input=old_lease, text=True, stdout=subprocess.PIPE,
                check=True, timeout=10
            )
            result = json.loads(second.stdout)
            require(result.pop('pid') != first.pid, 'coordinator process was not replaced')
            print(json.dumps({
                **result,
                'first_coordinator_exit': first.returncode,
                'lease_expiry': 'controlled-clock',
                'fresh_coordinator': True,
                'checkpoint_read_before_and_after_kill': True,
                'checkpoint_sha256': artifact,
                'scope': 'gdk03-local-sqlite',
            }, sort_keys=True))


if __name__ == '__main__':
    main()
