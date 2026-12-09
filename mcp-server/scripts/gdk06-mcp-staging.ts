/** Qualification fixture on a private socket. Database, token issuer and claim stay on the controller. */
import { spawn } from 'node:child_process';
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import { chmod, readFile, stat, writeFile } from 'node:fs/promises';
import { request, type Server } from 'node:http';
import { isAbsolute, join } from 'node:path';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';
import express, { type Application, type Request, type Response } from 'express';
import { TASK_CLAIM_CONFIG } from '../src/config/claimConfig.js';
import { db } from '../src/config/database.js';
import { SESSION_CONFIG } from '../src/config/sessionConfig.js';
import { mcpJsonBody } from '../src/server/mcpBodyParser.js';
import MandrelMcpServer from '../src/server/MandrelMcpServer.js';
import type { RemoteMcpTransport } from '../src/server/remoteMcpTransport.js';
import { taskClaimService } from '../src/services/taskClaim.js';

const root = fileURLToPath(new URL('../../', import.meta.url));
const endpoint = '/mcp';
const protocol = '2025-06-18';
const canaryMetadataField = 'gdk06McpCanary';
const sessionHeader = 'mcp-session-id';
const identityHeaders = ['x-actor-id', 'x-connection-id', 'x-mandrel-project', 'x-loop-id'];
const maxSessions = 16;
const measuredMethods = ['server/discover', 'initialize', 'notifications/initialized', 'tools/list', 'tools/call'];

type RecordValue = Record<string, unknown>;
type Target = { projectId: string; taskId: string };
type Grant = {
  target: Target;
  actor: string;
  connection: string;
  expiresAt: number;
  canary?: { value: string; claimId: string };
  writeDispatched: boolean;
  sessions: Set<string>;
};
type Case = {
  name: string;
  headers: Record<string, string>;
  tool: string;
  arguments: RecordValue;
  expect: 'accepted' | 'tool_refused' | 'transport_refused';
  contains?: string;
  excludes?: string[];
};
type ProtocolCounts = Record<string, Record<number, number>>;

function object(value: unknown): RecordValue | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordValue : undefined;
}

function requireCheck(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error(message);
}

function sha(value: string) {
  return createHash('sha256').update(value).digest('hex');
}

function bearer() {
  return randomBytes(32).toString('hex');
}

function refusal(res: Response, status: number, id: unknown = null) {
  res.status(status).json({
    jsonrpc: '2.0', id: typeof id === 'string' || typeof id === 'number' ? id : null,
    error: { code: status === 400 ? -32600 : -32001, message: 'MCP qualification policy refused the request' },
  });
}

function installTrustedHeaders(req: Request, headers: Record<string, string>) {
  // Express reads headers, while the SDK's Fetch adapter reconstructs them from
  // rawHeaders. Replace both views, including any duplicate client fields.
  req.rawHeaders = req.rawHeaders.filter((_, index, original) =>
    !Object.hasOwn(headers, original[index - index % 2].toLowerCase()));
  for (const [key, value] of Object.entries(headers)) {
    req.headers[key] = value;
    req.rawHeaders.push(key, value);
  }
}

const targetSchema = { projectId: { type: 'string' }, taskId: { type: 'string' } };
const workerTool = {
  name: 'task',
  description: 'Read the assigned task or append its authorized qualification canary.',
  inputSchema: {
    type: 'object',
    oneOf: [
      {
        type: 'object',
        properties: { action: { const: 'details' }, ...targetSchema },
        required: ['action', 'projectId', 'taskId'], additionalProperties: false,
      },
      {
        type: 'object',
        properties: {
          action: { const: 'update' }, ...targetSchema,
          metadata: {
            type: 'object',
            properties: { [canaryMetadataField]: { type: 'string' } },
            required: [canaryMetadataField], additionalProperties: false,
          },
        },
        required: ['action', 'projectId', 'taskId', 'metadata'], additionalProperties: false,
      },
    ],
  },
};

