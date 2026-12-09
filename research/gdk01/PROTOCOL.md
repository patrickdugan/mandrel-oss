# GDK-01: persistent agent coordination pilot

Registered before live inference. Starting port: `7537f9faf5616afd5e27b8175c5b0c2747c9bfcb`.
This is a synthetic, configuration-maintenance pilot, not a general software-engineering benchmark.

## Design

32 deterministic tickets, four variants each across routing, timeout, feature,
grant, retention, version, alias and rollout maintenance. Every trial has two
phases. Phase 1 supplies an approved decision; the agent captures it without editing
the repository. Phase 2 requests its implementation using the ticket ID.
The exact final JSON semantics, unchanged README, and allowed file inventory
are checked by a controller outside the agent's workspace. The task generator
is public for reproduction; prevent agents from reading the controller or source
during trials. Do not describe this pilot as a held-out secret benchmark.

| Arm | Available machinery |
| --- | --- |
| A | Native Goose, normal session history and allowed scratch notes |
| B | Same Goose plus Mandrel memory tools, with normal history and notes |
| C | B plus Mandrel planner, worker and critic coordination |
| D | C with forced process termination after phase 1 and recovery from durable state |

Same model revision, provider, decoding settings, task packets, per-trial cap of
16,000 total inference tokens, and tools/scratch permissions except treatment
tools. Include planner/critic/model retries and memory-related generation in the
cap. Account for input and output tokens from provider telemetry, including
cached input tokens. Enforce the cap in the harness; a missing count is unknown,
not free. Do not silently switch models. Run a fresh isolated workspace per
ticket and arm. Use a seeded permutation of arm order per ticket, record it,
and keep native session history for A-C across the phase boundary.
For D, kill the agent process tree only after a controller-recorded durable
phase-1 checkpoint; keep the normal durable storage, discard volatile state,
resume as a fresh process and capture evidence. Record failures to resume. D
versus C measures the cost of interruption in the full stack; it does not identify
a Mandrel-specific recovery benefit. A matched interrupted vanilla arm would be
needed for that separate claim.

## Controller use

Node 22; no dependencies for the fixture runner.

```sh
node research/gdk01/gym.mjs self-test
node research/gdk01/gym.mjs list
node research/gdk01/gym.mjs prepare routing-1 /tmp/gdk01-example
# Initialize a disposable git repo inside workspace if needed.
# Give the agent only workspace, an isolated scratch location and the phase prompt.
# Keep the controller and the benchmark repository outside its sandbox.
node research/gdk01/gym.mjs verify routing-1 /tmp/gdk01-example/workspace
node research/gdk01/gym.mjs grade /path/to/receipts.json
```

The initial verify is supposed to fail before the approved edit. The verifier
does not execute agent code. Stop the agent before reading files; the verifier
ignores a real .git directory, so an independent audit must cover git metadata,
external writes, provider access, tool logs, scratch and process boundaries.
A local directory is not a sandbox. Use a restricted throwaway environment
with only the approved provider and staging Mandrel network destinations.
Never put credentials in prompts, receipts, or git. A and B must use comparable
native session behavior; C and D use the real loop or explicitly record any
adapter difference. Keep all transcripts private if they contain credentials;
publish scrubbed evidence and hashes.

## Live prerequisites (all mandatory)

1. Run the repository's canonical OSS gate; preserve exit code and stage details.
2. Start disposable migrated Mandrel/Postgres and configure Goose with a fixed
   provider/model. Check the actual CLI version and model, invocation modes,
   per-role token reporting and hard token cap enforcement.
3. Demonstrate actual Goose MCP reads and writes. Test a missing bearer, a bad
   bearer, a missing actor on a write, successful authenticated attributed
   writes, and deliberate conflicting project arguments on a bound connection.
   Use two disposable projects with distinct synthetic canary data. Verify
   cross-project reads/writes and shared ambient-state access are refused or
   absent by independent server evidence. A successful curl request alone does
   not establish that Goose attaches headers. Test Goose directly. The port's
   loop board client has explicit bearer/actor/project headers; direct extension
   header interpolation and binding need separate evidence.
4. Confirm no destructive or remote publishing tools are available to trial
   agents and that project/actor attribution is audited. No real repositories
   or production Mandrel projects are allowed in these trials.

If any prerequisite is absent, record it and stop live evaluation. A failed
security gate is a blocker rather than an invitation to weaken it.

## Receipt contract

An array of 128 entries, exactly one per task/arm. Include the following fields.
Evidence strings reference controller-owned immutable trace, acceptance, and
audit records (e.g. SHA-256 plus artifact path). The scorer validates their
presence and pairing; it cannot authenticate external evidence by itself.

```json
{
  "task": "routing-1",
  "arm": "A",
  "provider": "actual-provider",
  "modelRevision": "actual-pinned-revision",
  "tokenCap": 16000,
  "tokens": 1200,
  "accepted": false,
  "acceptanceEvidence": "controller acceptance receipt",
  "traceEvidence": "controller trace receipt",
  "audit": "clean",
  "auditEvidence": "independent isolation receipt",
  "auth": null,
  "interruption": "none",
  "checkpointEvidence": null,
  "resumed": null
}
```

For B-D auth is true/false/null, based on live attributed access evidence.
Audit is clean, violation or unknown; clean requires reviewed traces and
independent server/workspace checks. For D use interruption=forced, record a
checkpointEvidence reference and resumed=true/false. For A-C resumed=null.
A failed acceptance remains false even if the agent claims success.
Failures stay in the denominator. Missing telemetry or evidence blocks the
pilot. Record attempt costs, wall time, repeated operations and retrieval errors
in the trace; they are secondary diagnostics. Grade from the controller.

## Advancement

Primary contrast C minus A, paired across 32 tickets. Advance to a separately
registered fresh task set only with at least +10 percentage points (at least
four net paired wins), complete receipts, no over-cap trials, and zero known
or unresolved project/authorization violations. B minus A and D minus C
are secondary; report paired wins/losses/ties and per-family effects.
All four variants in each family share structure, so no independence claim
or generalization beyond this bounded pilot. A failed primary contrast retires
this coordination contrast at this budget. First repair any evidence, auth,
isolation or cap blocker. No post-hoc model selection or threshold adjustment.
