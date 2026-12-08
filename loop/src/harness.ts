import { childEnv } from './auth.js';
import { mcpEndpoint } from './board/mandrel.js';
import {
  CLAUDE_RUN_CONFIG as CR,
  CRITIC_CONFIG as C,
  GOOSE_RUN_CONFIG as G,
  PLAN_CONFIG as P,
  WORKER_CONFIG as W,
  type HARNESSES,
} from './config.js';
import type { LoopConfig } from './settings.js';

export type AgentHarness = (typeof HARNESSES)[number];
export type AgentRole = 'plan' | 'worker' | 'critic';

/** What the loop keeps from one headless agent run: its final text and reported cost (if any). */
export interface AgentResult {
  text: string;
  costUsd: number | null;
}

/** Concrete subprocess command for running one agent role under the configured harness. */
export interface AgentInvocation {
  bin: string;
  args: string[];
  env: NodeJS.ProcessEnv;
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

function tryParseJson(raw: string): unknown {
  const trimmed = raw.trim();
  if (!trimmed) return undefined;
  try {
    return JSON.parse(trimmed);
  } catch {
    // Goose or wrapper scripts may emit non-JSON diagnostic lines before the JSON payload.
    const firstBrace = trimmed.indexOf('{');
    const lastBrace = trimmed.lastIndexOf('}');
    if (firstBrace !== -1 && lastBrace > firstBrace) {
      try {
        return JSON.parse(trimmed.slice(firstBrace, lastBrace + 1));
      } catch {
        return undefined;
      }
    }
    return undefined;
  }
}

function claudeResultObject(parsed: unknown): Record<string, unknown> | null {
  if (Array.isArray(parsed)) {
    const hit = parsed.find((e) => isRecord(e) && e.type === CR.resultType);
    return hit ? (hit as Record<string, unknown>) : null;
  }
  return isRecord(parsed) ? parsed : null;
}

function extractGooseMessageText(message: Record<string, unknown>): string {
  const content = message.content;
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  const parts: string[] = [];
  for (const item of content) {
    if (typeof item === 'string') {
      parts.push(item);
    } else if (isRecord(item) && item.type === 'text' && typeof item.text === 'string') {
      parts.push(item.text);
    }
  }
  return parts.join('\n');
}

function parseGooseJson(parsed: unknown): AgentResult | null {
  if (!isRecord(parsed) || !Array.isArray(parsed.messages)) return null;
  const messages = parsed.messages.filter(isRecord);
  const assistantMessages = messages.filter((m) => m.role === 'assistant');
  let text = '';
  for (let i = assistantMessages.length - 1; i >= 0; i -= 1) {
    const candidate = extractGooseMessageText(assistantMessages[i]!);
    if (candidate.trim().length > 0) {
      text = candidate;
      break;
    }
  }
  const meta = isRecord(parsed.metadata) ? parsed.metadata : null;
  const cost = meta?.cost_usd;
  const costUsd = typeof cost === 'number' && Number.isFinite(cost) ? cost : null;
  return { text, costUsd };
}

/**
 * Parses headless agent stdout from either:
 * - Goose Dev Kit (`goose run --output-format json`): `{ messages: [...], metadata: { cost_usd?, ... } }`
 * - Claude Code (`claude --output-format json`): `{ type: 'result', result: '...', total_cost_usd?: ... }`
 * Anything else is returned unchanged as plain text with null cost.
 */
export function parseAgentResult(stdout: string): AgentResult {
  const parsed = tryParseJson(stdout);
  if (parsed === undefined) return { text: stdout, costUsd: null };

  const goose = parseGooseJson(parsed);
  if (goose !== null) return goose;

  const obj = claudeResultObject(parsed);
  if (!obj || typeof obj[CR.resultKey] !== 'string') return { text: stdout, costUsd: null };
  const cost = obj[CR.costKey];
  return {
    text: obj[CR.resultKey] as string,
    costUsd: typeof cost === 'number' && Number.isFinite(cost) ? cost : null,
  };
}

/** Resolves the binary path for the selected harness. */
export function resolveHarnessBin(harness: AgentHarness, env: NodeJS.ProcessEnv): string {
  if (harness === 'goose') return env[G.binEnv] || G.defaultBin;
  return env[P.binEnv] || P.defaultBin;
}

/** Per-run log prefix for the selected harness. */
export function harnessLogPrefix(harness: AgentHarness): string {
  return harness === 'goose' ? G.logPrefix : CR.logPrefix;
}

/**
 * Builds the subprocess binary, CLI arguments, and allow-listed environment for one agent run.
 * Prompts are always supplied on stdin (`-i -` for Goose, `-p` for Claude).
 */
export function buildAgentInvocation(
  role: AgentRole,
  config: LoopConfig,
  env: NodeJS.ProcessEnv,
  extraEnv: NodeJS.ProcessEnv = {},
): AgentInvocation {
  if (config.harness === 'claude') {
    const bin = resolveHarnessBin('claude', env);
    const args =
      role === 'plan'
        ? [...P.args]
        : role === 'worker'
          ? [
              W.args.print,
              W.args.permissionMode,
              config.worker.permissionMode,
              W.args.outputFormat,
              W.args.outputValue,
              W.args.model,
              config.models.worker,
            ]
          : [...C.args, C.permissionModeFlag, config.critic.permissionMode, C.modelFlag, config.models.critic];
    return {
      bin,
      args,
      env: { ...childEnv(env, 'claude'), ...extraEnv },
    };
  }

  const bin = resolveHarnessBin('goose', env);
  const args: string[] = [
    G.subcommand,
    G.instructionsFlag,
    G.stdinTarget,
    G.noSessionFlag,
    G.outputFormatFlag,
    G.outputFormat,
  ];
  if (config.goose.noProfile) args.push(G.noProfileFlag);

  if (role !== 'plan' && config.goose.builtins.length > 0) {
    args.push(G.builtinFlag, config.goose.builtins.join(','));
  }
  if (role !== 'plan' && config.goose.maxTurns !== undefined) {
    args.push(G.maxTurnsFlag, String(config.goose.maxTurns));
  }
  if (config.goose.mcpExtension) {
    args.push(G.httpExtensionFlag, mcpEndpoint(config.mandrel.url).href);
  }

  const provider =
    role === 'worker'
      ? (config.goose.workerProvider ?? config.goose.provider)
      : role === 'critic'
        ? (config.goose.criticProvider ?? config.goose.provider)
        : config.goose.provider;
  if (provider) args.push(G.providerFlag, provider);

  const model = role === 'critic' ? config.models.critic : config.models.worker;
  if (model) args.push(G.modelFlag, model);

  return {
    bin,
    args,
    env: {
      ...childEnv(env, 'goose'),
      [G.modeEnv]: config.goose.mode,
      [G.noColorEnv]: G.noColorValue,
      ...extraEnv,
    },
  };
}