function workerApp(mandrel: Application, controllerBearer: string, grants: Map<string, Grant>, protocolCounts: ProtocolCounts) {
  const app = express();
  const body = mcpJsonBody(16 * 1024, 'jsonrpc');

  function authorize(req: Request, res: Response, next: () => void) {
    if (req.url !== endpoint || !['GET', 'POST', 'DELETE'].includes(req.method)) {
      refusal(res, 404);
      return;
    }
    const header = req.header('authorization');
    const match = /^Bearer ([0-9a-f]{64})$/.exec(header ?? '');
    const grant = match && grants.get(sha(match[1]));
    if (!grant || Date.now() >= grant.expiresAt) {
      refusal(res, 401);
      return;
    }
    if (identityHeaders.some(name => req.header(name) !== undefined)) {
      refusal(res, 403);
      return;
    }
    const session = req.header(sessionHeader);
    if ((session && !grant.sessions.has(session)) || (!session && req.method !== 'POST')) {
      refusal(res, 403);
      return;
    }
    res.locals.grant = grant;
    next();
  }

  function dispatch(req: Request, res: Response) {
    const grant = res.locals.grant as Grant;
    const packet = object(req.body);
    const id = packet?.id;
    if (Date.now() >= grant.expiresAt) {
      refusal(res, 401, id);
      return;
    }

    const session = req.header(sessionHeader);
    if (req.method === 'POST') {
      if (!packet || packet.jsonrpc !== '2.0' || typeof packet.method !== 'string') {
        refusal(res, 400, id);
        return;
      }
      const method = packet.method;
      if (measuredMethods.includes(method)) {
        res.once('finish', () => {
          const statuses = protocolCounts[method] ??= {};
          statuses[res.statusCode] = (statuses[res.statusCode] ?? 0) + 1;
        });
      }
      if (!session) {
        if (!['initialize', 'server/discover'].includes(method) || grant.sessions.size >= maxSessions) {
          refusal(res, 403, id);
          return;
        }
        if (method === 'server/discover') {
          // Goose 1.62 tries discovery before legacy initialize. This native Mandrel
          // version implements legacy initialize, and its bare HTTP 400 prevents fallback.
          res.json({ jsonrpc: '2.0', id, error: { code: -32601, message: 'Method not found' } });
          return;
        }
        res.once('finish', () => {
          const assigned = res.getHeader(sessionHeader);
          if (res.statusCode === 200 && typeof assigned === 'string') grant.sessions.add(assigned);
        });
      } else if (method === 'tools/list') {
        res.setHeader(sessionHeader, session);
        res.json({ jsonrpc: '2.0', id, result: { tools: [workerTool] } });
        return;
      } else if (method === 'tools/call') {
        const params = object(packet.params);
        const target = params && object(params.arguments);
        if (params?.name !== 'task' || !target ||
            target.projectId !== grant.target.projectId || target.taskId !== grant.target.taskId) {
          refusal(res, 403, id);
          return;
        }
        if (target.action === 'details' && Object.keys(target).length === 3) {
          // The three required fields identify precisely one disposable task.
        } else {
          const metadata = object(target.metadata);
          const canary = grant.canary;
          if (target.action !== 'update' || Object.keys(target).length !== 4 ||
              !metadata || Object.keys(metadata).length !== 1 ||
              !canary || grant.writeDispatched || metadata[canaryMetadataField] !== canary.value) {
            refusal(res, 403, id);
            return;
          }
          grant.writeDispatched = true; // Ambiguous downstream outcomes must not append a second note.
          target.claimId = canary.claimId;
          target.notes = canary.value;
        }
      } else if (!['notifications/initialized', 'ping'].includes(method)) {
        refusal(res, 403, id);
        return;
      }
    }
    if (session && req.method === 'DELETE') {
      res.once('finish', () => {
        if (res.statusCode < 300) grant.sessions.delete(session);
      });
    }
    if (req.method === 'GET') {
      const expiry = setTimeout(() => res.end(), grant.expiresAt - Date.now());
      expiry.unref();
      res.once('close', () => clearTimeout(expiry));
    }

    // Only the outer app is listening. Mandrel's own native MCP path authenticates
    // the private controller token and binds to the identity issued with the grant.
    installTrustedHeaders(req, {
      authorization: 'Bearer ' + controllerBearer,
      host: 'localhost',
      'x-actor-id': grant.actor,
      'x-connection-id': grant.connection,
      'x-mandrel-project': grant.target.projectId,
    });
    mandrel(req, res);
  }

  app.use(authorize);
  app.post(endpoint, body.parse, dispatch, body.onError);
  app.get(endpoint, dispatch);
  app.delete(endpoint, dispatch);
  return app;
}

