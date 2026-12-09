/** Opt-in GDK-05: real Mandrel HTTP, real PostgreSQL, actual Python adapter. */
import { afterAll, beforeAll, describe, test, vi } from 'vitest';
import { spawn } from 'node:child_process';
import { randomBytes, randomUUID, createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import type { Server } from 'node:http';
import type { Application } from 'express';
import { db } from '../config/database.js';
import { TASK_CLAIM_CONFIG } from '../config/claimConfig.js';
import { SESSION_CONFIG } from '../config/sessionConfig.js';
import MandrelMcpServer from '../server/MandrelMcpServer.js';

vi.unmock('crypto');
vi.unmock('node:crypto');
vi.mock('../services/embedding.js', async () => {
  const { embedDim } = await import('./helpers/embedGeometry.js');
  return { embeddingService: { generateEmbedding: vi.fn(async () => ({ embedding: new Array(embedDim()).fill(0.01), dimensions: embedDim(), model: 'stub-local' })) } };
});

const enabled = process.env.GDK05_LIVE === '1'; // env-read: via-callers
const probePath = fileURLToPath(new URL('../../../research/gdk05/probe.py', import.meta.url));
const pythonPath = fileURLToPath(new URL('../../../research/gdk04', import.meta.url));
const coordinatorPath = fileURLToPath(new URL('../../../research/gdk03', import.meta.url));
const sha = (value: string) => createHash('sha256').update(value).digest('hex');
const check = (ok: boolean, message: string) => { if (!ok) throw new Error(message); };
type ProbeResult = { ok: boolean; claim?: string; digest?: string };

function runProbe(input: Record<string, unknown>): Promise<ProbeResult> {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', [probePath], {
      env: { PATH: process.env.PATH, PYTHONPATH: `${pythonPath}:${coordinatorPath}`, PYTHONDONTWRITEBYTECODE: '1' },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    let out = '';
    const timer = setTimeout(() => { child.kill('SIGKILL'); reject(new Error('probe timeout')); }, 10000);
    child.stdout.on('data', (chunk: Buffer) => {
      out += chunk.toString();
      if (out.length > 8192) child.kill('SIGKILL');
    });
    child.stderr.resume();
    child.stdin.on('error', () => undefined);
    child.on('error', () => { clearTimeout(timer); reject(new Error('probe launch failed')); });
    child.on('close', (code) => {
      clearTimeout(timer);
      try {
        const value = JSON.parse(out) as ProbeResult;
        if (code !== 0 || typeof value.ok !== 'boolean') throw new Error();
        resolve(value);
      } catch { reject(new Error('probe returned invalid result')); }
    });
    child.stdin.end(JSON.stringify(input));
  });
}

