// Everything Flowie remembers. One SQLite file, WAL mode, no migrations
// framework — the schema is small enough to read in one sitting.
import Database from "better-sqlite3";
import fs from "node:fs";
import path from "node:path";
import { config } from "./config/flowie.config.js";
import { setAuditSink } from "./lib/tiers.js";
import { log } from "./lib/log.js";

fs.mkdirSync(path.dirname(config.dbPath), { recursive: true });
export const db = new Database(config.dbPath);
db.pragma("journal_mode = WAL");
db.pragma("foreign_keys = ON");

db.exec(`
CREATE TABLE IF NOT EXISTS messages (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  conversation_id TEXT NOT NULL,
  ts             TEXT NOT NULL,
  role           TEXT NOT NULL,           -- 'user' | 'flowie'
  author         TEXT NOT NULL,
  text           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id DESC);

CREATE TABLE IF NOT EXISTS memory_notes (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  scope      TEXT NOT NULL,               -- client key, topic, or 'general'
  note       TEXT NOT NULL,
  author     TEXT NOT NULL,
  conversation_id TEXT,
  created_at TEXT NOT NULL,
  filed_at   TEXT                         -- set once the Librarian ships it to SharePoint
);
CREATE INDEX IF NOT EXISTS idx_notes_scope ON memory_notes(scope, id DESC);

CREATE TABLE IF NOT EXISTS conversation_refs (
  key        TEXT PRIMARY KEY,            -- 'john', 'alerts', or the conversation id
  kind       TEXT NOT NULL,               -- 'personal' | 'channel' | 'groupChat'
  name       TEXT,
  ref_json   TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  conversation_id TEXT PRIMARY KEY,
  session_id      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
  id           TEXT PRIMARY KEY,
  kind         TEXT NOT NULL,             -- 'mail_draft'
  summary      TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  requested_by TEXT NOT NULL,
  conversation_id TEXT NOT NULL,
  activity_id  TEXT,                      -- the card's activity, for 👍 matching
  status       TEXT NOT NULL DEFAULT 'pending', -- pending | approved | rejected | expired
  decided_by   TEXT,
  decided_at   TEXT,
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prop_activity ON proposals(activity_id);

CREATE TABLE IF NOT EXISTS audit (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  actor      TEXT NOT NULL,
  source     TEXT,
  conversation_id TEXT,
  tool       TEXT NOT NULL,
  tier       TEXT,
  args_json  TEXT,
  ok         INTEGER NOT NULL,
  result     TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(id DESC);

CREATE TABLE IF NOT EXISTS spend (
  day        TEXT PRIMARY KEY,
  usd        REAL NOT NULL DEFAULT 0,
  calls      INTEGER NOT NULL DEFAULT 0,
  warned     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cursors (
  name  TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
`);

const now = () => new Date().toISOString();

// ── thread memory ────────────────────────────────────────────────────────────

export function addMessage(conversationId, role, author, text) {
  db.prepare(
    `INSERT INTO messages (conversation_id, ts, role, author, text) VALUES (?,?,?,?,?)`
  ).run(conversationId, now(), role, author, String(text ?? "").slice(0, 8000));
}

/** The exchange, oldest-first, formatted for the system prompt. */
export function history(conversationId, limit = config.historyTurns) {
  const rows = db
    .prepare(
      `SELECT role, author, text FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?`
    )
    .all(conversationId, limit)
    .reverse();
  return rows.map((r) => (r.role === "flowie" ? `Flowie: ${r.text}` : `[${r.author}]: ${r.text}`)).join("\n");
}

export function remember(conversationId, author, userText, answer) {
  addMessage(conversationId, "user", author, userText);
  addMessage(conversationId, "flowie", "Flowie", answer);
}

// ── memory notes (the bit that makes it feel like it was paying attention) ────

export function addNote({ scope = "general", note, author = "flowie", conversationId = null }) {
  const info = db
    .prepare(
      `INSERT INTO memory_notes (scope, note, author, conversation_id, created_at) VALUES (?,?,?,?,?)`
    )
    .run(scope.toLowerCase(), note, author, conversationId, now());
  return info.lastInsertRowid;
}