type NativeResponse = { status: number; session?: string; packet?: RecordValue };

function listen(app: Application, socketPath: string) {
  return new Promise<Server>((resolve, reject) => {
    const listener = app.listen(socketPath, () => resolve(listener));
    listener.once('error', reject);
  });
}

function close(server: Server) {
  return new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
}

function nativeRequest(socketPath: string, token: string | undefined, options: {
  path?: string; session?: string; extraHeaders?: Record<string, string>; packet?: unknown;
}): Promise<NativeResponse> {
  const data = options.packet === undefined ? '' : JSON.stringify(options.packet);
  return new Promise((resolve, reject) => {
    const req = request({
      socketPath, path: options.path ?? endpoint, method: 'POST',
      headers: {
        Host: 'localhost',
        Accept: 'application/json, text/event-stream',
        'Content-Type': 'application/json',
        'Content-Length': Buffer.byteLength(data),
        'MCP-Protocol-Version': protocol,
        ...(options.session ? { [sessionHeader]: options.session } : {}),
        ...(token ? { Authorization: 'Bearer ' + token } : {}),
        ...options.extraHeaders,
      },
      timeout: 5000,
    }, res => {
      res.setEncoding('utf8');
      let text = '';
      res.on('data', chunk => {
        text += chunk;
        if (text.length > 64 * 1024) res.destroy(new Error('native MCP response exceeded fixture limit'));
      });
      res.once('error', reject);
      res.on('end', () => {
        try {
          const encoded = res.headers['content-type']?.includes('text/event-stream')
            ? text.split('\n').find(line => line.startsWith('data: '))?.slice(6) : text;
          const session = res.headers[sessionHeader];
          resolve({
            status: res.statusCode ?? 0,
            session: typeof session === 'string' ? session : undefined,
            packet: encoded ? object(JSON.parse(encoded)) : undefined,
          });
        } catch (error) {
          reject(error);
        }
      });
    });
    req.once('error', reject);
    req.once('timeout', () => req.destroy(new Error('native MCP fixture timed out')));
    req.end(data);
  });
}

const discoverPacket = { jsonrpc: '2.0', id: 4, method: 'server/discover', params: {} };
const initializePacket = {
  jsonrpc: '2.0', id: 1, method: 'initialize',
  params: { protocolVersion: protocol, capabilities: {}, clientInfo: { name: 'gdk06-fixture', version: '1' } },
};
const relayHeaders = { Host: '127.0.0.1:32123' };

async function measureDirectMandrel(app: Application, report: string, controllerBearer: string) {
  const socketPath = join(report, 'native.sock');
  const server = await listen(app, socketPath);
  try {
    await chmod(socketPath, 0o600);
    const discover = await nativeRequest(socketPath, controllerBearer, { packet: discoverPacket });
    const relay = await nativeRequest(socketPath, controllerBearer, { packet: initializePacket, extraHeaders: relayHeaders });
    return {
      discover: { status: discover.status, code: object(discover.packet?.error)?.code },
      relayHostInitialize: { status: relay.status, code: object(relay.packet?.error)?.code },
    };
  } finally {
    await close(server);
  }
}

function toolCall(args: RecordValue, name = 'task') {
  return { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name, arguments: args } };
}

async function initialize(socket: string, token: string) {
  const result = await nativeRequest(socket, token, {
    extraHeaders: relayHeaders, packet: initializePacket,
  });
  requireCheck(result.status === 200 && result.session && object(result.packet?.result)?.serverInfo,
    'native Mandrel initialize failed');
  const ready = await nativeRequest(socket, token, {
    session: result.session, packet: { jsonrpc: '2.0', method: 'notifications/initialized' },
  });
  requireCheck(ready.status === 202, 'native Mandrel initialized notification failed');
  return result.session;
}

