// Flowie's own memory. The persona tells it to write a line whenever something
// changes; this is where those lines go, and how they come back.
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text, currentContext } from "../lib/tiers.js";
import * as store from "../store.js";
import { config } from "../config/flowie.config.js";

export const memoryTools = createSdkMcpServer({
  name: "memory",
  version: "2.0.0",
  instructions:
    "Durable notes across conversations. Scope them to a client key where possible so the right notes come back " +
    "the next time that client is discussed.",
  tools: [
    defineTool(
      "remember",
      TIER.ACT,
      "Write one line to memory after something changed or was decided. Keep it factual and dated by itself.",
      {
        note: z.string().max(500),
        scope: z.string().default("general").describe("client key or topic, e.g. 'highlander'"),
      },
      async ({ note, scope }) => {
        const ctx = currentContext();
        const id = store.addNote({ scope, note, author: ctx.actor, conversationId: ctx.conversationId });
        return text(`Noted (#${id}, scope ${scope}).`);
      }
    ),

    defineTool(
      "recall",
      TIER.READ,
      "Read back memory notes for a scope.",
      { scope: z.string().optional(), limit: z.number().int().min(1).max(50).default(15) },
      async ({ scope, limit }) => {
        const rows = store.notes(scope, limit);
        if (!rows.length) return text(scope ? `No notes for ${scope}.` : "No notes yet.");
        return text(rows.map((r) => `${r.created_at.slice(0, 10)} [${r.scope}] ${r.note}`).join("\n"));
      }
    ),

    defineTool(
      "audit_trail",
      TIER.READ,
      "What Flowie has actually done recently (every write, with who asked). Use when someone asks 'why did you do that?'.",
      { limit: z.number().int().min(1).max(50).default(20) },
      async ({ limit }) => {
        const rows = store.recentAudit(limit);
        if (!rows.length) return text("No writes recorded yet.");
        return text(
          rows
            .map((r) => `${r.ts.slice(0, 19)} ${r.ok ? "ok " : "FAIL"} ${r.tool} (${r.tier}) — asked by ${r.actor}: ${r.result}`)
            .join("\n")
        );
      }
    ),

    defineTool(
      "roster",
      TIER.READ,
      "The client roster and the team list from config/ — names, domains, channels, owners.",
      {},
      async () => text(JSON.stringify({ clients: config.clients, team: config.team }, null, 2))
    ),
  ],
});
