// The three tiers, enforced in code.
//
// persona.md tells Flowie about the tiers so it behaves sensibly. This file is
// why it *can't* misbehave: every tool is declared with a tier, the wrapper
// checks the tier against the caller's context before the handler runs, and the
// result is written to the audit table either way. The model never sees the
// check and cannot argue with it.
import { AsyncLocalStorage } from "node:async_hooks";
import { config } from "../config/flowie.config.js";
import { tool } from "@anthropic-ai/claude-agent-sdk";
import { log } from "./log.js";

export const TIER = {
  READ: "read",
  ACT: "act_report",
  PROPOSE: "propose_wait",
};

const RANK = { read: 0, act_report: 1, propose_wait: 2 };

/**
 * Who is asking, from where. Set once per incoming Teams message (or cron run)
 * and read by every tool underneath, so an audit row can always answer
 * "who caused this write?" without threading a parameter through the model.
 */
export const callContext = new AsyncLocalStorage();

export function currentContext() {
  return (
    callContext.getStore() || {
      actor: "unknown",
      conversationId: "none",
      source: "unknown",
      writesAllowed: false,
    }
  );
}

export function runWithContext(ctx, fn) {
  return callContext.run({ writesAllowed: true, ...ctx }, fn);
}

/** Text result in the shape the MCP tool protocol wants. */
export const text = (s) => ({ content: [{ type: "text", text: String(s) }] });
export const failure = (s) => ({ content: [{ type: "text", text: String(s) }], isError: true });

/** Reasons a write may be refused, as plain sentences the model can relay. */
function refusal(name, tier) {
  const ctx = currentContext();
  if (config.readOnly && RANK[tier] > 0) {
    return `Refused: ${name} is a ${tier} tool and Flowie is running in read-only mode (FLOWIE_READ_ONLY). Tell whoever asked; nothing was changed.`;
  }
  if (RANK[tier] > 0 && !ctx.writesAllowed) {
    return `Refused: ${name} is a ${tier} tool and this context is read-only (${ctx.source}). Nothing was changed.`;
  }
  return null;
}

/**
 * Declare a tool. Identical signature to the SDK's `tool()` plus the tier, and
 * every tool in tools/ goes through here — grep for `defineTool(` to audit the
 * complete list of things Flowie's hands can do.
 */
export function defineTool(name, tier, description, inputSchema, handler) {
  if (!RANK[tier] && RANK[tier] !== 0) throw new Error(`unknown tier ${tier} for ${name}`);
  const described = `[tier: ${tier}] ${description}`;

  return tool(name, described, inputSchema, async (args, extra) => {
    const ctx = currentContext();
    const started = Date.now();
    const no = refusal(name, tier);
    if (no) {
      recordAudit({ tool: name, tier, args, ok: false, result: no });
      return failure(no);
    }
    try {
      const out = await handler(args, extra);
      const summary = summarize(out);
      if (RANK[tier] > 0) recordAudit({ tool: name, tier, args, ok: true, result: summary });
      log.debug("tool.ok", { tool: name, tier, ms: Date.now() - started, actor: ctx.actor });
      return out;
    } catch (err) {
      const msg = `${name} failed: ${err.message}`;
      recordAudit({ tool: name, tier, args, ok: false, result: msg });
      log.warn("tool.fail", { tool: name, error: err.message });
      // Handing the model the real error keeps it honest — persona.md forbids
      // bluffing, which only works if it knows what broke.
      return failure(msg + "\nDo not guess at the result — say the call failed and what you were trying to do.");
    }
  });
}

function summarize(out) {
  const t = out?.content?.map((c) => c.text).filter(Boolean).join(" ") || "";
  return t.slice(0, 500);
}

// store.js imports tiers.js for TIER, so we resolve the audit sink lazily to
// keep the module graph acyclic.
let auditSink = null;
export function setAuditSink(fn) {
  auditSink = fn;
}
function recordAudit(row) {
  const ctx = currentContext();
  try {
    auditSink?.({
      actor: ctx.actor,
      conversationId: ctx.conversationId,
      source: ctx.source,
      ...row,
    });
  } catch (err) {
    log.error("audit.write_failed", { error: err.message });
  }
}
