# GDK-05/06 cloud qualification report

The checkout and draft PR started at
`fb2e6c0531ee9cea8a0ac88a1c3999a29468618b` on `port/goose-gdk`.
The selected Codex Cloud host used Node 22.23.5, Python 3.12.14, rootless
Docker 29.9.2, PostgreSQL 17.12 with pgvector, and Goose 1.62.0. The
PostgreSQL container was loopback-only. The repository's provisioner created,
migrated and dropped uniquely owned disposable databases. The local model
was Qwen3 0.6B Q4_K_M on pinned llama.cpp CPU inference. No paid provider,
cloud service provisioning or production deployment was used.

## Infrastructure and coordination

| Claim | Observation |
| --- | --- |
| Internal references | The canonical reference stage found zero banned references at all six published PR commits. The historical failure did not reproduce. The original failure output was absent from the checkout. The scanner rules and exceptions were preserved. |
| Actor enforcement | The first PostgreSQL-backed attempt showed HTTP 200 and a changed task version for an authenticated actorless update with enforcement enabled. The fix requires an actor on inbound claim, renewal, release and update operations under that switch. The repeat refused actorless writes and left the row unchanged. |
| Competing claimants | Eight actual Python adapter processes made project-bound HTTP calls. The database identified one winner and seven rejections. |
| Persistence and fencing | Authenticated project-bound receipt writes persisted. A replacement claim followed controlled SQL expiry. The stale claimant's renew, update and release were denied. Claim tokens were absent from ordinary task reads. Direct SQL audit records identified both owners. |
| Stress | The upstream tests exercised a synchronized multiprocess race, actual wall-clock expiry, worker death and stale claim fencing. The first stress run encountered orphaned zombies in the execution environment. Running the same tests under a Linux subreaper resolved the process-disappearance check without changing the stress assertions. |
| Coordinator restart | A process SIGKILL and fresh controller recovered exact checkpoint bytes, prior decisions, refutations and remaining budget. Independent read-only SQLite checks bracketed the kill. This result covers GDK-03 single-host storage with controlled lease expiry. |

[GDK-05 live receipts](../gdk05/receipts) · [Restart receipt](receipts/coordinator-restart.json)

## Goose replacement results

Four complete replacement cycles passed using eight isolated Goose containers
and eight measured model calls. Each initial checkpoint passed independent
read-only SQLite verification before the worker container was killed. Each
replacement recovered the approved threshold, accepted decision, refutation
and 15,474 remaining tokens. PostgreSQL independently confirmed the receipt
digest, two claim wins and two releases for every task. Each container was
confirmed stopped and removed. The network, user, filesystem and mount checks
passed, and wrong and stale inference credentials were denied.

| Trial | Initial tokens | Recovery tokens | Total tokens |
| --- | ---: | ---: | ---: |
| 1 | 526 | 616 | 1,142 |
| 2 | 526 | 616 | 1,142 |
| 3 | 526 | 623 | 1,149 |
| 4 | 526 | 616 | 1,142 |

The headless Goose command returned before each container kill. The worker
supervisor was still running. The command therefore measures replacement at
a verified step boundary. One earlier model run returned the wrong refutation
and the controller rejected the candidate. The smoke prompt was revised to
capture a previously reviewed refutation from a source record. Earlier
attempts and their metering remain in the failure receipt.

[Cycle receipts](receipts/goose-cycles.json) · [Failure receipts](receipts/goose-failures.json) · [Environment and source receipt](receipts/qualification.json)

## Portability and scientific evaluation

The Goose adapter supports worker creation, scoped task delivery, evidence
retrieval, termination confirmation and replacement. No documented Luna CLI
or lifecycle tool was present in the selected environment. All of the Luna
adapter's lifecycle operations report blocked.

The registered GDK-02 study uses 32 tasks in four matched arms and measures
the paired difference between interrupted Mandrel and interrupted native
Goose. The study requires verified direct Goose MCP authorization, comparable
durable native session storage and 32 live fault schedules before enrollment.
The four-arm study has no observations. Completion, recovery cost, repeated
work, checkpoint fidelity, violations and the four-net-win threshold remain
unmeasured at benchmark scale.

The next justified compute action is an isolated direct Goose MCP authorization
probe on this local inference stack. Verify header propagation, two-project
read and write isolation, and persistence by server-side audit. Then replay the
registered live fault schedules before enrolling any of the 32 task pairs.
