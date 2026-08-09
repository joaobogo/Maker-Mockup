// The Day-0 artefacts: the Teams manifest, the icons, the rubric files, and the
// tool surface the model actually sees.
import "./helpers.js";
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { callTool, textOf } from "./helpers.js";
import { runWithContext } from "../lib/tiers.js";
import { tools, toolNames } from "../tools/index.js";
import { listSkills, loadSkill, frontMatter } from "../tools/skills.js";
import { ROOT } from "../config/flowie.config.js";

const ctx = { actor: "John", conversationId: "conv-1", source: "test", writesAllowed: true };

// ── manifest ─────────────────────────────────────────────────────────────────

const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "teams", "manifest.json"), "utf8"));

test("the Teams manifest has what Teams requires", () => {
  assert.equal(manifest.manifestVersion, "1.17");
  assert.match(manifest.version, /^\d+\.\d+\.\d+$/);
  assert.ok(manifest.name.short.length <= 30);
  assert.ok(manifest.description.short.length <= 80, "short description must fit in 80 characters");
  assert.ok(manifest.description.full.length <= 4000);
  assert.match(manifest.accentColor, /^#[0-9A-Fa-f]{6}$/);
  assert.deepEqual(manifest.bots[0].scopes.sort(), ["groupChat", "personal", "team"]);
  assert.equal(manifest.icons.color, "color.png");
  assert.equal(manifest.icons.outline, "outline.png");
});

test("the icons exist and are the sizes Teams demands", () => {
  const png = (name) => {
    const buf = fs.readFileSync(path.join(ROOT, "teams", name));
    assert.deepEqual([...buf.subarray(0, 4)], [0x89, 0x50, 0x4e, 0x47], `${name} is not a PNG`);
    return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
  };
  assert.deepEqual(png("color.png"), { width: 192, height: 192 });
  assert.deepEqual(png("outline.png"), { width: 32, height: 32 });
});

test("the packager substitutes the real app id and produces a readable zip", () => {
  execFileSync(process.execPath, [path.join(ROOT, "scripts", "package-teams-app.mjs")], {
    cwd: ROOT,
    env: { ...process.env, MicrosoftAppId: "11111111-2222-3333-4444-555555555555", PUBLIC_HOST: "flowie.example.com" },
  });
  const zip = fs.readFileSync(path.join(ROOT, "teams", "flowie-teams-app.zip"));
  assert.deepEqual([...zip.subarray(0, 2)], [0x50, 0x4b], "not a zip");
  const asText = zip.toString("latin1");
  for (const name of ["manifest.json", "color.png", "outline.png"]) {
    assert.ok(asText.includes(name), `${name} missing from the package`);
  }
  fs.rmSync(path.join(ROOT, "teams", "flowie-teams-app.zip"));
});

// ── skills ───────────────────────────────────────────────────────────────────

test("every skill has front matter with a description and a known tier", () => {
  const skills = listSkills();
  assert.ok(skills.length >= 6, `expected the fleet rubrics, found ${skills.length}`);
  for (const s of skills) {
    assert.ok(s.description.length > 20, `${s.name} has no useful description`);
    assert.ok(["read", "act_report", "propose_wait"].includes(s.tier), `${s.name} has tier "${s.tier}"`);
    assert.ok(s.body.length > 400, `${s.name} is too thin to be a rubric`);
  }
});

test("the rubrics the scheduler names all exist", () => {
  for (const name of ["command-center", "dns-sentinel", "raid-updater", "librarian"]) {
    assert.ok(loadSkill(name).body.includes("#"), `${name} is missing`);
  }
});

test("an unknown skill fails with the list of real ones", () => {
  assert.throws(() => loadSkill("does-not-exist"), /Available: .*command-center/);
});

test("skill lookup cannot escape the skills directory", () => {
  assert.throws(() => loadSkill("../../etc/passwd"), /No skill/);
});

test("front matter parsing is not fooled by a missing block", () => {
  assert.deepEqual(frontMatter("# no front matter"), { description: "", tier: "read" });
  assert.equal(frontMatter('---\ndescription: "quoted"\ntier: act_report\n---\nbody').tier, "act_report");
});

// ── the tool surface ─────────────────────────────────────────────────────────

test("the tool list is what we think it is", () => {
  assert.deepEqual(
    toolNames(),
    [
      "mcp__attio__call_notes",
      "mcp__attio__create_task",
      "mcp__attio__find_record",
      "mcp__attio__list_tasks",
      "mcp__attio__record_activity",
      "mcp__dns__check",
      "mcp__dns__watchlist",
      "mcp__graph__calendar_view",
      "mcp__graph__create_draft",
      "mcp__graph__file_document",
      "mcp__graph__read_file",
      "mcp__graph__read_thread",
      "mcp__graph__search_chats",
      "mcp__graph__search_files",
      "mcp__graph__search_mail",
      "mcp__memory__audit_trail",
      "mcp__memory__recall",
      "mcp__memory__remember",
      "mcp__memory__roster",
      "mcp__propose__pending",
      "mcp__propose__propose_send",
      "mcp__raid__add_row",
      "mcp__raid__columns",
      "mcp__raid__overdue",
      "mcp__raid__read_rows",
      "mcp__raid__update_row",
      "mcp__skills__list_skills",
      "mcp__skills__run_skill",
    ]
  );
});

test("the CRM tools read and write through the mock", async () => {
  const found = await runWithContext(ctx, () => callTool(tools.attio, "find_record", { object: "companies", query: "ESL" }));
  assert.match(textOf(found), /rec-esl/);

  const task = await runWithContext(ctx, () =>
    callTool(tools.attio, "create_task", { content: "Chase the signature", deadline: "2026-08-12T12:00:00Z" })
  );
  assert.match(textOf(task), /Created Attio task/);

  const logged = await runWithContext(ctx, () =>
    callTool(tools.attio, "record_activity", { recordId: "rec-esl", summary: "Board approved", kind: "call" })
  );
  assert.match(textOf(logged), /Logged a call note/);
});

test("memory tools write and read back a note, and expose the audit trail", async () => {
  await runWithContext(ctx, () => callTool(tools.memory, "remember", { note: "Peter is on leave until the 20th", scope: "highlander" }));
  const back = await runWithContext(ctx, () => callTool(tools.memory, "recall", { scope: "highlander" }));
  assert.match(textOf(back), /on leave until the 20th/);

  const trail = await runWithContext(ctx, () => callTool(tools.memory, "audit_trail", { limit: 5 }));
  assert.match(textOf(trail), /remember/);
});

test("the roster tool exposes clients and team, not secrets", async () => {
  const out = textOf(await runWithContext(ctx, () => callTool(tools.memory, "roster", {})));
  assert.match(out, /highlander/);
  assert.ok(!/api[_-]?key/i.test(out), "the roster must not carry credentials");
});

test("the workplan's overdue view finds late items and ignores closed ones", async () => {
  const out = textOf(await runWithContext(ctx, () => callTool(tools.raid, "overdue", { asOf: "2026-08-09" })));
  assert.match(out, /Migrate DNS/, "an open, past-due item should be late");
  assert.ok(!/Invoice reconciliation/.test(out), "a Done row must not be reported as late");
});

test("skills are listable through the tool the model uses", async () => {
  const out = textOf(await runWithContext(ctx, () => callTool(tools.skills, "list_skills", {})));
  assert.match(out, /command-center/);
  assert.match(out, /\[tier: read\]/);
});
