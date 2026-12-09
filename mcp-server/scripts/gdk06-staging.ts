/** Disposable staging fixture for the inference-backed GDK-06 smoke trials. */
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import { readFile, writeFile } from 'node:fs/promises';
import type { Server } from 'node:http';
import { join } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import type { Application } from 'express';
import { db } from '../src/config/database.js';
import MandrelMcpServer from '../src/server/MandrelMcpServer.js';

const root = fileURLToPath(new URL('../../', import.meta.url));

async function run(report: string, modelBase: string): Promise<void> {
  const expected = process.env.GDK06_DATABASE; // env-read: via-callers
  const owner = process.env.TEST_DB_OWNER; // env-read: via-callers
  const result = await db.query(
    "SELECT current_database() AS name, shobj_description(oid,'pg_database') AS owner FROM pg_database WHERE datname=current_database()",
  );
  if (!expected || !/^ci_gdk06_[a-f0-9]{20}$/.test(expected) || result.rows[0]?.name !== expected
      || !owner || result.rows[0]?.owner !== `mandrel-test-db v1 owner=${owner}`) {
    throw new Error('staging database ownership mismatch');
  }
  const bearer = process.env.MCP_AUTH_TOKEN; // env-read: via-callers
  if (!bearer || bearer.length < 32) throw new Error('missing disposable controller credential');

  const project = (await db.query(
    "INSERT INTO projects (name, description) VALUES ($1, 'GDK-06 disposable') RETURNING id",
    [`gdk06-${randomUUID()}`],
  )).rows[0].id as string;
  const tasks: string[] = [];
  for (let i = 1; i <= 4; i++) {
    tasks.push((await db.query(
      "INSERT INTO tasks (project_id, title, type, priority, status, stage) VALUES ($1, $2, 'general', 'medium', 'todo', 'draft') RETURNING id",
      [project, `GDK-06 synthetic trial ${i}`],
    )).rows[0].id as string);
  }
  const instance = new MandrelMcpServer();
  const app = Reflect.get(Reflect.get(instance, 'healthServer'), 'app') as Application;
  const server = await new Promise<Server>((resolve, reject) => {
    const listener = app.listen(0, '127.0.0.1', () => resolve(listener));
    listener.once('error', reject);
  });
  try {
    const address = server.address();
    if (!address || typeof address === 'string') throw new Error('listener unavailable');
    const privateResults = join(report, 'trial-results.private.json');
    const child = spawn('python3', [join(root, 'research/gdk06/qualify.py')], {
      env: {
        PATH: process.env.PATH, LANG: 'C.UTF-8', PYTHONDONTWRITEBYTECODE: '1',
        PYTHONPATH: [join(root, 'research/gdk03'), join(root, 'research/gdk04')].join(':'),
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    const exited = new Promise<number | null>((resolve, reject) => {
      child.once('error', reject);
      child.once('close', resolve);
    });
    child.stdin.on('error', () => undefined);
    child.stdin.end(JSON.stringify({
      base: `http://127.0.0.1:${address.port}`, bearer, project, tasks, modelBase, report,
    }));
    const [code] = await Promise.all([
      exited,
      pipeline(child.stdout, createWriteStream(privateResults, { flags: 'wx', mode: 0o600 })),
      pipeline(child.stderr, createWriteStream(join(report, 'trials.private.log'), { flags: 'wx', mode: 0o600 })),
    ]);
    const trials = JSON.parse(await readFile(privateResults, 'utf8')) as Array<{
      trial: number; accepted: boolean; mandrelReceiptDigest?: string;
    }>;
    if (trials.length > tasks.length) throw new Error('unexpected trial population');
    const receipts = [];
    for (const [i, trial] of trials.entries()) {
      if (trial.trial !== i + 1) throw new Error('trial sequence mismatch');
      if (!trial.accepted) {
        receipts.push(trial);
        continue;
      }
      const { rows } = await db.query(
        `SELECT t.metadata->>'gdk04Receipt' AS digest, t.claim_id AS remaining,
                array_agg(e.event_type ORDER BY e.id) AS events
           FROM tasks t JOIN task_claim_events e ON e.task_id=t.id AND e.project_id=t.project_id
          WHERE t.id=$1 AND t.project_id=$2
          GROUP BY t.id`,
        [tasks[i], project],
      );
      const row = rows[0];
      const typeCount = (type: string) => row?.events?.filter((value: string) => value === type).length;
      if (!trial.mandrelReceiptDigest || row?.digest !== trial.mandrelReceiptDigest
          || row.remaining !== null || typeCount('claim_won') !== 2 || typeCount('claim_released') !== 2) {
        throw new Error('independent Mandrel SQL evidence mismatch');
      }
      receipts.push({ ...trial, databaseClaimWins: 2, databaseClaimReleases: 2, databaseReceiptVerified: true });
    }
    await writeFile(join(report, 'cycles.json'), JSON.stringify(receipts, null, 2) + '\n', {
      flag: 'wx', mode: 0o600,
    });
    if (code !== 0 || trials.length !== tasks.length || trials.some(trial => !trial.accepted)) {
      throw new Error('Goose qualification failed, see private trials receipt');
    }
  } finally {
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  }
}

const [report, modelBase] = process.argv.slice(2);
if (!report || !modelBase) throw new Error('absolute report path and loopback model endpoint required');
try {
  await run(report, modelBase);
} finally {
  await db.end();
}
