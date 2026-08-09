// Adaptive Cards. Only one card really matters — the approval card — but it
// matters a lot: it is the visible half of the propose→approve→release path.
import { config } from "../config/flowie.config.js";

const CARD = "application/vnd.microsoft.card.adaptive";

export function attachment(card) {
  return { contentType: CARD, content: card };
}

/** The "ready to send — 👍 to approve" card. */
export function proposalCard(proposal) {
  const p = proposal.payload || {};
  const facts = [
    { title: "To", value: (p.to || []).join(", ") || "—" },
    ...(p.cc?.length ? [{ title: "Cc", value: p.cc.join(", ") }] : []),
    { title: "Subject", value: p.subject || "—" },
    { title: "Requested by", value: proposal.requested_by || proposal.requestedBy || "—" },
  ];
  return {
    type: "AdaptiveCard",
    $schema: "http://adaptivecards.io/schemas/adaptive-card.json",
    version: "1.5",
    body: [
      {
        type: "TextBlock",
        text: "Ready to send — approve to release",
        weight: "Bolder",
        size: "Medium",
        wrap: true,
      },
      { type: "FactSet", facts },
      {
        type: "TextBlock",
        text: proposal.summary || "",
        wrap: true,
        spacing: "Medium",
      },
      {
        type: "TextBlock",
        text: preview(p.body),
        wrap: true,
        isSubtle: true,
        fontType: "Monospace",
        spacing: "Small",
      },
      {
        type: "TextBlock",
        text: `React 👍 to this message, or use the buttons. Only ${
          config.approvers.length ? "an approver" : "an approver (none configured yet)"
        } can release it.`,
        wrap: true,
        isSubtle: true,
        size: "Small",
      },
    ],
    actions: [
      { type: "Action.Submit", title: "Approve & send", data: { flowie: "approve", proposalId: proposal.id } },
      { type: "Action.Submit", title: "Reject", data: { flowie: "reject", proposalId: proposal.id } },
    ],
  };
}

/** Shown after a decision so the thread carries the outcome, not just the ask. */
export function decisionCard(proposal, verdict, who) {
  return {
    type: "AdaptiveCard",
    $schema: "http://adaptivecards.io/schemas/adaptive-card.json",
    version: "1.5",
    body: [
      {
        type: "TextBlock",
        text: verdict === "approved" ? "Sent ✅" : "Not sent ❌",
        weight: "Bolder",
        wrap: true,
      },
      {
        type: "TextBlock",
        text: `${proposal.summary}\n\n${verdict === "approved" ? "Released by" : "Rejected by"} ${who} · ${new Date().toISOString()}`,
        wrap: true,
        isSubtle: true,
      },
    ],
  };
}

function preview(body = "") {
  const plain = String(body)
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/p>/gi, "\n\n")
    .replace(/<[^>]+>/g, "")
    .trim();
  return plain.length > 900 ? plain.slice(0, 900) + "\n… (truncated — full text is in the draft)" : plain;
}
