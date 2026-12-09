# GDK-03: durable coordinator pilot

Baseline: `fa3f17f24d916ca5eb2fea17ecd4d2bdd1bbcf13`.

Run from repository root:

```sh
(cd research/gdk03 && PYTHONWARNINGS=error::ResourceWarning python3 -m unittest -v test_coordinator)
```

Python standard library and Git only. The pilot uses SQLite WAL and FULL
synchronous commits, scoped content-addressed bytes, a persisted clock
watermark, expiring random worker capabilities and a transactional publication
outbox. Run on trusted local storage in a private directory. Do not share the
database or its WAL with workers. The controller holds the local Git CAS adapter
and alone creates claims, records verified reviews, reserves/settles inference
budget and enqueues publication. The loopback HTTP transport exposes only
recovery and candidate submission. Blob fields in responses are base64.
A worker cannot call review, settle or publish through the HTTP interface.
A candidate is limited to one distinct blob per claim and each blob to 1 MiB.

An approved checkpoint is available to the next lease, including exact artifact,
review evidence, refuted hypothesis bytes and negative evidence. Unknown
in-flight model calls retain their full reservation. Publication is blocked
until all calls are settled. A provider overrun quarantines the task and keeps
the measured actual cost. A durable intent revokes the worker lease before the
controller attempts a compare-and-swap. If a reply is lost, read the actual
branch; reconcile an already-observed target exactly once and quarantine a
foreign head. The adapter requires a bare local repository and a single-parent
target commit; review must separately check the artifact-to-commit binding.
The controller must exclusively control the branch and the remote adapter must
be configured for the correct scope. This is a reference single-host service,
not an exactly-once guarantee for arbitrary external systems.

The trusted Python interface is executable, and a controller can call
worker_server(coordinator) and serve_forever() to serve disposable local
clients. Never expose that development HTTP listener to the internet.
There is no TLS, rate limiter, service supervision, remote cloud identity,
independent evidence verifier, backup strategy, storage quota across leases,
Mandrel Board adapter or live provider broker. The Python API is trusted
and must not be callable directly by workers. The write lock spans remote
reconciliation, trading concurrency for simplicity. SQLite is a single-host
pilot choice, not a migration of Mandrel PostgreSQL. For distributed operation
use actual Mandrel claims and a durable transactional store; enforce worker
termination and broker all provider calls before claiming a hard token cap.

The Goose container helper only constructs a pinned-image offline CLI version
smoke command. It has not been launched and does not implement a model-enabled
worker, container lifecycle, or safe provider-network configuration. Docker and
Goose were unavailable in the test environment. Luna subagent integration is
still gated on documented lifecycle and scoped tool access. Do not invent
runtime APIs. No live agents or cloud termination tests have run.

The test suite exercises real local SQLite, HTTP and bare Git, plus a simulated
lost publication response after a real local CAS. Reopening the database tests
restart state, not an abrupt OS or power failure. The 32 claim attempts are
concurrent threads. No full canonical OSS gate was run. A previous port gate
failure remains unresolved. Register a separate real Mandrel integration
before promoting this pilot to production.
