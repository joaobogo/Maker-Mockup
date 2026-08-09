// Every test runs against fixtures and a throwaway database.
process.env.MOCK = "1";
process.env.NODE_ENV = "test";
process.env.TENANT_ID = process.env.TENANT_ID || "tenant-taasflow";
process.env.APPROVERS = process.env.APPROVERS || "aad-john,Fabiana";
process.env.GRAPH_MAILBOX = process.env.GRAPH_MAILBOX || "ops@taasflow.com";
process.env.ATTIO_API_KEY = process.env.ATTIO_API_KEY || "mock";
process.env.KNOWLEDGE_DRIVE_ID = process.env.KNOWLEDGE_DRIVE_ID || "mock-drive";

import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// A fresh SQLite file per test process, removed on exit.
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "flowie-test-"));
process.env.DB_PATH = path.join(dir, "test.db");
process.on("exit", () => fs.rmSync(dir, { recursive: true, force: true }));

/**
 * Call an MCP tool the way the model would: arguments go through the tool's own
 * zod schema first, so defaults and validation behave as they do in production.
 */
export function callTool(server, name, args = {}, extra = {}) {
  const registered = server.instance._registeredTools[name];
  if (!registered) throw new Error(`no tool "${name}" (have: ${Object.keys(server.instance._registeredTools).join(", ")})`);
  const parsed = registered.inputSchema?.parse ? registered.inputSchema.parse(args) : args;
  return registered.handler(parsed, extra);
}

export const textOf = (result) => result.content.map((c) => c.text).join("\n");

export function toolNamesOf(server) {
  return Object.keys(server.instance._registeredTools);
}

/** A Teams activity, close enough to the real thing for the handlers. */
export function activity(overrides = {}) {
  return {
    type: "message",
    id: "act-1",
    text: "hello",
    from: { id: "user-1", name: "John", aadObjectId: "aad-john" },
    recipient: { id: "bot-1", name: "Flowie" },
    conversation: { id: "conv-1", conversationType: "personal" },
    channelId: "msteams",
    serviceUrl: "https://smba.trafficmanager.net/br/",
    channelData: { tenant: { id: "tenant-taasflow" } },
    ...overrides,
  };
}
