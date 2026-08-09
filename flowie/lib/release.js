// ─────────────────────────────────────────────────────────────────────────────
// THE ONLY CODE IN THIS REPO THAT SENDS ANYTHING TO A CLIENT.
//
// It is not a tool, it is not registered with any MCP server, and nothing under
// tools/ imports it. The model cannot reach this function; it can only create a
// proposal and wait. server.js calls releaseProposal() from the reaction /
// card-action handler, after checking that the human who approved is on the
// approver list.
//
// If you ever find yourself importing this from tools/, you have removed the
// guardrail the whole design rests on.
// ─────────────────────────────────────────────────────────────────────────────
import { config, isApprover } from "../config/flowie.config.js";
import { graphToken } from "./graph.js";
import { fetchJson } from "./http.js";
import { log } from "./log.js";
import * as store from "../store.js";

export class ReleaseRefused extends Error {}

/**
 * @param {string} proposalId
 * @param {{aadObjectId?:string,name?:string,email?:string,id?:string}} approver
 * @param {"approve"|"reject"} decision
 */
export async function releaseProposal(proposalId, approver, decision = "approve") {
  const proposal = store.getProposal(proposalId);
  if (!proposal) throw new ReleaseRefused(`No proposal ${proposalId}.`);
  if (proposal.status !== "pending") {
    throw new ReleaseRefused(`Proposal ${proposalId} is already ${proposal.status}.`);
  }
  if (!isApprover(approver)) {
    const who = approver?.name || approver?.aadObjectId || "unknown";
    store.audit({
      actor: who,
      source: "approval",
      conversationId: proposal.conversation_id,
      tool: "release.refused",
      tier: "propose_wait",
      args: { proposalId },
      ok: false,
      result: `${who} is not on the approver list`,
    });
    throw new ReleaseRefused(
      `${who} is not on the approver list, so that 👍 doesn't release anything. Still waiting on an approver.`
    );
  }

  const who = approver.name || approver.email || approver.aadObjectId;

  if (decision === "reject") {
    const rejected = store.decideProposal(proposalId, "rejected", who);
    if (!rejected) throw new ReleaseRefused(`Proposal ${proposalId} was already decided.`);
    store.audit({
      actor: who,
      source: "approval",
      conversationId: proposal.conversation_id,
      tool: "release.reject",
      tier: "propose_wait",
      args: { proposalId },
      ok: true,
      result: "rejected",
    });
    return { status: "rejected", proposal: rejected };
  }

  // Claim the proposal BEFORE sending: if two approvers click at once, exactly
  // one wins the UPDATE and only that one reaches the send below.
  const claimed = store.decideProposal(proposalId, "approved", who);
  if (!claimed) throw new ReleaseRefused(`Proposal ${proposalId} was already decided.`);

  try {
    const result = await performSend(claimed);
    store.audit({
      actor: who,
      source: "approval",
      conversationId: claimed.conversation_id,
      tool: "release.send",
      tier: "propose_wait",
      args: { proposalId, to: claimed.payload.to, subject: claimed.payload.subject },
      ok: true,
      result: `sent (${result.mode})`,
    });
    log.info("release.sent", { proposalId, approver: who, mode: result.mode });
    return { status: "approved", proposal: claimed, ...result };
  } catch (err) {
    // Put it back so a retry is possible, and leave the failure in the audit.
    store.db.prepare(`UPDATE proposals SET status='pending', decided_by=NULL, decided_at=NULL WHERE id=?`).run(proposalId);
    store.audit({
      actor: who,
      source: "approval",
      conversationId: claimed.conversation_id,
      tool: "release.send",
      tier: "propose_wait",
      args: { proposalId },
      ok: false,
      result: err.message,
    });
    throw err;
  }
}

async function performSend(proposal) {
  if (proposal.kind !== "mail_draft") throw new Error(`Cannot release unknown proposal kind ${proposal.kind}`);
  const draftId = proposal.payload.draftId;
  if (!draftId) throw new Error("Proposal has no draftId to send");

  if (config.mock) return { mode: "mock", draftId };

  const token = await graphToken();
  const mailbox = encodeURIComponent(config.graph.mailbox);
  await fetchJson(`https://graph.microsoft.com/v1.0/users/${mailbox}/messages/${draftId}/send`, {
    method: "POST",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    retries: 1,
  });
  return { mode: "graph", draftId };
}
