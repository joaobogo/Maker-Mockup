import "./helpers.js";
import { test } from "node:test";
import assert from "node:assert/strict";
import { callTool, textOf, toolNamesOf } from "./helpers.js";
import { runWithContext, TIER } from "../lib/tiers.js";
import { tools, toolNames } from "../tools/index.js";
import * as store from "../store.js";

const readCtx = { actor: "John", conversationId: "conv-1", source: "test", writesAllowed: false };
const writeCtx = { ...readCtx, writesAllowed: true };

test("every registered tool declares a tier in its description", () => {
  for (const [server, instance] of Object.entries(tools)) {
    for (const [name, def] of Object.entries(instance.instance._registeredTools)) {
      assert.match(def.description, /^\[tier: (read|act_report|propose_wait)\]/, `${server}.${name} has no tier`);
    }
  }
});

test("no tool anywhere can send mail or delete", () => {
  const names = toolNames().join(" ");
  for (const forbidden of ["send_mail", "sendMail", "send_draft", "delete", "remove_row", "destroy"]) {
    assert.ok(!names.includes(forbidden), `a tool named like "${forbidden}" exists: ${names}`);
  }
});

test("read tools work in a read-only context", async () => {
  const out = await runWithContext(readCtx, () => callTool(tools.raid, "read_rows", { table: "tblWorkplan", limit: 50 }));
  assert.ok(!out.isError);
  assert.match(textOf(out), /Migrate DNS/);
});

test("a write tool refuses in a read-only context and changes nothing", async () => {
  const before = textOf(await runWithContext(readCtx, () => callTool(tools.raid, "read_rows", { table: "tblWorkplan", limit: 50 })));
  const out = await runWithContext(readCtx, () =>
    callTool(tools.raid, "add_row", { table: "tblWorkplan", row: { Item: "sneaky", Client: "ESL" } })
  );
  assert.ok(out.isError, "expected the write to be refused");
  assert.match(textOf(out), /Refused/);
  const after = textOf(await runWithContext(readCtx, () => callTool(tools.raid, "read_rows", { table: "tblWorkplan", limit: 50 })));
  assert.equal(before, after, "the workbook changed despite the refusal");
});

test("FLOWIE_READ_ONLY refuses writes even when the context allows them", async () => {
  const { config } = await import("../config/flowie.config.js");
  config.readOnly = true;
  try {
    const out = await runWithContext(writeCtx, () =>
      callTool(tools.memory, "remember", { note: "should not stick", scope: "general" })
    );
    assert.ok(out.isError);
    assert.match(textOf(out), /read-only mode/);
  } finally {
    config.readOnly = false;
  }
});

test("an allowed write happens, is stamped, and lands in the audit log", async () => {
  const out = await runWithContext(writeCtx, () =>
    callTool(tools.raid, "add_row", { table: "tblWorkplan", row: { Item: "Renew TLS", Client: "Highlander", Owner: "kaio", Due: "2026-08-30", Status: "Open" } })
  );
  assert.ok(!out.isError, textOf(out));
  assert.match(textOf(out), /AddedBy.*flowie/s);
  assert.match(textOf(out), /RequestedBy.*John/s);

  const rows = textOf(await runWithContext(readCtx, () => callTool(tools.raid, "read_rows", { table: "tblWorkplan", limit: 50 })));
  assert.match(rows, /Renew TLS/);

  const entry = store.recentAudit(5).find((a) => a.tool === "add_row");
  assert.ok(entry, "no audit row for the write");
  assert.equal(entry.actor, "John");
  assert.equal(entry.tier, TIER.ACT);
  assert.equal(entry.ok, 1);
});

test("add_row rejects columns the sheet does not have, loudly", async () => {
  const out = await runWithContext(writeCtx, () =>
    callTool(tools.raid, "add_row", { table: "tblWorkplan", row: { Nonsense: "x" } })
  );
  assert.ok(out.isError);
  assert.match(textOf(out), /no column/i);
  const failed = store.recentAudit(5).find((a) => a.tool === "add_row" && a.ok === 0);
  assert.ok(failed, "the failure should be audited too");
});

test("a handler that throws yields an honest error, not silence", async () => {
  const { defineTool } = await import("../lib/tiers.js");
  const { createSdkMcpServer } = await import("@anthropic-ai/claude-agent-sdk");
  const server = createSdkMcpServer({
    name: "broken",
    tools: [
      defineTool("boom", TIER.READ, "always fails", {}, async () => {
        throw new Error("the workbook is locked by another editor");
      }),
    ],
  });
  const out = await runWithContext(readCtx, () => callTool(server, "boom"));
  assert.ok(out.isError);
  assert.match(textOf(out), /the workbook is locked/);
  assert.match(textOf(out), /Do not guess/);
});

test("raid tools expose no way to delete a row", () => {
  const names = toolNamesOf(tools.raid);
  assert.deepEqual(names.sort(), ["add_row", "columns", "overdue", "read_rows", "update_row"]);
});
