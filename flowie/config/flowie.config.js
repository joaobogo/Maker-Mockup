// Central configuration. Everything Flowie needs to know about itself lives here;
// everything secret lives in .env on the box.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

// .env, loaded before anything reads process.env. Real values never leave the
// box; the repo carries .env.example only.
(function loadEnv() {
  const file = path.join(ROOT, ".env");
  if (!fs.existsSync(file)) return;
  for (const line of fs.readFileSync(file, "utf8").split("\n")) {
    if (!line.trim() || line.trim().startsWith("#")) continue;
    const m = /^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/.exec(line);
    if (m && process.env[m[1]] === undefined) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
})();

const bool = (v, dflt = false) =>
  v === undefined ? dflt : ["1", "true", "yes", "on"].includes(String(v).toLowerCase());

const readJson = (rel, dflt) => {
  try {
    return JSON.parse(fs.readFileSync(path.join(ROOT, rel), "utf8"));
  } catch {
    return dflt;
  }
};

export const config = {
  // ── identity ───────────────────────────────────────────────────────────────
  name: process.env.FLOWIE_NAME || "Flowie",
  tenantId: process.env.TENANT_ID || "",
  appId: process.env.MicrosoftAppId || "",

  // ── modes ──────────────────────────────────────────────────────────────────
  // MOCK=1 runs the whole bot against fixtures/ — no Azure, no Attio, no API keys
  // for the integrations. Used by `npm run dev`, `npm run repl` and the tests.
  mock: bool(process.env.MOCK),
  // Global kill switch: refuses every write tool, keeps reads working.
  readOnly: bool(process.env.FLOWIE_READ_ONLY),
  port: Number(process.env.PORT || 3978),
  logLevel: process.env.LOG_LEVEL || "info",

  // ── brain ──────────────────────────────────────────────────────────────────
  models: {
    default: process.env.MODEL_DEFAULT || "claude-sonnet-5",
    deep: process.env.MODEL_DEEP || "claude-opus-5",
    cheap: process.env.MODEL_CHEAP || "claude-haiku-4-5-20251001",
  },
  maxTurns: Number(process.env.MAX_TURNS || 15),
  historyTurns: Number(process.env.HISTORY_TURNS || 20),
  // Hard daily ceiling on model spend, and where to warn.
  dailyBudgetUsd: Number(process.env.DAILY_BUDGET_USD || 8),
  budgetWarnAt: Number(process.env.BUDGET_WARN_AT || 0.8),

  // ── graph ──────────────────────────────────────────────────────────────────
  graph: {
    clientId: process.env.MicrosoftAppId || "",
    clientSecret: process.env.MicrosoftAppPassword || "",
    tenantId: process.env.TENANT_ID || "",
    // Mailbox Flowie reads/drafts from (the shared ops mailbox, not a person).
    mailbox: process.env.GRAPH_MAILBOX || "",
    // RAID workbook: drive item that holds tblWorkplan / tblWeeklyRAID / tblCRM.
    raidDriveId: process.env.RAID_DRIVE_ID || "",
    raidItemId: process.env.RAID_ITEM_ID || "",
    // SharePoint folder root for the Librarian skill.
    knowledgeDriveId: process.env.KNOWLEDGE_DRIVE_ID || "",
  },

  attio: {
    apiKey: process.env.ATTIO_API_KEY || "",
    base: process.env.ATTIO_BASE || "https://api.attio.com/v2",
  },

  // ── people ─────────────────────────────────────────────────────────────────
  // Who may approve a client-facing send. Everyone else's 👍 is ignored.
  approvers: (process.env.APPROVERS || "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean),
  // Who gets the morning brief and the "budget at 80%" nudge.
  owner: (process.env.OWNER_KEY || "john").toLowerCase(),
  // Team channel key used for sentinel alerts (a conversation ref saved by name).
  alertsChannel: process.env.ALERTS_CHANNEL_KEY || "alerts",

  timezone: process.env.TZ_NAME || "America/Sao_Paulo",

  // ── data files ─────────────────────────────────────────────────────────────
  dbPath: process.env.DB_PATH || path.join(ROOT, "state", "flowie.db"),
  clients: readJson("config/clients.json", { clients: [] }).clients,
  team: readJson("config/team.json", { people: [] }).people,
};

/** Tenant allowlist. Pure so the tests can hit it directly. */
export function isAllowedTenant(activity, tenantId = config.tenantId) {
  if (!tenantId) return true; // unconfigured (local/dev) → allow, doctor.mjs warns
  const t =
    activity?.channelData?.tenant?.id ||
    activity?.conversation?.tenantId ||
    activity?.channelData?.tenantId;
  return String(t || "").toLowerCase() === String(tenantId).toLowerCase();
}

/** Is this person allowed to release a client-facing send? */
export function isApprover(identity, approvers = config.approvers) {
  if (!identity) return false;
  const candidates = [identity.aadObjectId, identity.name, identity.email, identity.id]
    .filter(Boolean)
    .map((s) => String(s).toLowerCase());
  return approvers.some((a) => candidates.includes(a));
}

/** Look up a client by name, channel id or domain — used by tools and skills. */
export function findClient(needle, clients = config.clients) {
  if (!needle) return null;
  const n = String(needle).toLowerCase();
  return (
    clients.find((c) => c.key?.toLowerCase() === n) ||
    clients.find((c) => c.name?.toLowerCase() === n) ||
    clients.find((c) => c.domains?.some((d) => d.toLowerCase() === n)) ||
    clients.find((c) => c.teamsChannelId === needle) ||
    // Partial names only from three characters up: "Highlan" should resolve,
    // but a stray "s" must not quietly become ESL.
    (n.length >= 3 ? clients.find((c) => c.name?.toLowerCase().includes(n)) : null) ||
    null
  );
}
