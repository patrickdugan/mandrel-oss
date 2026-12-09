# GDK-02: disposable cloud workers

Baseline: `2e97ca03d072c52490a7b4607da2f3045252d2fe`. GDK-01 remains a separate prerequisite for live inference.
This bundle contains a pure executable reference model, not a deployed security boundary.

## Investigation

The existing Board interface exposes claim, renew, release and claim-bound update.
The tick loop moves expired claims back to ready. The worker renew timer ignores
rejected renewals and exceptions; the final update outcome is not checked before
returning a built result. Its worktree and candidate branch live in a local clone.
Those paths need explicit fencing and a durable checkpoint store before running
workers on disposable machines. Do not replace the existing production loop
until the new contract has been exercised against the real server.

## Cloud topology and trust

A trusted coordinator runs outside disposable worker sandboxes. It authenticates
workers via a service it controls, resolves project and task scope itself, and
holds the publishing credential. Workers get restricted, expiring access to
their own task and scratch workspace. They submit candidate artifacts only.
Never let a worker push to a shared research branch or write trusted evidence
directly. A project header and actor label alone are not proof of authorization.

The coordinator authenticates the caller, uses its own monotonic clock, checks
the actual server claim and validates immutable artifact bytes and independent
test receipts before building trusted events. A candidate checkpoint records
its parent, artifact digest, evidence digest and producing epoch. Checkpoint
bytes must be durably stored and independently fetched before acknowledgment.
A replacement worker receives the verified checkpoint, prior refutations,
remaining inference budget and latest accepted head.

Use an atomic transactional compare-and-swap on project/task/epoch and current
head for state updates. Serialize or fence publishing through a coordinator-owned
outbox and reconcile remote GitHub state after ambiguous network outcomes.
The pure reference transition does not implement transactional storage, an
outbox, remote Git operations, clock monotonicity, authenticated identity,
artifact verification, provider metering or transport. Its verified flag is
trusted input from the controller, never a field accepted from a worker.
Its token charge is an abstract ledger update; live metering must reserve
budget before calls and account for in-flight calls even after lease loss.
The epoch is an abstract fencing generation, not an assumption about the
shape of Mandrel's actual claim identifier. Map it to the real claim contract.

## Portable runtime adapter contract

Implement adapter operations only against documented runtime capabilities:
spawn isolated worker, deliver scoped prompt, retrieve trace and candidate
artifact, terminate execution, confirm termination, and replace worker in a
fresh sandbox. A separate controller handles claim, renew, checkpoint,
verification and publication. Renewal refusal or uncertainty stops further
dispatch and quarantines the worker's outputs. Late candidate submission is
rejected after the claim expires. Use a new worker identity and claim for
replacement. Never reuse a previous worker's publish authority.

For Luna, first demonstrate that subagent lifecycle, isolation, scoped tool
access and externally metered inference are available. If unavailable, use
a documented Goose subprocess adapter inside disposable containers and report
that runtime explicitly. Do not invent Luna APIs.

## Live experiment registration

Use the same 32 GDK-01 tickets and model revision in four paired arms:
native persistent session with no kill; native persistent session with kill;
Mandrel coordination with no kill; Mandrel coordination with kill.
Give native arms equivalent durable scratch and transcript storage. Forced
termination occurs after the first independently acknowledged checkpoint.
Record attempted process termination and confirm a different sandbox identity
on resumption. Preserve failed recoveries. Match the total per-ticket budget
of 16,000 inference tokens, including recovery, planning and verification.
Measure paired completion, recovery token cost, repeated refuted hypotheses,
checkpoint age, duplicate accepted publication and isolation failures.

Add a separate fault-injection run (32 deterministic schedules) for stale
claim, lost renewal, conflicting scope, duplicate publication, invalid parent,
missing artifact, interrupted publication, and expired lease. These faults
must be exercised against actual server/storage/coordinator boundaries.
The reference model scenarios are synthetic and are not live fault receipts.

Primary contrast: interrupted Mandrel minus interrupted native on independent
task acceptance; require at least four net paired wins among 32, all receipts
present, zero budget breaches and zero scope/fencing/publication violations.
Report uninterrupted comparisons and interruption penalties separately.
If native and Mandrel both recover every task, report the ceiling and
compare measured recovery cost as a secondary diagnostic; register a harder
fresh task set before claiming a completion advantage.

## Execution

Run:
```sh
node research/gdk02/replay.mjs
bash scripts/test/gdk02.test.sh
bash scripts/oss-gate.sh
```

Before live trials, verify the real Mandrel contract with discover/explain,
use a disposable migrated database, and reproduce GDK-01 authorization
prerequisites. No live agent runs or production publishing from this bundle.
