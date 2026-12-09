# GDK-04: Mandrel claim adapter and bounded worker supervision

Baseline: `2dbbe3fb700fc33fb1f760f5211b36b146e9f85c`. GDK-03 supplies the durable local coordinator.
This pilot adds an executable adapter for the repository's existing flat
HTTP tool surface, grounded in AGENTS.md, opRegistry.ts, claimConfig.ts,
tasks.routes.ts and the HTTP envelope contract tests. A real Mandrel
deployment has yet to be tested.

## Replay

```sh
bash scripts/test/gdk04.test.sh
```

Python standard library, POSIX subprocesses, SQLite and loopback HTTP.
The 14 integration tests use a contract stub for Mandrel and callbacks
for provider replies. The stub validates headers, scoped arguments, and
claim token propagation. The operating-system child processes are real
trusted Python fixtures. No cloud worker or model inference was run.

## Controller contract

Use a disposable local server with MANDREL_TASK_CLAIM_ENABLED=true;
the feature defaults off. Claim leases default to 60 seconds here,
the upstream default minimum. Supply full UUIDs for scope, a controller
bearer and stable connection and actor headers. The adapter refuses
non-loopback URLs, redirects, ambient proxies, negative envelopes,
incorrect claim tokens and insufficient remaining lease time. The
remote claim comes first; local claim conflict triggers remote release.
An uncertain acquisition may leave a remote lease held until expiry.
No force operations or automatic retries.

A trusted controller can instantiate FlatClaims and Attempt with an
existing GDK-03 Coordinator and task scope. Only controller code calls
these methods. The fixture watch renews both leases and kills and reaps
the trusted child on a detected refusal or deadline. It is synchronous;
it does not run concurrently with a blocking provider call. The process
group is a fixture mechanism, not isolation from malicious descendants.
The child environment is minimized, but filesystem/network access is not
sandboxed. Use no untrusted code in this pilot.

Invoke accepts a trusted provider callback that receives the maximum
reservation and returns a result and measured total tokens. It reserves
before calling, settles known usage even after lease loss, and performs
another remote/local renewal before returning the answer. An uncertain
request retains its full reservation across replacement; overrun
quarantines the local task. This is accounting and admission control:
the provider must separately enforce the cap, including input, output
and cached tokens, and supply authoritative usage. A blocking provider
can outlive a lease. A production broker needs bounded request deadlines,
independent supervision, cancellation and provider-side metering.
No real provider adapter is included.

Record sends only a reviewed receipt digest under a fixed task metadata
key, using the server claim. The returned task must carry the digest.
The response must not indicate disabled fencing. This is no guarantee
of atomic cross-store publication; a server that disables fencing
between renewal and update could already have written. Do not use
against production tasks. GDK-04 makes no Git ref updates. No
distributed transaction binds the remote claim to local SQLite.
The controller must be single and trusted, with exclusive ownership
of the local state, and must preserve reviewed evidence bytes externally.

## Required live gate

1. Provision a disposable database using scripts/provision-test-db.sh.
   Run existing taskAtomicClaim contract and stress tests with claims
   enabled. Preserve independent SQL audit evidence.
2. Start a staging server with bearer/actor enforcement and confirm
   discover/explain contracts. Use new disposable project/task UUIDs
   and synthetic receipts. Never print the bearer or server claim token.
3. Instantiate the adapter against loopback, claim, renew, record and
   release. Verify project ownership and receipt persistence by separate
   server/database reads. Race independent claimants, then exercise
   expiration, replacement, stale update refusal, cross-project denial,
   disabled fencing and ambiguous transport. An unexpected accepted
   write is a blocker even if the client detects it after the fact.
4. Replace the trusted fixture with a documented isolated worker
   runtime. Use a provider broker with hard budgets, a supervisor
   independent of inference, and verified container termination.
5. Only then execute registered GDK-01/02 model comparisons. Luna
   lifecycle and MCP access still need documentation and actual trials.

The canonical OSS gate remains unverified. Direct git transport from
the local test environment failed DNS resolution; the GitHub connector
is the publication path. PostgreSQL, Docker and Goose were unavailable.
No claim of live Mandrel fencing or production readiness.
