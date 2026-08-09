// Attio — the CRM side of Flowie's memory.
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text, currentContext } from "../lib/tiers.js";
import * as attio from "../lib/attio.js";
import { findClient } from "../config/flowie.config.js";

const Object_ = z.enum(["companies", "people", "deals"]).default("companies");

export const attioTools = createSdkMcpServer({
  name: "attio",
  version: "2.0.0",
  instructions: "Attio CRM. Look records up before writing to them; never invent a record id.",
  tools: [
    defineTool(
      "find_record",
      TIER.READ,
      "Find CRM records by name or domain. Returns ids you need for the write tools.",
      { object: Object_, query: z.string(), limit: z.number().int().min(1).max(20).default(5) },
      async ({ object, query, limit }) => {
        const client = findClient(query);
        const records = await attio.findRecord(object, client?.name || query, limit);
        if (!records.length) return text(`No ${object} in Attio matched "${query}".`);
        return text(JSON.stringify(records, null, 2));
      }
    ),

    defineTool(
      "call_notes",
      TIER.READ,
      "Read the notes already on a record, newest first.",
      { object: Object_, recordId: z.string() },
      async ({ object, recordId }) => {
        const record = await attio.getRecord(object, recordId);
        if (!record) return text(`No ${object} record ${recordId}.`);
        return text(JSON.stringify(record, null, 2));
      }
    ),

    defineTool(
      "record_activity",
      TIER.ACT,
      "Log what happened (a call, a reply, a decision) as a dated note on a CRM record. Report what you logged.",
      {
        object: Object_,
        recordId: z.string(),
        summary: z.string(),
        kind: z.enum(["call", "email", "meeting", "note", "decision"]).default("note"),
      },
      async ({ object, recordId, summary, kind }) => {
        const ctx = currentContext();
        const note = await attio.recordActivity({
          object,
          recordId,
          kind,
          summary: `${summary}\n\n— logged by Flowie at the request of ${ctx.actor}`,
        });
        return text(`Logged a ${kind} note on ${object}/${recordId} (note ${note.id}).`);
      }
    ),

    defineTool(
      "create_task",
      TIER.ACT,
      "Create an Attio task, optionally linked to a record and with a deadline. Report it afterwards.",
      {
        content: z.string(),
        deadline: z.string().optional().describe("ISO datetime"),
        object: Object_,
        recordId: z.string().optional(),
        assignees: z.array(z.string()).default([]).describe("Attio workspace member ids"),
      },
      async ({ content, deadline, object, recordId, assignees }) => {
        const task = await attio.createTask({ content, deadline, object, recordId, assignees });
        return text(`Created Attio task ${task.id}: "${content}"${deadline ? ` due ${deadline}` : ""}.`);
      }
    ),

    defineTool(
      "list_tasks",
      TIER.READ,
      "List open Attio tasks.",
      { limit: z.number().int().min(1).max(50).default(25) },
      async ({ limit }) => {
        const tasks = await attio.listTasks({ limit });
        return text(tasks.length ? JSON.stringify(tasks, null, 2) : "No Attio tasks.");
      }
    ),
  ],
});
