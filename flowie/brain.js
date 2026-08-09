// The brain. One Agent SDK session per Teams conversation, the persona as the
// system prompt, the tools in tools/ as its only hands.
//
// Everything hard (judgment, drafting, extraction) is the model's job.
// Everything dangerous is a tool's job, and the tools enforce the tiers.
import fs from "node:fs";
import path from "node:path";
import { query } from "@anthropic-ai/claude-agent-sdk";
import { config, ROOT, findClient } from "./config/flowie.config.js";
import { tools, toolNames } from "./tools/index.js";
import { loadSkill } from "./tools/skills.js";
import * as store from "./store.js";
import * as spend from "./lib/spend.js";
import { runWithContext, currentContext } from "./lib/tiers.js";
import { log } from "./lib/log.js";

const PERSONA = fs.readFileSync(path.join(ROOT, "persona.md"), "utf8");
const ALLOWED = toolNames();
const ALLOWED_SET = new Set(ALLOWED);

/**
 * The permission layer, one level above the tiers.
 *
 * We deliberately do NOT run with permissionMode "bypassPermissions": that maps
 * to --dangerously-skip-permissions, which grants everything and refuses to run
 * as root (a nasty surprise on a fresh VPS). Instead every tool call is checked
 * against the registry here — Flowie's own tools are allowed and the tier rules
 * inside them do the real work; anything else is denied and audited.
 *
 * In practice nothing else should ever appear, because the brain also runs with
 * tools: []. If something does, that is worth knowing about.
 */
export async function canUseTool(toolName, input) {
  if (ALLOWED_SET.has(toolName)) {
    log.debug("tool.allowed", { tool: toolName });
    return { behavior: "allow", updatedInput: input };
  }
  const ctx = currentContext();
  log.warn("tool.denied", { tool: toolName, actor: ctx.actor });
  store.audit({
    actor: ctx.actor,
    source: ctx.source,
    conversationId: ctx.conversationId,
    tool: toolName,
    tier: "denied",
    args: input,
    ok: false,
    result: "not one of Flowie's tools — denied at the permission layer",
  });
  return {
    behavior: "deny",
    message: `${toolName} is not one of Flowie's tools. Only the raid, graph, attio, propose, dns, memory and skills tools exist.`,
  };
}

/** Opus for the owner and for the daily brief; Sonnet for everything else. */
export function pickModel({ actor, isChannel, deep }) {
  if (deep) return config.models.deep;
  const person = config.team.find((p) => p.key === String(actor || "").toLowerCase() || p.name === actor);
  if (person?.deepModel && !isChannel) return config.models.deep;
  return config.models.default;
}

/** Which client is this conversation about? Drives which memory notes load. */
export function scopesFor({ conversationId, text: body }) {
  const scopes = [];
  const byChannel = config.clients.find((c) => conversationId?.includes(c.teamsChannelId));
  if (byChannel) scopes.push(byChannel.key);
  for (const word of String(body || "").split(/[^\p{L}\p{N}.-]+/u)) {
    if (word.length < 3) continue;
    const c = findClient(word);
    if (c && !scopes.includes(c.key)) scopes.push(c.key);
  }
  return scopes;
}

function contextBlock({ conversationId, actor, isChannel, scopes }) {
  const memory = store.recall(scopes);
  const pending = store.pendingProposals(conversationId);
  const parts = [
    `## Right now`,
    `Time: ${new Date().toLocaleString("en-GB", { timeZone: config.timezone })} (${config.timezone})`,
    `Speaking with: ${actor}${isChannel ? " (in a channel — others are reading)" : " (direct message)"}`,
    scopes.length ? `Likely client(s) in play: ${scopes.join(", ")}` : null,
  ].filter(Boolean);

  if (memory.length) {
    parts.push(
      `\n## Your memory notes`,
      ...memory.map((n) => `- (${n.created_at.slice(0, 10)}) [${n.scope}] ${n.note}`)
    );
  }
  if (pending.length) {
    parts.push(
      `\n## Waiting on approval in this thread`,
      ...pending.map((p) => `- ${p.summary} (proposal ${p.id}, asked by ${p.requested_by})`)
    );
  }
  const history = store.history(conversationId);
  if (history) parts.push(`\n## Recent thread`, history);
  return parts.join("\n");
}

/**
 * Run one turn through the model.
 * Resumes the conversation's session when there is one; falls back to a fresh
 * session (with the thread replayed in the prompt) if the session is gone.
 */