export function notes(scope, limit = 12) {
  if (!scope) {
    return db.prepare(`SELECT * FROM memory_notes ORDER BY id DESC LIMIT ?`).all(limit);
  }
  return db
    .prepare(`SELECT * FROM memory_notes WHERE scope = ? ORDER BY id DESC LIMIT ?`)
    .all(String(scope).toLowerCase(), limit);
}

export function unfiledNotes(scope) {
  return db
    .prepare(`SELECT * FROM memory_notes WHERE filed_at IS NULL AND scope = ? ORDER BY id`)
    .all(String(scope).toLowerCase());
}

export function markNotesFiled(ids) {
  const stmt = db.prepare(`UPDATE memory_notes SET filed_at = ? WHERE id = ?`);
  const t = db.transaction((list) => list.forEach((id) => stmt.run(now(), id)));
  t(ids);
}

/** Notes relevant to this thread, injected into the system prompt. */
export function recall(scopes = [], limit = 10) {
  const wanted = [...new Set(["general", ...scopes.map((s) => String(s).toLowerCase())])];
  const marks = wanted.map(() => "?").join(",");
  return db
    .prepare(`SELECT scope, note, created_at FROM memory_notes WHERE scope IN (${marks}) ORDER BY id DESC LIMIT ?`)
    .all(...wanted, limit)
    .reverse();
}

// ── conversation references (how Flowie speaks first) ────────────────────────

export function saveRef(activity, keyHint) {
  const ref = {
    activityId: activity.id,
    user: activity.from,
    bot: activity.recipient,
    conversation: activity.conversation,
    channelId: activity.channelId,
    serviceUrl: activity.serviceUrl,
    locale: activity.locale,
  };
  const kind = activity.conversation?.conversationType || "personal";
  const name = activity.conversation?.name || activity.from?.name || null;
  const rows = [[activity.conversation.id, kind, name]];
  // Also store under a friendly key so cron can address "john" or "alerts".
  if (keyHint) rows.push([String(keyHint).toLowerCase(), kind, name]);

  const stmt = db.prepare(
    `INSERT INTO conversation_refs (key, kind, name, ref_json, updated_at) VALUES (?,?,?,?,?)
     ON CONFLICT(key) DO UPDATE SET ref_json = excluded.ref_json, kind = excluded.kind,
       name = COALESCE(excluded.name, conversation_refs.name), updated_at = excluded.updated_at`
  );
  for (const [key, k, n] of rows) stmt.run(key, k, n, JSON.stringify(ref), now());
  return ref;
}

export function getRef(key) {
  const row = db.prepare(`SELECT ref_json FROM conversation_refs WHERE key = ?`).get(String(key).toLowerCase());
  return row ? JSON.parse(row.ref_json) : null;
}

export function listRefs() {
  return db.prepare(`SELECT key, kind, name, updated_at FROM conversation_refs ORDER BY updated_at DESC`).all();
}

// ── agent sessions ───────────────────────────────────────────────────────────

export function getSession(conversationId) {
  return db.prepare(`SELECT session_id FROM sessions WHERE conversation_id = ?`).get(conversationId)?.session_id || null;
}

export function setSession(conversationId, sessionId) {
  db.prepare(
    `INSERT INTO sessions (conversation_id, session_id, updated_at) VALUES (?,?,?)
     ON CONFLICT(conversation_id) DO UPDATE SET session_id = excluded.session_id, updated_at = excluded.updated_at`
  ).run(conversationId, sessionId, now());
}

export function clearSession(conversationId) {
  db.prepare(`DELETE FROM sessions WHERE conversation_id = ?`).run(conversationId);
}

// ── proposals (propose → 👍 → release) ───────────────────────────────────────

export function createProposal({ id, kind, summary, payload, requestedBy, conversationId }) {
  db.prepare(
    `INSERT INTO proposals (id, kind, summary, payload_json, requested_by, conversation_id, created_at)
     VALUES (?,?,?,?,?,?,?)`
  ).run(id, kind, summary, JSON.stringify(payload), requestedBy, conversationId, now());
  return getProposal(id);
}

