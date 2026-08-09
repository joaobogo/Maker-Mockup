// The Teams end of Flowie. Receives activities, hands them to the brain,
// speaks back — and owns the one privileged action in the system: releasing an
// approved draft.
import express from "express";
import {
  CloudAdapter,
  ConfigurationBotFrameworkAuthentication,
  ConfigurationServiceClientCredentialFactory,
} from "botbuilder";
import { config, isAllowedTenant, isApprover } from "./config/flowie.config.js";
import { handleMessage } from "./brain.js";
import * as store from "./store.js";
import { registerSender } from "./lib/messaging.js";
import { releaseProposal, ReleaseRefused } from "./lib/release.js";
import { proposalCard, decisionCard, attachment } from "./lib/cards.js";
import { log } from "./lib/log.js";

// With credentials, botbuilder validates the Bot Framework JWT on every
// request — never turn that off. Without them we can still boot for local
// development, but only in mock mode: an unauthenticated /api/messages on a
// real box would let anyone on the internet talk to Flowie's tools.
const hasCredentials = !!(process.env.MicrosoftAppId && process.env.MicrosoftAppPassword);
if (!hasCredentials && !config.mock) {
  throw new Error(
    "MicrosoftAppId/MicrosoftAppPassword are missing. Set them (see .env.example, then `npm run doctor`), " +
      "or run with MOCK=1 for local development."
  );
}
if (!hasCredentials) {
  log.warn("auth.disabled", { reason: "mock mode, no app credentials — do not expose this port" });
}

const credentialsFactory = new ConfigurationServiceClientCredentialFactory(
  hasCredentials
    ? {
        MicrosoftAppId: process.env.MicrosoftAppId,
        MicrosoftAppPassword: process.env.MicrosoftAppPassword,
        MicrosoftAppType: process.env.MicrosoftAppType || "SingleTenant",
        MicrosoftAppTenantId: process.env.MicrosoftAppTenantId || process.env.TENANT_ID,
      }
    : { MicrosoftAppId: "", MicrosoftAppPassword: "", MicrosoftAppType: "MultiTenant" }
);
const auth = new ConfigurationBotFrameworkAuthentication({}, credentialsFactory);
export const adapter = new CloudAdapter(auth);

adapter.onTurnError = async (ctx, error) => {
  log.error("turn.error", { error: error.message, stack: error.stack?.split("\n").slice(0, 4) });
  try {
    await ctx.sendActivity("Something broke on my side — I haven't done anything. The error is in my logs.");
  } catch {
    /* the channel itself is unhappy; the log entry is what we have */
  }
};

// ── speaking first: proactive sends through stored conversation references ───

async function toConversation(conversationId, activity) {
  const ref = store.getRef(conversationId);
  if (!ref) throw new Error(`No conversation reference for ${conversationId} — someone must message Flowie once first.`);
  let sentId = null;
  await adapter.continueConversationAsync(config.appId, ref, async (ctx) => {
    const res = await ctx.sendActivity(activity);
    sentId = res?.id ?? null;
  });
  return { id: sentId };
}

registerSender({
  toConversation,
  toKey: async (key, activity) => {
    const ref = store.getRef(key);
    if (!ref) throw new Error(`No conversation reference saved under "${key}" — DM Flowie once from that account/channel.`);
    return toConversation(ref.conversation.id, activity);
  },
});

// ── one queue per conversation, so two fast messages can't interleave ────────

const queues = new Map();
function enqueue(conversationId, job) {
  const prev = queues.get(conversationId) || Promise.resolve();
  const next = prev.then(job, job).catch((err) => log.error("queue.error", { error: err.message }));
  queues.set(conversationId, next);
  next.finally(() => {
    if (queues.get(conversationId) === next) queues.delete(conversationId);
  });
  return next;
}

// ── activity handling ────────────────────────────────────────────────────────

const stripMention = (activity) => {
  const text = activity.text || "";
  const mentions = (activity.entities || []).filter((e) => e.type === "mention");
  return mentions
    .reduce((t, m) => t.replace(m.text || "", ""), text)
    .replace(/<at>.*?<\/at>/g, "")
    .trim();
};

async function onMessage(ctx) {
  const activity = ctx.activity;
  if (!activity.conversation?.id) {
    log.warn("activity.malformed", { from: activity.from?.name });
    return;
  }
  const conversationId = activity.conversation.id;
  const isChannel = !!activity.channelData?.teamsChannelId || activity.conversation?.conversationType === "channel";
  const user = activity.from?.name || activity.from?.aadObjectId || "someone";

  // A card button posts a message activity with a value and no text.
  if (activity.value?.flowie) {
    return handleCardAction(ctx, activity.value);
  }

  const text = stripMention(activity);
  if (!text) {
    await ctx.sendActivity("I'm here — what do you need?");
    return;
  }

  // Remember how to reach this conversation later (the heartbeat depends on it),
  // keyed by id and, for known teammates, by their short key.
  const person = config.team.find(
    (p) =>
      (p.aad && p.aad === activity.from?.aadObjectId) ||
      p.name?.toLowerCase() === String(activity.from?.name || "").toLowerCase()
  );
  store.saveRef(activity, person?.key);

  await ctx.sendActivities([{ type: "typing" }]);

  // Answer out-of-band: a real answer can take longer than the channel will
  // hold the HTTP turn open, so we ack now and reply through the reference.
  enqueue(conversationId, async () => {
    const typing = setInterval(
      () => toConversation(conversationId, { type: "typing" }).catch(() => {}),
      6000
    );
    try {
      const reply = await handleMessage({
        text,
        user,
        conversationId,
        isChannel,
        actorIdentity: activity.from,
      });
      clearInterval(typing);
      await toConversation(conversationId, { text: reply.text });
      if (reply.budgetWarning) {
        await toKeySafe(config.owner, { text: reply.budgetWarning });
      }
    } catch (err) {
      clearInterval(typing);
      log.error("message.failed", { error: err.message, conversationId });
      await toConversation(conversationId, {
        text: `I couldn't finish that: ${err.message}. Nothing was changed.`,
      }).catch(() => {});
    }
  });
}