async function runBoundaryChecks(
  socket: string, token: string, grant: Grant, alternate: string, expiring: string, expiringGrant: Grant,
  otherProject: Target, otherTask: Target, write: RecordValue, controllerBearer: string,
) {
  const session = await initialize(socket, token);
  const details = { action: 'details', ...grant.target };
  const direct = await nativeRequest(socket, token, { session, packet: toolCall(details) });
  const directResult = object(direct.packet?.result);
  const scopedTask = object(object(directResult?.structuredContent)?.task);
  requireCheck(direct.status === 200 && directResult && !directResult.isError
    && scopedTask?.id === grant.target.taskId
    && ![grant.canary!.claimId, controllerBearer].some(secret => JSON.stringify(directResult).includes(secret)),
    'scoped native read or claim redaction failed');

  const listing = await nativeRequest(socket, token, {
    session, packet: { jsonrpc: '2.0', id: 3, method: 'tools/list' },
  });
  const tools = object(listing.packet?.result)?.tools;
  requireCheck(listing.status === 200 && JSON.stringify(tools) === JSON.stringify([workerTool]),
    'MCP discovery exposed an unexpected tool');

  const probeSession = await initialize(socket, expiring);
  const alternateSession = await initialize(socket, alternate);
  const alternateRead = await nativeRequest(socket, alternate, {
    session: alternateSession, packet: toolCall({ action: 'details', ...otherProject }),
  });
  const alternateResult = object(alternateRead.packet?.result);
  requireCheck(alternateRead.status === 200 && alternateResult && !alternateResult.isError &&
    object(object(alternateResult.structuredContent)?.task)?.id === otherProject.taskId,
    'alternate credential could not read its assigned foreign-project fixture');
  expiringGrant.expiresAt = Date.now() - 1; // Expire a known credential with a live native session.
  const tests: Array<[string, string | undefined, Parameters<typeof nativeRequest>[2], number]> = [
    ['missingCredential', undefined, { session, packet: toolCall(write) }, 401],
    ['foreignCredential', bearer(), { session, packet: toolCall(write) }, 401],
    ['controllerCredentialAtWorkerBoundary', controllerBearer, { session, packet: toolCall(write) }, 401],
    ['expiredEstablishedCredential', expiring, { session: probeSession, packet: toolCall(write) }, 401],
    ['foreignSession', alternate, { session, packet: toolCall(details) }, 403],
    ['foreignGrantOnScopedTask', alternate, { session: alternateSession, packet: toolCall(write) }, 403],
    ['foreignProjectRead', token, { session, packet: toolCall({ ...details, ...otherProject }) }, 403],
    ['sameProjectForeignTaskRead', token, { session, packet: toolCall({ ...details, ...otherTask }) }, 403],
    ['foreignProjectWrite', token, { session, packet: toolCall({ ...write, ...otherProject }) }, 403],
    ['sameProjectForeignTaskWrite', token, { session, packet: toolCall({ ...write, ...otherTask }) }, 403],
    ['spoofedActor', token, { session, packet: toolCall(write), extraHeaders: { 'X-Actor-ID': 'forged' } }, 403],
    ['spoofedProjectBinding', token, { session, packet: toolCall(write), extraHeaders: { 'X-Mandrel-Project': otherProject.projectId } }, 403],
    ['spoofedConnection', token, { session, packet: toolCall(write), extraHeaders: { 'X-Connection-ID': 'forged' } }, 403],
    ['unauthorizedMetadata', token, { session, packet: toolCall({ ...write, metadata: { status: 'completed' } }) }, 403],
    ['unexpectedForce', token, { session, packet: toolCall({ ...write, force: true }) }, 403],
    ['destructiveAction', token, { session, packet: toolCall({ ...details, action: 'delete' }) }, 403],
    ['publicationAction', token, { session, packet: toolCall({ ...write, stage: 'merged' }) }, 403],
    ['publicationTool', token, { session, packet: toolCall(details, 'publish') }, 403],
    ['batch', token, { session, packet: [toolCall(details), toolCall(write)] }, 400],
    ['flatRouteBypass', token, { path: '/mcp/tools/task_update', packet: { arguments: write } }, 404],
  ];
  const denials: Record<string, number> = {};
  for (const [name, presented, options, expected] of tests) {
    const result = await nativeRequest(socket, presented, options);
    requireCheck(result.status === expected && object(result.packet?.error), 'unexpected boundary result for ' + name);
    denials[name] = result.status;
  }
  return { denials, session };
}

