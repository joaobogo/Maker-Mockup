import "./helpers.js";
import { test } from "node:test";
import assert from "node:assert/strict";
import { activity } from "./helpers.js";
import * as store from "../store.js";

test("thread history comes back oldest-first and speaker-tagged", () => {
  store.remember("conv-hist", "Kaio", "what's open for Highlander?", "Two items, both with you.");
  store.remember("conv-hist", "Kaio", "move the DNS one to Friday", "Moved — tblWorkplan row 0, due 2026-08-14.");
  const h = store.history("conv-hist");
  const lines = h.split("\n");
  assert.equal(lines.length, 4);
  assert.match(lines[0], /^\[Kaio\]: what's open/);
  assert.match(lines[1], /^Flowie: Two items/);
  assert.match(lines[3], /Moved/);
});

test("history is capped so a long thread cannot blow up the prompt", () => {
  for (let i = 0; i < 40; i++) store.remember("conv-long", "John", `msg ${i}`, `reply ${i}`);
  assert.equal(store.history("conv-long", 10).split("\n").length, 10);
});

test("memory notes are scoped, and recall always includes general", () => {
  store.addNote({ scope: "highlander", note: "Peter prefers Monday calls" });
  store.addNote({ scope: "esl", note: "Board meets on the 5th" });
  store.addNote({ scope: "general", note: "Invoices go out on the 1st" });

  const scoped = store.recall(["highlander"]).map((n) => n.note);
  assert.ok(scoped.some((n) => /Peter prefers Monday/.test(n)));
  assert.ok(scoped.some((n) => /Invoices go out/.test(n)));
  assert.ok(!scoped.some((n) => /Board meets/.test(n)));
});

test("conversation references are stored by id and by friendly key", () => {
  store.saveRef(activity(), "john");
  assert.ok(store.getRef("conv-1"));
  assert.equal(store.getRef("john").conversation.id, "conv-1");
  assert.equal(store.getRef("nobody"), null);
});

test("a proposal can only be decided once", () => {
  store.createProposal({
    id: "p-1",
    kind: "mail_draft",
    summary: "test",
    payload: { draftId: "d1" },
    requestedBy: "John",
    conversationId: "conv-1",
  });
  assert.ok(store.decideProposal("p-1", "approved", "John"));
  assert.equal(store.decideProposal("p-1", "approved", "Fabiana"), null);
  assert.equal(store.getProposal("p-1").decided_by, "John");
});

test("stale proposals expire instead of lingering as live approvals", () => {
  store.createProposal({ id: "p-old", kind: "mail_draft", summary: "old", payload: {}, requestedBy: "John", conversationId: "c" });
  store.db.prepare(`UPDATE proposals SET created_at = '2026-01-01T00:00:00Z' WHERE id = 'p-old'`).run();
  assert.ok(store.expireProposals(72) >= 1);
  assert.equal(store.getProposal("p-old").status, "expired");
});

test("spend accumulates per day", () => {
  const before = store.spendToday().usd;
  store.addSpend(0.12);
  store.addSpend(0.08);
  assert.ok(Math.abs(store.spendToday().usd - (before + 0.2)) < 1e-9);
  assert.ok(store.spendToday().calls >= 2);
});

test("cursors round-trip structured values", () => {
  store.setCursor("dns:example.com", { a: ["1.2.3.4"], mx: [] });
  assert.deepEqual(store.getCursor("dns:example.com").a, ["1.2.3.4"]);
  assert.equal(store.getCursor("nope", "fallback"), "fallback");
});

test("audit rows record who asked, not just what happened", () => {
  store.audit({ actor: "Chris", source: "teams-dm", conversationId: "c", tool: "raid.add_row", tier: "act_report", args: { x: 1 }, ok: true, result: "added" });
  const row = store.recentAudit(1)[0];
  assert.equal(row.actor, "Chris");
  assert.equal(row.tool, "raid.add_row");
  assert.equal(row.ok, 1);
});