describe.skipIf(!enabled)('GDK-05 live infrastructure gate', () => {
  let server: Server | undefined;
  let base = '';
  let project = '', other = '', task = '', otherTask = '';
  let safe = false;
  const bearer = randomBytes(32).toString('hex');
  const previousClaim = TASK_CLAIM_CONFIG.enabled;
  const previousActor = SESSION_CONFIG.requireActor;
  const checks: string[] = [];
  const pass = (name: string) => { checks.push(name); };
  const probe = (op: string, actor: string, extras: Record<string, unknown> = {}) => runProbe({ base, bearer, project, task, actor, connection: `gdk05-${actor}`, op, ...extras });
  const row = async (id = task) => {
    const r = await db.query('SELECT project_id::text, claim_id::text, claim_actor, claim_expires_at::text, version, metadata FROM tasks WHERE id=$1', [id]);
    check(r.rowCount === 1, 'fixture missing');
    return r.rows[0];
  };
  const raw = async (tool: string, args: Record<string, unknown>, headers: Record<string, string>) => {
    const r = await fetch(`${base}/mcp/tools/${tool}`, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify({ arguments: args }), redirect: 'error', signal: AbortSignal.timeout(5000) });
    return { status: r.status, body: await r.json() };
  };
  beforeAll(async () => {
    const expected = process.env.GDK05_DATABASE; // env-read: via-callers
    const owner = process.env.TEST_DB_OWNER; // env-read: via-callers
    const r = await db.query("SELECT current_database() AS name, shobj_description(oid,'pg_database') AS owner FROM pg_database WHERE datname=current_database()");
    check(Boolean(expected && /^ci_gdk05_[a-f0-9]{20}$/.test(expected) && r.rows[0]?.name === expected && owner && r.rows[0]?.owner === `mandrel-test-db v1 owner=${owner}`), 'refusing database without matching disposable ownership');
    safe = true;
    TASK_CLAIM_CONFIG.enabled = true;
    SESSION_CONFIG.requireActor = true;
    vi.stubEnv('MCP_BRIDGE_AUTH_ENABLED', 'true');
    vi.stubEnv('MCP_AUTH_TOKEN', bearer);
    const name = randomUUID();
    const createProject = async (suffix: string) => (await db.query("INSERT INTO projects (name,description) VALUES ($1,'GDK-05 disposable') RETURNING id", [`gdk05-${name}-${suffix}`])).rows[0].id as string;
    project = await createProject('a'); other = await createProject('b');
    const createTask = async (pid: string) => (await db.query("INSERT INTO tasks (project_id,title,type,priority,status,stage) VALUES ($1,'GDK-05 fixture','general','medium','todo','draft') RETURNING id", [pid])).rows[0].id as string;
    task = await createTask(project); otherTask = await createTask(other);
    const instance = new MandrelMcpServer();
    const app = Reflect.get(Reflect.get(instance, 'healthServer'), 'app') as Application;
    server = await new Promise<Server>((resolve, reject) => {
      const listener = app.listen(0, '127.0.0.1', () => resolve(listener));
      listener.once('error', reject);
    });
    const address = server.address();
    if (!address || typeof address === 'string') throw new Error('listener unavailable');
    base = `http://127.0.0.1:${address.port}`;
  }, 60000);

  test('auth, eight claimants, stale fencing, scoped write, release, independent audit', async () => {
    const headers = { Authorization: `Bearer ${bearer}`, 'X-Mandrel-Project': project, 'X-Connection-ID': 'gdk05-negative', 'X-Actor-ID': 'negative' };
    const explained = {
      claim: ['projectId', 'taskId', 'allowedStatuses', 'leaseSeconds'],
      renew: ['projectId', 'taskId', 'claimId', 'leaseSeconds'],
      release: ['projectId', 'taskId', 'claimId'],
      update: ['projectId', 'taskId', 'claimId', 'metadata'],
    };
    for (const [op, parameters] of Object.entries(explained)) {
      const response = await raw('discover', { action: 'explain', tool: 'task', op }, headers);
      const contract = response.body.result?.structuredContent;
      const properties = contract?.inputSchema?.properties;
      check(response.status === 200 && response.body.success === true && contract?.ok === true &&
        properties?.action?.const === op && parameters.every(parameter => Object.hasOwn(properties, parameter)) &&
        Boolean(contract.outputSchema), `discover/explain missing contract for task.${op}`);
    }
    pass('discover-claim-contracts');
    const actorless = { ...headers, 'X-Actor-ID': '' };
    const args = { projectId: project, taskId: task, metadata: { gdk05Unauthorized: true } };
    const initial = await row();
    const missing = await raw('task_update', args, { ...headers, Authorization: '' });
    const invalid = await raw('task_update', args, { ...headers, Authorization: `Bearer ${randomBytes(32).toString('hex')}` });
    check(missing.status === 401 && invalid.status === 401,
      `incorrect authorization statuses (missing bearer=${missing.status}, invalid bearer=${invalid.status})`);
    for (const [surface, operation] of [
      ['task_update', args],
      ['task', { action: 'update', ...args }],
      ['task_claim', { projectId: project, taskId: task, leaseSeconds: 60 }],
    ] as const) {
      const result = await raw(surface, operation, actorless);
      check(result.status === 403 && result.body.success === false && result.body.result?.isError === true,
        `missing actor not refused by ${surface} (status=${result.status})`);
    }
    check((await row()).version === initial.version, 'unauthorized update changed row'); pass('auth-and-actor');
    const foreign = await row(otherTask);
    const cross = await raw('task_claim', { projectId: other, taskId: otherTask, leaseSeconds: 60 }, headers);
    check(cross.status === 409 && cross.body.success === false && cross.body.result?.isError === true,
      `cross-project claim did not return binding conflict (status=${cross.status})`);
    check((await row(otherTask)).version === foreign.version, 'foreign row changed'); pass('bound-project');
    const race = await Promise.all(Array.from({ length: 8 }, (_, i) => probe('claim', `race-${i}`)));
    const winners = race.flatMap((r, i) => r.ok && r.claim ? [{ actor: `race-${i}`, claim: r.claim }] : []);
    check(winners.length === 1 && race.filter(r => !r.ok).length === 7, 'claim race did not have one winner');
    const old = winners[0];
    check((await row()).claim_id === old.claim && (await row()).claim_actor === old.actor, 'winner mismatch in database');
    const firstAudit = await db.query("SELECT actor, claim_id::text FROM task_claim_events WHERE task_id=$1 AND project_id=$2 AND event_type='claim_won'", [task, project]);
    check(firstAudit.rowCount === 1 && firstAudit.rows[0].actor === old.actor && firstAudit.rows[0].claim_id === old.claim, 'winner audit mismatch'); pass('race-and-audit');
    const beforeActorless = await row();
    for (const surface of ['task_renew', 'task_release']) {
      const result = await raw(surface, { projectId: project, taskId: task, claimId: old.claim }, actorless);
      check(result.status === 403 && result.body.success === false && result.body.result?.isError === true,
        `missing actor not refused by ${surface} (status=${result.status})`);
    }
    const afterActorless = await row();
    check(afterActorless.claim_id === old.claim && afterActorless.version === beforeActorless.version &&
      afterActorless.claim_expires_at === beforeActorless.claim_expires_at, 'actorless lifecycle call changed task');
    pass('actor-required-for-claim-lifecycle');
    check((await probe('renew', old.actor, { claim: old.claim })).claim === old.claim, 'renewal failed');
    const first = await probe('record', old.actor, { claim: old.claim, evidence: 'first reviewed result' });
    check(first.ok && first.digest === sha('first reviewed result') && (await row()).metadata.gdk04Receipt === first.digest, 'first receipt not persisted'); pass('fenced-receipt');
    const detail = await raw('task_details', { projectId: project, taskId: task }, headers);
    check(detail.status === 200 && detail.body.success === true && !JSON.stringify(detail.body).includes(old.claim), 'read leaked claim token or failed'); pass('token-withheld');
    // Deterministic expiry of our disposable fixture; upstream stress suite tests wall-clock expiry.
    await db.query("UPDATE tasks SET claim_expires_at=now()-interval '1 second' WHERE id=$1 AND project_id=$2", [task, project]);
    const next = await probe('claim', 'replacement');
    check(next.ok && Boolean(next.claim) && next.claim !== old.claim, 'replacement claim failed');
    const beforeStale = await row();
    for (const op of ['renew', 'record', 'release']) {
      const result = await probe(op, old.actor, { claim: old.claim, evidence: 'stale result' });
      check(!result.ok, 'stale claim operation accepted');
    }
    const afterStale = await row();
    check(afterStale.claim_id === next.claim && afterStale.version === beforeStale.version &&
      afterStale.claim_expires_at === beforeStale.claim_expires_at && afterStale.metadata.gdk04Receipt === first.digest,
      'stale operation changed state'); pass('replacement-fencing');
    const second = await probe('record', 'replacement', { claim: next.claim, evidence: 'replacement reviewed result' });
    check(second.ok && second.digest === sha('replacement reviewed result') && (await row()).metadata.gdk04Receipt === second.digest, 'replacement receipt failed');
    check((await probe('release', 'replacement', { claim: next.claim })).ok && (await row()).claim_id === null, 'release failed'); pass('replacement-release');
    const events = await db.query('SELECT event_type, count(*)::int AS n FROM task_claim_events WHERE task_id=$1 AND project_id=$2 GROUP BY event_type ORDER BY event_type', [task, project]);
    const counts = Object.fromEntries(events.rows.map(r => [r.event_type, r.n]));
    check(counts.claim_won === 2 && counts.claim_rejected >= 7 && counts.renew_rejected >= 1 && counts.release_rejected >= 1 && counts.fence_rejected >= 1 && counts.claim_released >= 1, 'audit events incomplete');
    const replacementAudit = await db.query("SELECT actor, claim_id::text, previous_claim_id::text FROM task_claim_events WHERE task_id=$1 AND project_id=$2 AND event_type='claim_won' AND claim_id=$3", [task, project, next.claim]);
    check(replacementAudit.rowCount === 1 && replacementAudit.rows[0].actor === 'replacement' && replacementAudit.rows[0].previous_claim_id === old.claim, 'replacement audit mismatch');
    check((await row(otherTask)).version === foreign.version, 'foreign task changed'); pass('final-audit');
    process.stdout.write(`GDK05_RECEIPT ${JSON.stringify({ checks, counts, claimants: 8, initialWinners: 1, actualDatabase: true, actualHttp: true, actualPythonAdapter: true, embeddingStub: true, expiry: 'sql-fixture' })}\n`);
  }, 90000);

  afterAll(async () => {
    try {
      if (server) await new Promise<void>((resolve, reject) => server!.close(error => error ? reject(error) : resolve()));
      // The owning runner drops the entire disposable DB; no ad hoc deletes.
      if (safe) await db.end();
    } finally {
      TASK_CLAIM_CONFIG.enabled = previousClaim;
      SESSION_CONFIG.requireActor = previousActor;
      vi.unstubAllEnvs();
    }
  }, 30000);
});
