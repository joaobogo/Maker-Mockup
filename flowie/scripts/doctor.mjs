// `npm run doctor` — tells you exactly which of the Day-0 portal steps is still
// undone, before you go looking in the logs for why @Flowie is silent.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
loadEnv(path.join(ROOT, ".env"));

const { config } = await import("../config/flowie.config.js");
const { toolNames } = await import("../tools/index.js");
const { listSkills } = await import("../tools/skills.js");

const checks = [];
const ok = (name, detail) => checks.push({ level: "ok", name, detail });
const warn = (name, detail) => checks.push({ level: "warn", name, detail });
const bad = (name, detail) => checks.push({ level: "bad", name, detail });

// ── credentials ──────────────────────────────────────────────────────────────
req("ANTHROPIC_API_KEY", "the brain cannot start without it");
req("MicrosoftAppId", "Entra app registration → Application (client) ID");
req("MicrosoftAppPassword", "Entra app registration → client secret VALUE (not the id)");
req("TENANT_ID", "Entra directory (tenant) ID — also the tenant allowlist");

// ── integrations ─────────────────────────────────────────────────────────────
opt("GRAPH_MAILBOX", "no mailbox → search_mail and create_draft will fail");
opt("RAID_DRIVE_ID", "no workbook → every RAID tool will fail");
opt("RAID_ITEM_ID", "no workbook → every RAID tool will fail");
opt("KNOWLEDGE_DRIVE_ID", "the librarian cannot file notes without it");
opt("ATTIO_API_KEY", "CRM tools will fail without it");

// ── policy ───────────────────────────────────────────────────────────────────
if (config.approvers.length) ok("APPROVERS", `${config.approvers.length} approver(s) — a 👍 from anyone else does nothing`);
else bad("APPROVERS", "empty: nobody can release a send. Set it to Entra object ids or display names.");

if (config.tenantId) ok("tenant allowlist", `messages outside ${config.tenantId} are dropped`);
else bad("tenant allowlist", "TENANT_ID empty — Flowie would answer anyone who can reach the endpoint");

ok("daily budget", `$${config.dailyBudgetUsd}/day, warn at ${Math.round(config.budgetWarnAt * 100)}%`);
if (config.readOnly) warn("read-only mode", "FLOWIE_READ_ONLY is on — every write tool will refuse");
if (config.mock) warn("mock mode", "MOCK=1 — Graph and Attio are fixtures, nothing is real");

// ── content ──────────────────────────────────────────────────────────────────
const clients = config.clients;
if (!clients.length) bad("config/clients.json", "no clients — Flowie cannot resolve a channel to an account");
else {
  const placeholders = clients.filter((c) => String(c.teamsChannelId).includes("replace-with"));
  placeholders.length
    ? warn("config/clients.json", `${placeholders.length} client(s) still have placeholder channel ids: ${placeholders.map((c) => c.key).join(", ")}`)
    : ok("config/clients.json", `${clients.length} client(s)`);
}

const team = config.team;
const noAad = team.filter((p) => !p.aad);
noAad.length
  ? warn("config/team.json", `no Entra object id for: ${noAad.map((p) => p.key).join(", ")} — approver matching falls back to display names`)
  : ok("config/team.json", `${team.length} teammate(s)`);

const skills = listSkills();
skills.length ? ok("skills/", skills.map((s) => s.name).join(", ")) : bad("skills/", "no rubrics found");

ok("tools", `${toolNames().length} tools registered`);

for (const icon of ["color.png", "outline.png"]) {
  fs.existsSync(path.join(ROOT, "teams", icon))
    ? ok(`teams/${icon}`, "present")
    : warn(`teams/${icon}`, "missing — run `npm run icons`");
}

const manifest = JSON.parse(fs.readFileSync(path.join(ROOT, "teams", "manifest.json"), "utf8"));
manifest.bots[0].botId.startsWith("REPLACE")
  ? warn("teams/manifest.json", "still has the placeholder bot id — `npm run package:teams` substitutes it at build time")
  : ok("teams/manifest.json", `bot id ${manifest.bots[0].botId}`);

// ── report ───────────────────────────────────────────────────────────────────
const icons = { ok: "\x1b[32m✓\x1b[0m", warn: "\x1b[33m!\x1b[0m", bad: "\x1b[31m✗\x1b[0m" };
console.log(`\nFlowie doctor — ${new Date().toISOString()}\n`);
for (const c of checks) console.log(` ${icons[c.level]} ${c.name.padEnd(22)} ${c.detail}`);
const bads = checks.filter((c) => c.level === "bad").length;
const warns = checks.filter((c) => c.level === "warn").length;
console.log(`\n${bads} blocking, ${warns} warning(s).\n`);
process.exit(bads ? 1 : 0);

function req(name, why) {
  process.env[name] ? ok(name, "set") : bad(name, why);
}
function opt(name, why) {
  process.env[name] ? ok(name, "set") : warn(name, why);
}
function loadEnv(file) {
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, "utf8").split("\n")) {
    if (line.trim().startsWith("#")) continue;
    const m = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$/.exec(line);
    if (m && process.env[m[1]] === undefined) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
}
