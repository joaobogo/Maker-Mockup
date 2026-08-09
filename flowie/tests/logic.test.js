// The pure decision functions: DNS evaluation, the budget guard, model routing,
// client resolution and the approval card.
import "./helpers.js";
import { test } from "node:test";
import assert from "node:assert/strict";
import { evaluate, diff, watchedDomains } from "../lib/dnscheck.js";
import { budgetState, warningText } from "../lib/spend.js";
import { proposalCard, decisionCard } from "../lib/cards.js";
import { findClient, config } from "../config/flowie.config.js";
import { pickModel, scopesFor } from "../brain.js";

// ── DNS ──────────────────────────────────────────────────────────────────────

const healthy = {
  a: ["1.2.3.4"],
  mx: ["10 mail.example.com"],
  txt: ["v=spf1 include:_spf.google.com ~all"],
  ns: ["ns1.example.com"],
  dmarc: ["v=DMARC1; p=reject; rua=mailto:dmarc@example.com"],
};

test("a healthy domain reports no problems", () => {
  assert.deepEqual(evaluate(healthy, { spf: true, dmarc: true, mx: true }), []);
});

test("missing SPF, missing MX and a monitoring-only DMARC are all caught", () => {
  const broken = { ...healthy, txt: [], mx: [], dmarc: ["v=DMARC1; p=none"] };
  const problems = evaluate(broken, { spf: true, dmarc: true, mx: true });
  assert.equal(problems.length, 3);
  assert.ok(problems.some((p) => /SPF/.test(p)));
  assert.ok(problems.some((p) => /MX/.test(p)));
  assert.ok(problems.some((p) => /p=none/.test(p)));
});

test("an expiring certificate is a problem, a healthy one is not", () => {
  assert.match(
    evaluate(healthy, { tlsMinDays: 21 }, { daysLeft: 6, validTo: "2026-08-15T00:00:00.000Z" })[0],
    /expires in 6 days/
  );
  assert.deepEqual(evaluate(healthy, { tlsMinDays: 21 }, { daysLeft: 60, validTo: "2026-10-15T00:00:00.000Z" }), []);
  assert.match(evaluate(healthy, { tlsMinDays: 21 }, null)[0], /TLS handshake/);
});

test("drift is reported as before → after, and a first run is not drift", () => {
  assert.deepEqual(diff(null, healthy), []);
  assert.deepEqual(diff(healthy, healthy), []);
  const changed = diff(healthy, { ...healthy, mx: ["10 new-mail.example.com"] });
  assert.equal(changed.length, 1);
  assert.equal(changed[0].record, "MX");
  assert.match(changed[0].before, /mail\.example\.com/);
  assert.match(changed[0].after, /new-mail/);
});

test("the watchlist comes from the client roster", () => {
  const list = watchedDomains();
  assert.ok(list.length >= 2);
  assert.ok(list.every((w) => w.domain && w.client));
});

// ── budget ───────────────────────────────────────────────────────────────────

test("the budget guard warns at 80% and stops at 100%", () => {
  assert.equal(budgetState(1, 10, 0.8).level, "ok");
  assert.equal(budgetState(8, 10, 0.8).level, "warn");
  assert.equal(budgetState(10.5, 10, 0.8).level, "exhausted");
  assert.equal(budgetState(999, 0, 0.8).level, "ok", "no budget configured means no ceiling");
});

test("the budget message says what happens next, not just a number", () => {
  assert.match(warningText(budgetState(10, 10, 0.8)), /pausing until midnight/);
  assert.match(warningText(budgetState(8, 10, 0.8)), /80% of today's model budget/);
});

// ── routing ──────────────────────────────────────────────────────────────────

test("the owner's DMs get the deep model; channels and others get the default", () => {
  assert.equal(pickModel({ actor: "John", isChannel: false }), config.models.deep);
  assert.equal(pickModel({ actor: "John", isChannel: true }), config.models.default);
  assert.equal(pickModel({ actor: "Kaio", isChannel: false }), config.models.default);
  assert.equal(pickModel({ actor: "Kaio", deep: true }), config.models.deep);
});

test("clients resolve by key, name, domain and partial name", () => {
  assert.equal(findClient("highlander")?.key, "highlander");
  assert.equal(findClient("Highlander")?.key, "highlander");
  assert.equal(findClient("esl.example.com")?.key, "esl");
  assert.equal(findClient("Highlan")?.key, "highlander");
  assert.equal(findClient("nobody"), null);
  assert.equal(findClient(""), null);
});

test("the client in play is inferred from the message text", () => {
  assert.deepEqual(scopesFor({ conversationId: "conv-x", text: "what's open for Highlander?" }), ["highlander"]);
  assert.deepEqual(scopesFor({ conversationId: "conv-x", text: "nothing relevant here" }), []);
});

// ── cards ────────────────────────────────────────────────────────────────────

const proposal = {
  id: "p-card",
  summary: "SOW follow-up for ESL",
  requested_by: "Chris",
  payload: {
    to: ["marina@esl.example.com"],
    cc: [],
    subject: "Phase 2 SOW",
    body: "<p>Hi Marina,</p><p>Attached is the revised SOW.</p>",
  },
};

test("the approval card shows recipient, subject and both actions", () => {
  const card = proposalCard(proposal);
  const facts = card.body.find((b) => b.type === "FactSet").facts;
  assert.equal(facts.find((f) => f.title === "To").value, "marina@esl.example.com");
  assert.equal(facts.find((f) => f.title === "Subject").value, "Phase 2 SOW");
  assert.deepEqual(card.actions.map((a) => a.data), [
    { flowie: "approve", proposalId: "p-card" },
    { flowie: "reject", proposalId: "p-card" },
  ]);
});

test("the card previews the body as plain text, not raw HTML", () => {
  const preview = proposalCard(proposal).body.find((b) => b.fontType === "Monospace").text;
  assert.ok(!preview.includes("<p>"));
  assert.match(preview, /Attached is the revised SOW/);
});

test("a long body is truncated in the card but flagged as truncated", () => {
  const long = { ...proposal, payload: { ...proposal.payload, body: "x".repeat(2000) } };
  const preview = proposalCard(long).body.find((b) => b.fontType === "Monospace").text;
  assert.ok(preview.length < 1000);
  assert.match(preview, /truncated/);
});

test("the decision card records the verdict and who made it", () => {
  const card = decisionCard(proposal, "approved", "John");
  assert.match(card.body[0].text, /Sent/);
  assert.match(card.body[1].text, /Released by John/);
  assert.match(decisionCard(proposal, "rejected", "Fabiana").body[0].text, /Not sent/);
});