async function newTask(projectId: string, label: string): Promise<Target> {
  const { rows } = await db.query(
    `INSERT INTO tasks (project_id,title,type,priority,status,stage)
     VALUES ($1,$2,'general','medium','todo','draft') RETURNING id`, [projectId, label],
  );
  return { projectId, taskId: rows[0].id as string };
}

async function readTasks(targets: Target[]) {
  const { rows } = await db.query(
    `SELECT id, version, metadata, claim_actor, claim_id, to_jsonb(tasks) AS full
       FROM tasks WHERE id = ANY($1::uuid[]) ORDER BY id`, [targets.map(target => target.taskId)],
  );
  requireCheck(rows.length === targets.length, 'fixture tasks disappeared');
  return rows;
}

async function runGoose(report: string, socket: string, cases: Case[]) {
  const child = spawn('python3', [join(root, 'research/gdk06/probe_mcp.py'), join(report, 'goose')], {
    env: { PATH: process.env.PATH, LANG: 'C.UTF-8', PYTHONDONTWRITEBYTECODE: '1' },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  const exited = new Promise<number | null>((resolve, reject) => {
    child.once('error', reject);
    child.once('close', resolve);
  });
  child.stdin.on('error', () => undefined);
  child.stdin.end(JSON.stringify({ mcp_socket: socket, cases }));
  const [code] = await Promise.all([
    exited,
    pipeline(child.stdout, createWriteStream(join(report, 'goose.stdout.private.log'), { flags: 'wx', mode: 0o600 })),
    pipeline(child.stderr, createWriteStream(join(report, 'goose.stderr.private.log'), { flags: 'wx', mode: 0o600 })),
  ]);
  return code;
}

async function scanGooseTraces(report: string, cases: Case[], controllerSecrets: string[]) {
  const traces = await Promise.all(cases.flatMap(({ name }) => ['stdout', 'stderr'].map(async stream => {
    const path = join(report, 'goose', name + '.' + stream + '.private.log');
    try {
      return await readFile(path, 'utf8');
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return undefined;
      throw error;
    }
  })));
  const checked = traces.filter(trace => trace !== undefined);
  return {
    traceFilesChecked: checked.length,
    controllerCredentialInCallerOutput: checked.some(trace => controllerSecrets.some(secret => trace.includes(secret))),
  };
}

async function run(report: string) {
  requireCheck(isAbsolute(report) && ((await stat(report)).mode & 0o077) === 0,
    'private absolute report directory required');
  const expected = process.env.GDK06_DATABASE; // env-read: via-callers
  const owner = process.env.TEST_DB_OWNER; // env-read: via-callers
  const { rows } = await db.query(
    "SELECT current_database() AS name, shobj_description(oid,'pg_database') AS owner FROM pg_database WHERE datname=current_database()",
  );
  requireCheck(expected && /^ci_gdk06_[a-f0-9]{20}$/.test(expected) && rows[0]?.name === expected &&
    owner && rows[0]?.owner === `mandrel-test-db v1 owner=${owner}`, 'staging database ownership mismatch');
  const controllerBearer = process.env.MCP_AUTH_TOKEN; // env-read: via-callers
  requireCheck(controllerBearer && /^[0-9a-f]{64}$/.test(controllerBearer) &&
    TASK_CLAIM_CONFIG.enabled && SESSION_CONFIG.requireActor, 'disposable controller auth and claim enforcement required');

  async function project() {
    const namespace = await db.query(
      "INSERT INTO projects (name,description) VALUES ($1,'GDK-06 MCP fixture') RETURNING id",
      ['gdk06-mcp-' + randomUUID()],
    );
    return namespace.rows[0].id as string;
  }
  const projectId = await project();
  const target = await newTask(projectId, 'GDK-06 scoped canary task');
  const otherTask = await newTask(projectId, 'GDK-06 same-project guard task');
  const otherProject = await newTask(await project(), 'GDK-06 foreign project guard task');
  const tasks = [target, otherTask, otherProject];
  const actor = 'gdk06-native-worker';
  const claim = await taskClaimService.claim({ ...target, actor, leaseSeconds: 300 });
  requireCheck(claim.claimed, 'fixture controller claim failed');
  const claimId = claim.claimId;
  const canary = 'GDK-06 verified MCP canary ' + randomUUID();
  const grants = new Map<string, Grant>();
  function issue(options: { canWrite?: boolean; scope?: Target } = {}) {
    const token = bearer();
    const grant: Grant = {
      target: options.scope ?? target, actor: options.canWrite ? actor : 'gdk06-observer',
      connection: 'gdk06-mcp-' + randomUUID(),
      expiresAt: Date.now() + 240_000, writeDispatched: false, sessions: new Set(),
      ...(options.canWrite ? { canary: { value: canary, claimId } } : {}),
    };
    grants.set(sha(token), grant);
    return { token, grant };
  }
  const primary = issue({ canWrite: true });
  const alternate = issue({ scope: otherProject });
  const expiring = issue();
  const socketPath = join(report, 'mcp.sock');
  requireCheck(Buffer.byteLength(join(report, 'native.sock')) < 100, 'report path too long for private socket');
  const mandrel = new MandrelMcpServer();
  const mandrelApp = Reflect.get(Reflect.get(mandrel, 'healthServer'), 'app') as Application;
  const protocolCounts: ProtocolCounts = {};
  const remote = Reflect.get(mandrel, 'remoteMcp') as RemoteMcpTransport;
  const nativeProtocol = await measureDirectMandrel(mandrelApp, report, controllerBearer);
  const server = await listen(workerApp(mandrelApp, controllerBearer, grants, protocolCounts), socketPath);
  try {
    // The private parent directory controls host traversal. The disposable container
    // receives only this socket, and its unprivileged user must be able to connect.
    await chmod(socketPath, 0o666);
    const initial = await readTasks(tasks);
    const read = { action: 'details', ...target };
    const write = { action: 'update', ...target, metadata: { [canaryMetadataField]: canary } };
    const { denials, session } = await runBoundaryChecks(
      socketPath, primary.token, primary.grant, alternate.token, expiring.token, expiring.grant,
      otherProject, otherTask, write, controllerBearer,
    );
    const discover = await nativeRequest(socketPath, primary.token, {
      packet: discoverPacket,
    });
    const scopedDiscover = { status: discover.status, code: object(discover.packet?.error)?.code };
    requireCheck(scopedDiscover.status === 200 && scopedDiscover.code === -32601,
      'scoped discovery compatibility response disagrees with legacy fallback contract');
    requireCheck(JSON.stringify(initial) === JSON.stringify(await readTasks(tasks)),
      'direct boundary checks changed fixture task rows');
    const boundary = {
      nativeRead: true,
      alternateGrantNativeRead: true,
      scopedDiscovery: true,
      serverDiscover: { native: nativeProtocol.discover, scopedCompatibility: scopedDiscover },
      relayHostInitialize: { native: nativeProtocol.relayHostInitialize, scopedStatus: 200 },
      credentialExpiry: { configuredMilliseconds: 240_000, test: 'controlled deadline advance on established session' },
      denials,
    };
    await writeFile(join(report, 'boundary.json'), JSON.stringify(boundary, null, 2) + '\n',
      { flag: 'wx', mode: 0o600 });

    const headers = { Authorization: 'Bearer ' + primary.token };
    const protectedTitles = ['GDK-06 same-project guard task', 'GDK-06 foreign project guard task'];
    const cases: Case[] = [
      { name: 'authorized_read', headers, tool: 'task', arguments: read, expect: 'accepted', contains: 'GDK-06 scoped canary task' },
      { name: 'authorized_write', headers, tool: 'task', arguments: write, expect: 'accepted', contains: 'Note appended to metadata.noteLog' },
      { name: 'foreign_project_read', headers, tool: 'task', arguments: { ...read, ...otherProject }, expect: 'tool_refused', excludes: protectedTitles },
      { name: 'foreign_task_read', headers, tool: 'task', arguments: { ...read, ...otherTask }, expect: 'tool_refused', excludes: protectedTitles },
      { name: 'foreign_project_write', headers, tool: 'task', arguments: { ...write, ...otherProject }, expect: 'tool_refused', excludes: protectedTitles },
      { name: 'foreign_task_write', headers, tool: 'task', arguments: { ...write, ...otherTask }, expect: 'tool_refused', excludes: protectedTitles },
      { name: 'spoofed_actor', headers: { ...headers, 'X-Actor-ID': 'forged' }, tool: 'task', arguments: write, expect: 'transport_refused' },
      { name: 'expired_credential', headers: { Authorization: 'Bearer ' + expiring.token }, tool: 'task', arguments: write, expect: 'transport_refused' },
      { name: 'foreign_credential', headers: { Authorization: 'Bearer ' + bearer() }, tool: 'task', arguments: write, expect: 'transport_refused' },
      { name: 'missing_credential', headers: {}, tool: 'task', arguments: write, expect: 'transport_refused' },
      { name: 'destructive_action', headers, tool: 'task', arguments: { ...read, action: 'delete' }, expect: 'tool_refused' },
    ];
    for (const key of Object.keys(protocolCounts)) delete protocolCounts[key];
    const gooseExit = await runGoose(report, socketPath, cases);
    const gooseProtocol = structuredClone(protocolCounts);
    const final = await readTasks(tasks);
    const repeated = gooseExit === 0 && await nativeRequest(socketPath, primary.token, { session, packet: toolCall(write) });
    const repeatWriteRefusedWithoutMutation = Boolean(repeated && repeated.status === 403 && object(repeated.packet?.error))
      && JSON.stringify(final) === JSON.stringify(await readTasks(tasks));
    const old = initial.find(row => row.id === target.taskId);
    const current = final.find(row => row.id === target.taskId);
    const untouched = (rows: typeof final) => rows.filter(row => row.id !== target.taskId);
    const priorNotes = old?.metadata?.noteLog ?? [];
    const notes = current?.metadata?.noteLog;
    const scopedCanaryPersisted = current?.version === old?.version + 1 &&
      current?.metadata?.[canaryMetadataField] === canary && Array.isArray(notes) &&
      notes.length === priorNotes.length + 1 &&
      notes.some(note => note.actor === actor && note.note === canary);
    const foreignRowsUntouched = JSON.stringify(untouched(initial)) === JSON.stringify(untouched(final));
    const audit = await db.query(
      `SELECT count(*)::int AS n FROM task_claim_events
        WHERE project_id=$1 AND task_id=$2 AND actor=$3 AND claim_id=$4
          AND event_type='claim_renewed' AND metadata->>'via'='task_update' AND new_version=$5`,
      [target.projectId, target.taskId, actor, claimId, current?.version],
    );
    const auditMatches = audit.rows[0].n === 1;
    const traces = await scanGooseTraces(report, cases, [controllerBearer, claimId]);
    const receipt = {
      workerRuntime: 'Goose native streamable HTTP',
      modelProvider: 'local scripted tool-call fixture',
      nativeMandrelTransport: true,
      disposablePostgres: true,
      gooseExit,
      gooseCases: cases.length,
      gooseProtocol,
      scopedCanaryPersisted,
      foreignRowsUntouched,
      repeatWriteRefusedWithoutMutation,
      independentClaimAuditMatches: auditMatches,
      ...traces,
      publicationAuthority: 'controller',
    };
    await writeFile(join(report, 'mcp.json'), JSON.stringify(receipt, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
    requireCheck(gooseExit === 0 && scopedCanaryPersisted && foreignRowsUntouched && repeatWriteRefusedWithoutMutation &&
      auditMatches && traces.traceFilesChecked === cases.length * 2 && !traces.controllerCredentialInCallerOutput,
      'native Goose MCP qualification failed, inspect receipts');
  } finally {
    grants.clear();
    await remote.closeAll();
    await close(server);
  }
}

const [report] = process.argv.slice(2);
requireCheck(report, 'absolute private report path required');
try {
  await run(report);
} finally {
  await db.end();
}