export function attachProposalActivity(id, activityId) {
  db.prepare(`UPDATE proposals SET activity_id = ? WHERE id = ?`).run(activityId, id);
}

export function getProposal(id) {
  const row = db.prepare(`SELECT * FROM proposals WHERE id = ?`).get(id);
  return row ? { ...row, payload: JSON.parse(row.payload_json) } : null;
}

export function proposalByActivity(activityId) {
  const row = db.prepare(`SELECT * FROM proposals WHERE activity_id = ?`).get(activityId);
  return row ? { ...row, payload: JSON.parse(row.payload_json) } : null;
}

export function pendingProposals(conversationId) {
  const q = conversationId
    ? db.prepare(`SELECT * FROM proposals WHERE status = 'pending' AND conversation_id = ? ORDER BY created_at`)
    : db.prepare(`SELECT * FROM proposals WHERE status = 'pending' ORDER BY created_at`);
  const rows = conversationId ? q.all(conversationId) : q.all();
  return rows.map((r) => ({ ...r, payload: JSON.parse(r.payload_json) }));
}

/**
 * Decide a proposal. Returns the row only if THIS call moved it out of pending —
 * two people hitting 👍 at once can't produce two sends.
 */
export function decideProposal(id, status, decidedBy) {
  const info = db
    .prepare(`UPDATE proposals SET status = ?, decided_by = ?, decided_at = ? WHERE id = ? AND status = 'pending'`)
    .run(status, decidedBy, now(), id);
  return info.changes === 1 ? getProposal(id) : null;
}

export function expireProposals(olderThanHours = 72) {
  const cutoff = new Date(Date.now() - olderThanHours * 3600_000).toISOString();
  return db
    .prepare(`UPDATE proposals SET status = 'expired' WHERE status = 'pending' AND created_at < ?`)
    .run(cutoff).changes;
}

// ── audit ────────────────────────────────────────────────────────────────────

export function audit({ actor, source, conversationId, tool, tier, args, ok, result }) {
  db.prepare(
    `INSERT INTO audit (ts, actor, source, conversation_id, tool, tier, args_json, ok, result)
     VALUES (?,?,?,?,?,?,?,?,?)`
  ).run(
    now(),
    actor || "unknown",
    source || null,
    conversationId || null,
    tool,
    tier || null,
    JSON.stringify(args ?? null).slice(0, 4000),
    ok ? 1 : 0,
    String(result ?? "").slice(0, 2000)
  );
}
setAuditSink(audit);

export function recentAudit(limit = 20) {
  return db.prepare(`SELECT * FROM audit ORDER BY id DESC LIMIT ?`).all(limit);
}

// ── spend guard ──────────────────────────────────────────────────────────────

const today = () => new Date().toISOString().slice(0, 10);

export function addSpend(usd) {
  const day = today();
  db.prepare(
    `INSERT INTO spend (day, usd, calls) VALUES (?,?,1)
     ON CONFLICT(day) DO UPDATE SET usd = spend.usd + excluded.usd, calls = spend.calls + 1`
  ).run(day, Number(usd) || 0);
  return spendToday();
}

export function spendToday() {
  return db.prepare(`SELECT * FROM spend WHERE day = ?`).get(today()) || { day: today(), usd: 0, calls: 0, warned: 0 };
}

export function markWarned() {
  db.prepare(`UPDATE spend SET warned = 1 WHERE day = ?`).run(today());
}

// ── cursors (sentinel snapshots, "last seen" markers) ────────────────────────

export function getCursor(name, dflt = null) {
  const row = db.prepare(`SELECT value FROM cursors WHERE name = ?`).get(name);
  if (!row) return dflt;
  try {
    return JSON.parse(row.value);
  } catch {
    return row.value;
  }
}

export function setCursor(name, value) {
  db.prepare(
    `INSERT INTO cursors (name, value, updated_at) VALUES (?,?,?)
     ON CONFLICT(name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
  ).run(name, JSON.stringify(value), now());
}

log.debug("store.ready", { path: config.dbPath });