async function run({ prompt, systemPrompt, conversationId, model, maxTurns = config.maxTurns, resume = true }) {
  const attempt = async (resumeId) => {
    const result = query({
      prompt,
      options: {
        systemPrompt,
        model,
        mcpServers: tools,
        // Deliberately NO allowedTools: a bare name there auto-approves the
        // tool before canUseTool is consulted, which would make the allowlist
        // below dead code. Letting every call fall through to the callback is
        // what makes it a real gate.
        //
        // No Bash, no Read, no Write, no WebFetch either. Flowie's only hands
        // are the MCP tools above — a Teams message cannot reach the VPS
        // filesystem or shell.
        tools: [],
        maxTurns,
        canUseTool, // allowlist; the tier rules inside each tool do the rest
        settingSources: [], // ignore any ~/.claude config on the box
        ...(resumeId ? { resume: resumeId } : {}),
      },
    });

    let answer = "";
    let sessionId = null;
    let cost = 0;
    for await (const msg of result) {
      if (msg.session_id) sessionId = msg.session_id;
      if (msg.type === "result") {
        cost = msg.total_cost_usd || 0;
        answer = msg.subtype === "success" ? msg.result : "";
        if (msg.subtype !== "success") {
          log.warn("brain.result_error", { subtype: msg.subtype, conversationId });
        }
      }
    }
    return { answer, sessionId, cost };
  };

  const existing = resume && conversationId ? store.getSession(conversationId) : null;
  try {
    const out = await attempt(existing);
    if (conversationId && out.sessionId) store.setSession(conversationId, out.sessionId);
    return out;
  } catch (err) {
    if (existing) {
      // A resumed session can vanish (box rebuilt, transcript pruned). Start clean.
      log.warn("brain.resume_failed", { conversationId, error: err.message });
      store.clearSession(conversationId);
      const out = await attempt(null);
      if (conversationId && out.sessionId) store.setSession(conversationId, out.sessionId);
      return out;
    }
    throw err;
  }
}

/** Charge the day's budget and hand back a warning line if one is due. */
function settleCost(cost) {
  const state = spend.record(cost);
  return state.shouldWarn ? spend.warningText(state) : null;
}

/**
 * Handle one incoming Teams message.
 * @returns {Promise<{text: string, budgetWarning: string|null}>}
 */
export async function handleMessage({ text, user, conversationId, isChannel, actorIdentity }) {
  const budget = spend.check();
  if (budget.level === "exhausted") {
    return { text: spend.warningText(budget), budgetWarning: null };
  }

  const scopes = scopesFor({ conversationId, text });
  const systemPrompt =
    PERSONA + "\n\n" + contextBlock({ conversationId, actor: user, isChannel, scopes });
  const model = pickModel({ actor: user, isChannel });

  const started = Date.now();
  const { answer, cost } = await runWithContext(
    {
      actor: user,
      actorIdentity,
      conversationId,
      source: isChannel ? "teams-channel" : "teams-dm",
      writesAllowed: true,
      scopes,
    },
    () =>
      run({
        prompt: `[${user}]: ${text}`,
        systemPrompt,
        conversationId,
        model,
      })
  );

  const reply = answer?.trim() || "I got that but produced nothing to say — that's a bug on my side, not a decision.";
  store.remember(conversationId, user, text, reply);
  log.info("brain.turn", { conversationId, actor: user, model, ms: Date.now() - started, usd: cost });

  return { text: reply, budgetWarning: settleCost(cost) };
}

/**
 * Run a rubric from skills/. The same call serves "Flowie, run the brief" and
 * the 07:30 cron — that is the whole point of the fleet-as-skills design.
 */
export async function runSkill(name, { input = "", source = "cron", actor = "flowie", conversationId } = {}) {
  const skill = loadSkill(name);
  const convo = conversationId || `skill:${skill.name}`;
  const budget = spend.check();
  if (budget.level === "exhausted") return spend.warningText(budget);

  const systemPrompt = [
    PERSONA,
    `\n## You are running the "${skill.name}" rubric`,
    `Follow it exactly. Produce the output it specifies and nothing else — no preamble, no sign-off.`,
    `Time: ${new Date().toLocaleString("en-GB", { timeZone: config.timezone })} (${config.timezone})`,
    `\n---\n${skill.body}`,
  ].join("\n");

  const started = Date.now();
  const { answer, cost } = await runWithContext(
    { actor, conversationId: convo, source: `skill:${skill.name}:${source}`, writesAllowed: true },
    () =>
      run({
        prompt: input ? `Run the ${skill.name} rubric. Input: ${input}` : `Run the ${skill.name} rubric now.`,
        systemPrompt,
        conversationId: convo,
        model: skill.name === "command-center" ? config.models.deep : config.models.default,
        // Rubrics do more digging than a chat turn, so give them more rope.
        maxTurns: Math.max(config.maxTurns, 25),
        resume: false, // each run starts clean; the rubric is the memory
      })
  );

  settleCost(cost);
  log.info("skill.run", { skill: skill.name, source, ms: Date.now() - started, usd: cost });
  store.audit({
    actor,
    source,
    conversationId: convo,
    tool: `skill.${skill.name}`,
    tier: skill.tier,
    args: { input },
    ok: !!answer,
    result: (answer || "").slice(0, 500),
  });
  return answer?.trim() || `The ${skill.name} rubric produced no output.`;
}