async function toKeySafe(key, activity) {
  try {
    const ref = store.getRef(key);
    if (ref) await toConversation(ref.conversation.id, activity);
  } catch (err) {
    log.warn("proactive.failed", { key, error: err.message });
  }
}

/** 👍 on a proposal card. The only path to a client-facing send. */
async function onReaction(ctx) {
  const activity = ctx.activity;
  const added = activity.reactionsAdded || [];
  if (!added.some((r) => ["like", "heart", "thumbsup", "+1"].includes(String(r.type).toLowerCase()))) return;

  const proposal = store.proposalByActivity(activity.replyToId);
  if (!proposal) return; // a 👍 on an ordinary message — not our business

  await decide(ctx, proposal, "approve", activity.from);
}

async function handleCardAction(ctx, value) {
  const proposal = store.getProposal(value.proposalId);
  if (!proposal) {
    await ctx.sendActivity("That proposal is gone — nothing was sent.");
    return;
  }
  await decide(ctx, proposal, value.flowie === "reject" ? "reject" : "approve", ctx.activity.from);
}

async function decide(ctx, proposal, decision, from) {
  const who = from?.name || from?.aadObjectId || "someone";
  try {
    const result = await releaseProposal(proposal.id, from, decision);
    await ctx.sendActivity({
      attachments: [attachment(decisionCard(proposal, result.status, who))],
      text:
        result.status === "approved"
          ? `Sent — "${proposal.payload.subject}" to ${proposal.payload.to?.join(", ")}, released by ${who}.`
          : `Not sent — ${who} rejected it. The draft is still in the mailbox.`,
    });
    store.addNote({
      scope: "general",
      note:
        result.status === "approved"
          ? `Sent "${proposal.payload.subject}" to ${proposal.payload.to?.join(", ")} after ${who} approved.`
          : `${who} rejected the draft "${proposal.payload.subject}".`,
      author: who,
      conversationId: proposal.conversation_id,
    });
  } catch (err) {
    if (err instanceof ReleaseRefused) {
      await ctx.sendActivity(err.message);
      return;
    }
    log.error("release.failed", { error: err.message, proposal: proposal.id });
    await ctx.sendActivity(`The send failed: ${err.message}. The proposal is still pending — try 👍 again.`);
  }
}

async function onConversationUpdate(ctx) {
  const added = ctx.activity.membersAdded || [];
  if (!added.some((m) => m.id === ctx.activity.recipient?.id)) return;
  store.saveRef(ctx.activity);
  await ctx.sendActivity(
    [
      "Hi — I'm Flowie.",
      "",
      "Ask me things (`what's open for Highlander?`, `prep me for the ESL call`, `who owns the DNS migration?`).",
      "Give me work (`add X to the RAID, due Friday`) and I'll do it and tell you exactly what I did.",
      "Anything that leaves the company I draft and hold — you approve it with 👍 before it goes.",
    ].join("\n")
  );
}

// ── HTTP ─────────────────────────────────────────────────────────────────────

export const app = express();
app.use(express.json({ limit: "1mb" }));

app.get("/healthz", (_req, res) => {
  const spend = store.spendToday();
  res.json({
    ok: true,
    name: config.name,
    mock: config.mock,
    readOnly: config.readOnly,
    conversations: store.listRefs().length,
    pendingProposals: store.pendingProposals(null).length,
    spendTodayUsd: Number(spend.usd.toFixed(4)),
  });
});

app.post("/api/messages", (req, res) =>
  adapter.process(req, res, async (ctx) => {
    if (!isAllowedTenant(ctx.activity)) {
      log.warn("tenant.rejected", { tenant: ctx.activity?.channelData?.tenant?.id, from: ctx.activity?.from?.name });
      return; // silently drop: outside taasflow.com
    }
    switch (ctx.activity.type) {
      case "message":
        return onMessage(ctx);
      case "messageReaction":
        return onReaction(ctx);
      case "conversationUpdate":
        return onConversationUpdate(ctx);
      default:
        return;
    }
  })
);

if (process.env.NODE_ENV !== "test") {
  app.listen(config.port, () => {
    log.info("flowie.listening", {
      port: config.port,
      mock: config.mock,
      readOnly: config.readOnly,
      approvers: config.approvers.length,
    });
    if (!config.approvers.length) {
      log.warn("no_approvers", { hint: "APPROVERS is empty — no 👍 can release a send until you set it" });
    }
  });

  // The heartbeat lives in this process so it can speak through the same
  // adapter (and so there is one Flowie, not two).
  if (process.env.ENABLE_CRON !== "0") {
    const { schedule } = await import("./cron.js");
    schedule();
  }
}

export { isApprover, proposalCard };
