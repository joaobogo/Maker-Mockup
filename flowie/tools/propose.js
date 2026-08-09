// propose + wait.
//
// This is the whole of Flowie's client-facing power: it can put a card in the
// channel that says "ready to send". The send itself happens in lib/release.js,
// triggered by a human's 👍 — and this file cannot import it.
import { randomUUID } from "node:crypto";
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text, currentContext } from "../lib/tiers.js";
import * as store from "../store.js";
import { proposalCard, attachment } from "../lib/cards.js";
import { sendToConversation } from "../lib/messaging.js";
import { getMessage } from "../lib/graph.js";

export const proposeTools = createSdkMcpServer({
  name: "propose",
  version: "2.0.0",
  instructions:
    "Anything that leaves the company goes through here. You create the proposal; a human approves it. " +
    "Never claim something was sent — say it is waiting for a 👍.",
  tools: [
    defineTool(
      "propose_send",
      TIER.PROPOSE,
      "Offer an existing DRAFT for release. Posts an approval card in this conversation and returns immediately. The mail is NOT sent until an approver reacts 👍 or clicks Approve.",
      {
        draftId: z.string().describe("id returned by graph create_draft"),
        summary: z.string().describe("one line: what this email does and why it is ready"),
      },
      async ({ draftId, summary }) => {
        const ctx = currentContext();
        const draft = await getMessage(draftId).catch(() => null);
        if (!draft) {
          return text(`No draft ${draftId} in the mailbox — create it with create_draft first. Nothing proposed.`);
        }
        const id = randomUUID();
        const proposal = store.createProposal({
          id,
          kind: "mail_draft",
          summary,
          payload: {
            draftId,
            subject: draft.subject,
            to: (draft.toRecipients || []).map((r) => r.emailAddress?.address).filter(Boolean),
            cc: (draft.ccRecipients || []).map((r) => r.emailAddress?.address).filter(Boolean),
            body: draft.body?.content || "",
          },
          requestedBy: ctx.actor,
          conversationId: ctx.conversationId,
        });

        const sent = await sendToConversation(ctx.conversationId, {
          attachments: [attachment(proposalCard(proposal))],
          text: `Ready to send — 👍 to approve. (${summary})`,
        });
        if (sent.id) store.attachProposalActivity(id, sent.id);

        return text(
          `Proposal ${id} posted${sent.delivered ? "" : " (card could not be delivered — tell the user)"}. ` +
            `Waiting for an approver's 👍. Do not say it was sent.`
        );
      }
    ),

    defineTool(
      "pending",
      TIER.READ,
      "List proposals still waiting for approval in this conversation.",
      { all: z.boolean().default(false).describe("true = across every conversation") },
      async ({ all }) => {
        const ctx = currentContext();
        const rows = store.pendingProposals(all ? null : ctx.conversationId);
        if (!rows.length) return text("Nothing waiting for approval.");
        return text(
          rows
            .map((r) => `• ${r.id} — ${r.summary} (to ${r.payload.to?.join(", ")}, asked by ${r.requested_by})`)
            .join("\n")
        );
      }
    ),
  ],
});
