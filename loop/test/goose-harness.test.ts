import { chmodSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { childEnv, defaultAuthDeps, preflight } from '../src/auth.js';
import { FakeBoard } from '../src/board/fake.js';
import type { Task } from '../src/board.js';
import { buildAgentInvocation, parseAgentResult } from '../src/harness.js';
import { run } from '../src/run.js';
import { ConfigError, parseConfig } from '../src/settings.js';
import { tick } from '../src/tick.js';
import { runWorker } from '../src/worker.js';

const TASK_ID = '11223344-5566-4778-899a-bbccddeeff00';
const VERDICT = { verdict: 'PASS', note: 'goose verified', clauses: [{ index: 0, verified: true }] };

const git = (cwd: string, ...args: string[]): string =>
  execFileSync('git', args, { cwd, encoding: 'utf8', env: { PATH: process.env.PATH!, HOME: cwd } }).trim();

function makeGooseHarness(fakeGooseScript: string, configExtra: Record<string, unknown> = {}, envExtra: NodeJS.ProcessEnv = {}) {
  const root = mkdtempSync(join(tmpdir(), 'loop-goose-'));
  const repo = join(root, 'repo');
  const bin = join(root, 'bin');
  mkdirSync(repo);
  mkdirSync(bin);
  git(repo, 'init', '-q', '-b', 'main');
  git(repo, 'config', 'user.email', 'goose@example.com');
  git(repo, 'config', 'user.name', 'Goose');
  writeFileSync(join(repo, 'README.md'), 'hello\n');
  git(repo, 'add', '-A');
  git(repo, 'commit', '-q', '-m', 'init');

  const gooseBin = join(bin, 'goose');
  writeFileSync(gooseBin, fakeGooseScript);
  chmodSync(gooseBin, 0o755);

  const config = parseConfig(
    JSON.stringify({
      mandrel: { url: 'http://localhost:8080', project: 'p' },
      repos: { 'demo-repo': { path: repo, gate: 'true' } },
      models: { worker: 'gpt-5.4', critic: 'claude-opus-4-1' },
      workdir: join(root, 'work'),
      ...configExtra,
    }),
    root,
  );

  const task: Task = {
    id: TASK_ID,
    title: 'Port to GDK',
    stage: 'ready',
    status: 'todo',
    priority: 'medium',
    tags: ['repo:demo-repo'],
    createdAt: '2026-01-01T00:00:00Z',
    claimLive: false,
    metadata: {
      description: 'port agent harness',
      punch: { doneWhen: [{ text: 'goose runs cleanly', owner: 'lane', proof: 'test/goose.test.ts' }], proofKind: 'test' },
    },
  };
  const board = new FakeBoard({ tasks: [task] });
  const env: NodeJS.ProcessEnv = {
    PATH: `${bin}:${process.env.PATH}`,
    HOME: root,
    LANG: 'C',
    MANDREL_LOOP_GOOSE_BIN: gooseBin,
    ...envExtra,
  };
  return { root, repo, bin, gooseBin, config, board, env };
}

const fakeGoose = (planArray = '[]'): string => `#!/usr/bin/env node
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const input = fs.readFileSync(0, 'utf8');
fs.appendFileSync(path.join(__dirname, 'argv'), JSON.stringify({ argv: process.argv.slice(2), env: process.env }) + '\\n');
const emit = (text, cost) => {
  const payload = {
    messages: [
      { role: 'user', content: [{ type: 'text', text: 'prompt' }] },
      { role: 'assistant', content: [{ type: 'text', text }] },
    ],
    metadata: { total_tokens: 420, cost_usd: cost, status: 'completed' },
  };
  process.stdout.write(JSON.stringify(payload));
};
if (process.env.MANDREL_LOOP_EVIDENCE_DIR) {
  emit('MANDREL-LOOP-VERDICT:' + ${JSON.stringify(JSON.stringify(VERDICT))}, 0.125);
} else if (input.includes('PLAN-ME')) {
  emit(${JSON.stringify(planArray)}, 0.02);
} else {
  fs.writeFileSync('goose-work.txt', 'ok');
  execFileSync('git', ['add', '-A']);
  execFileSync('git', ['-c', 'user.email=g@x', '-c', 'user.name=G', 'commit', '-q', '-m', 'goose work']);
  emit('built with goose', 0.35);
}
`;

describe('Goose Dev Kit (GDK) config & invocation', () => {
  it('defaults harness to goose with safe unattended defaults', () => {
    const c = parseConfig(
      JSON.stringify({
        mandrel: { url: 'http://localhost:8080', project: 'p' },
        models: { worker: 'gpt-5.4', critic: 'claude-opus-4-1' },
      }),
      '/cfg',
      { home: '/h' },
    );
    expect(c.harness).toBe('goose');
    expect(c.goose).toEqual({
      mode: 'auto',
      builtins: ['developer'],
      noProfile: true,
      mcpExtension: false,
    });
  });

  it('rejects unknown harness and goose.mode values', () => {
    const base = { mandrel: { url: 'http://localhost:8080', project: 'p' }, models: { worker: 'a', critic: 'b' } };
    expect(() => parseConfig(JSON.stringify({ ...base, harness: 'other' }), '/cfg')).toThrow(ConfigError);
    expect(() => parseConfig(JSON.stringify({ ...base, goose: { mode: 'yolo' } }), '/cfg')).toThrow(/goose\.mode/);
  });

  it('builds goose run invocation with provider, builtins, maxTurns, and optional Mandrel MCP extension', () => {
    const c = parseConfig(
      JSON.stringify({
        mandrel: { url: 'http://localhost:8080', project: 'p' },
        models: { worker: 'gpt-5.4', critic: 'claude-opus-4-1' },
        goose: {
          provider: 'openai',
          criticProvider: 'anthropic',
          mode: 'smart_approve',
          builtins: ['developer', 'memory'],
          maxTurns: 25,
          noProfile: true,
          mcpExtension: true,
        },
      }),
      '/cfg',
      { home: '/h' },
    );
    const w = buildAgentInvocation('worker', c, { PATH: '/bin', HOME: '/h', OPENAI_API_KEY: 'k', MANDREL_TOKEN: 'secret' });
    expect(w.bin).toBe('goose');
    expect(w.args).toEqual([
      'run',
      '-i',
      '-',
      '--no-session',
      '--output-format',
      'json',
      '--no-profile',
      '--with-builtin',
      'developer,memory',
      '--max-turns',
      '25',
      '--with-streamable-http-extension',
      'http://localhost:8080/mcp',
      '--provider',
      'openai',
      '--model',
      'gpt-5.4',
    ]);
    expect(w.env.GOOSE_MODE).toBe('smart_approve');
    expect(w.env.NO_COLOR).toBe('1');
    expect(w.env.OPENAI_API_KEY).toBe('k');
    expect(w.env.MANDREL_TOKEN).toBeUndefined();

    const cr = buildAgentInvocation('critic', c, { PATH: '/bin', HOME: '/h', ANTHROPIC_API_KEY: 'k' });
    expect(cr.args).toContain('--provider');
    expect(cr.args[cr.args.indexOf('--provider') + 1]).toBe('anthropic');
    expect(cr.args[cr.args.indexOf('--model') + 1]).toBe('claude-opus-4-1');
  });
});

describe('parseAgentResult with Goose JSON output', () => {
  it('extracts final assistant text and metadata.cost_usd from Goose JsonOutput', () => {
    const stdout = JSON.stringify({
      messages: [
        { role: 'user', content: [{ type: 'text', text: 'do the task' }] },
        { role: 'assistant', content: [{ type: 'toolRequest', id: '1' }] },
        { role: 'assistant', content: [{ type: 'text', text: 'line 1' }, { type: 'text', text: 'line 2' }] },
      ],
      metadata: { total_tokens: 900, cost_usd: 0.042, status: 'completed' },
    });
    expect(parseAgentResult(stdout)).toEqual({ text: 'line 1\nline 2', costUsd: 0.042 });
  });

  it('tolerates leading diagnostic lines before Goose JSON output', () => {
    const stdout = 'starting extension developer...\n' + JSON.stringify({
      messages: [{ role: 'assistant', content: [{ type: 'text', text: 'done' }] }],
      metadata: { status: 'completed' },
    });
    expect(parseAgentResult(stdout)).toEqual({ text: 'done', costUsd: null });
  });
});

describe('Goose harness end-to-end (worker, critic, plan, preflight)', () => {
  it('runs worker and critic through goose, enforces allow-listed env, and logs goose run cost', async () => {
    const h = makeGooseHarness(fakeGoose(), {}, {
      OPENAI_API_KEY: 'openai-placeholder',
      MANDREL_TOKEN: 'leak-1',
      GH_TOKEN: 'leak-2',
      SOME_SECRET: 'leak-3',
    });
    const lines: string[] = [];
    const deps = { board: h.board, config: h.config, env: h.env, err: (l: string) => void lines.push(l) };

    const t1 = await tick(deps);
    expect(t1.outcomes.map((o) => o.outcome)).toEqual(['built']);
    expect(lines).toContain(`goose run: role=worker punch=${TASK_ID.slice(0, 8)} cost=$0.3500`);
    expect(t1.costUsd).toBeCloseTo(0.35);

    const t2 = await tick(deps);
    expect((await h.board.get(TASK_ID))!.stage).toBe('evidence');
    expect(lines).toContain(`goose run: role=critic punch=${TASK_ID.slice(0, 8)} cost=$0.1250`);
    expect(t2.costUsd).toBeCloseTo(0.125);

    const records = readFileSync(join(h.bin, 'argv'), 'utf8')
      .trim()
      .split('\n')
      .map((l) => JSON.parse(l) as { argv: string[]; env: Record<string, string> });
    expect(records).toHaveLength(2);
    expect(records[0]!.argv).toContain('run');
    expect(records[0]!.argv).toContain('--output-format');
    expect(records[0]!.env.GOOSE_MODE).toBe('auto');
    expect(records[0]!.env.OPENAI_API_KEY).toBe('openai-placeholder');
    expect(records[0]!.env.MANDREL_TOKEN).toBeUndefined();
    expect(records[0]!.env.GH_TOKEN).toBeUndefined();
    expect(records[0]!.env.SOME_SECRET).toBeUndefined();
  });

  it('runs plan through goose and extracts punch JSON from Goose assistant message', async () => {
    const plan = JSON.stringify([
      {
        title: 'Add Goose check',
        description: 'adds a test',
        size: 's',
        repo: 'demo-repo',
        dependsOnIndex: [],
        doneWhen: [{ text: 'test passes', owner: 'lane', proof: 'test/g.test.ts' }],
        proofKind: 'look',
      },
    ]);
    const h = makeGooseHarness(fakeGoose(plan));
    const dir = mkdtempSync(join(tmpdir(), 'loop-goose-plan-'));
    const spec = join(dir, 'spec.md');
    writeFileSync(spec, 'PLAN-ME');
    const cfg = join(dir, 'c.json');
    writeFileSync(
      cfg,
      JSON.stringify({
        mandrel: { url: 'http://localhost:8080', project: 'p' },
        models: { worker: 'gpt-5.4', critic: 'claude-opus-4-1' },
        repos: { 'demo-repo': { path: h.repo, gate: 'true' } },
      }),
    );
    const out = join(dir, 'punches.json');
    const errs: string[] = [];
    const code = await run(['plan', spec, '-o', out, '--config', cfg], {
      env: h.env,
      out: () => undefined,
      err: (l) => errs.push(l),
    });
    expect(code, errs.join('\n')).toBe(0);
    expect(errs).toContain('goose run: role=plan punch=- cost=$0.0200');
    expect((JSON.parse(readFileSync(out, 'utf8')) as unknown[]).length).toBe(1);
  });

  it('preflight accepts Goose config.yaml or any Goose provider env var', () => {
    const cfg = parseConfig(
      JSON.stringify({
        mandrel: { url: 'http://localhost:8080', project: 'p' },
        models: { worker: 'gpt-5.4', critic: 'claude-opus-4-1' },
        merge: { mode: 'direct' },
      }),
      '/cfg',
    );
    const missing = preflight(cfg, {
      ...defaultAuthDeps({ HOME: '/empty', MANDREL_TOKEN: 't' }),
      uid: () => 1000,
      fileExists: () => false,
    });
    expect(missing.problems.some((p) => p.includes('GOOSE_PROVIDER'))).toBe(true);

    const withConfigYaml = preflight(cfg, {
      ...defaultAuthDeps({ HOME: '/h', MANDREL_TOKEN: 't' }),
      uid: () => 1000,
      fileExists: (p) => p.endsWith('config.yaml'),
    });
    expect(withConfigYaml.problems).toEqual([]);

    const withOllama = preflight(cfg, {
      ...defaultAuthDeps({ HOME: '/empty', MANDREL_TOKEN: 't', OLLAMA_HOST: 'http://127.0.0.1:11434' }),
      uid: () => 1000,
      fileExists: () => false,
    });
    expect(withOllama.problems).toEqual([]);
  });

  it('childEnv(env, "goose") excludes MANDREL_TOKEN and arbitrary secrets', () => {
    const e = childEnv(
      { PATH: '/bin', HOME: '/h', LANG: 'C', OPENAI_API_KEY: 'k', GOOSE_PROVIDER: 'openai', MANDREL_TOKEN: 'm', GH_TOKEN: 'g', SECRET: 'x' },
      'goose',
    );
    expect(Object.keys(e).sort()).toEqual(['GOOSE_PROVIDER', 'HOME', 'LANG', 'OPENAI_API_KEY', 'PATH']);
  });

  it('missing goose binary returns not-started without incrementing dispatchFailures', async () => {
    const h = makeGooseHarness(fakeGoose());
    const res = await runWorker(TASK_ID, {
      board: h.board,
      config: h.config,
      env: { ...h.env, MANDREL_LOOP_GOOSE_BIN: 'no-such-goose-bin' },
    });
    expect(res?.outcome).toBe('not-started');
    expect((await h.board.get(TASK_ID))!.metadata.punch?.dispatchFailures).toBeUndefined();
  });
});
