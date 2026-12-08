import { CLAUDE_RUN_CONFIG as R } from './config.js';
import { harnessLogPrefix, parseAgentResult, type AgentHarness, type AgentResult } from './harness.js';

/** What the loop keeps from one headless agent run: the text it always used, and the cost if reported. */
export type ClaudeResult = AgentResult;

/** Reports one finished agent run: its role, the punch it served, and its cost (null when not reported). */
export type CostSink = (role: string, punchId: string, costUsd: number | null) => void;

/**
 * Reads headless agent JSON stdout (Goose `goose run --output-format json` or Claude `claude --output-format json`).
 * Anything that is not a JSON result is returned unchanged as text, with no cost.
 */
export function parseClaudeResult(stdout: string): ClaudeResult {
  return parseAgentResult(stdout);
}

export const formatCost = (usd: number): string => `$${usd.toFixed(R.costDecimals)}`;

/** The one log line per run. */
export function costLine(role: string, punchId: string, costUsd: number | null, harness: AgentHarness = 'claude'): string {
  return `${harnessLogPrefix(harness)} role=${role} punch=${punchId} cost=${costUsd === null ? R.unknownCost : formatCost(costUsd)}`;
}

/** Sums the runs of one tick. */
export class CostTally {
  runs = 0;
  totalUsd = 0;
  add(costUsd: number | null): void {
    this.runs += 1;
    if (costUsd !== null) this.totalUsd += costUsd;
  }
}
