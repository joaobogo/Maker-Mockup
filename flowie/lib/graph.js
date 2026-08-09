// Microsoft Graph — mail, chats, files, calendar and the RAID workbook.
//
// NOTE ON THE MISSING FUNCTION: there is no sendMail here. The only code in the
// repo that can put a message on the wire is lib/release.js, which no tool
// imports. If you are adding a "just send it" helper to this file, stop: that
// is the guardrail, not an oversight.
import fs from "node:fs";
import path from "node:path";
import { config, ROOT } from "../config/flowie.config.js";
import { fetchJson } from "./http.js";
import { log } from "./log.js";

const GRAPH = "https://graph.microsoft.com/v1.0";

// ── auth (client credentials, cached until 60s before expiry) ────────────────

let tokenCache = { value: null, expires: 0 };

export async function graphToken() {
  if (config.mock) return "mock-token";
  if (tokenCache.value && Date.now() < tokenCache.expires) return tokenCache.value;
  const { tenantId, clientId, clientSecret } = config.graph;
  if (!tenantId || !clientId || !clientSecret) {
    throw new Error("Graph is not configured (TENANT_ID / MicrosoftAppId / MicrosoftAppPassword missing)");
  }
  const body = new URLSearchParams({
    client_id: clientId,
    client_secret: clientSecret,
    scope: "https://graph.microsoft.com/.default",
    grant_type: "client_credentials",
  });
  const res = await fetchJson(`https://login.microsoftonline.com/${tenantId}/oauth2/v2.0/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body,
  });
  tokenCache = { value: res.access_token, expires: Date.now() + (res.expires_in - 60) * 1000 };
  return tokenCache.value;
}

async function graph(pathname, { method = "GET", body, headers } = {}) {
  const token = await graphToken();
  return fetchJson(`${GRAPH}${pathname}`, {
    method,
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
      ...(headers || {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
}

// ── fixtures for MOCK=1 ──────────────────────────────────────────────────────

const fixture = (name) =>
  JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", `${name}.json`), "utf8"));

// Mutable copies, so a write is visible to the next read inside one mock run —
// otherwise create_draft → propose_send would fail in dev but work in prod.
let mockWorkbook = null;
const mockDrafts = new Map();
const workbook = () => (mockWorkbook ??= fixture("workbook"));
export function __resetMocks() {
  mockWorkbook = null;
  mockDrafts.clear();
}

// ── mail ─────────────────────────────────────────────────────────────────────

const mailbox = () => {
  const m = config.graph.mailbox;
  if (!m) throw new Error("GRAPH_MAILBOX is not set — Flowie has no mailbox to read");
  return encodeURIComponent(m);
};

export async function searchMail(query, top = 10) {
  if (config.mock) {
    const all = fixture("mail").messages;
    const q = query.toLowerCase();
    return all.filter((m) => JSON.stringify(m).toLowerCase().includes(q)).slice(0, top);
  }
  const res = await graph(
    `/users/${mailbox()}/messages?$search=${encodeURIComponent(`"${query}"`)}&$top=${top}` +
      `&$select=id,subject,from,toRecipients,receivedDateTime,bodyPreview,conversationId,webLink`,
    { headers: { ConsistencyLevel: "eventual" } }
  );
  return res.value || [];
}

export async function readThread(conversationId, top = 20) {
  if (config.mock) {
    return fixture("mail").messages.filter((m) => m.conversationId === conversationId);
  }
  const res = await graph(
    `/users/${mailbox()}/messages?$filter=conversationId eq '${conversationId}'&$top=${top}` +
      `&$select=id,subject,from,toRecipients,receivedDateTime,body,webLink&$orderby=receivedDateTime asc`
  );
  return res.value || [];
}

export async function getMessage(id) {
  if (config.mock) return mockDrafts.get(id) || fixture("mail").messages.find((m) => m.id === id) || null;
  return graph(`/users/${mailbox()}/messages/${id}?$select=id,subject,from,toRecipients,body,webLink,isDraft`);
}

/** Create a DRAFT. Cannot send — see the note at the top of this file. */
export async function createDraft({ to = [], cc = [], subject, body, replyToMessageId }) {
  if (config.mock) {
    const id = `draft-${mockDrafts.size + 1}-${Date.now()}`;
    const draft = {
      id,
      subject,
      isDraft: true,
      toRecipients: to.map((a) => ({ emailAddress: { address: a } })),
      ccRecipients: cc.map((a) => ({ emailAddress: { address: a } })),
      body: { contentType: "HTML", content: body },
      replyTo: replyToMessageId || null,
      webLink: `mock://drafts/${id}`,
    };
    mockDrafts.set(id, draft);
    return draft;
  }
  if (replyToMessageId) {
    const reply = await graph(`/users/${mailbox()}/messages/${replyToMessageId}/createReply`, { method: "POST" });
    const patched = await graph(`/users/${mailbox()}/messages/${reply.id}`, {
      method: "PATCH",
      body: {
        body: { contentType: "HTML", content: body },
        ...(subject ? { subject } : {}),
        ...(to.length ? { toRecipients: to.map((a) => ({ emailAddress: { address: a } })) } : {}),
        ...(cc.length ? { ccRecipients: cc.map((a) => ({ emailAddress: { address: a } })) } : {}),
      },
    });
    return patched;
  }
  return graph(`/users/${mailbox()}/messages`, {
    method: "POST",
    body: {
      subject,
      body: { contentType: "HTML", content: body },
      toRecipients: to.map((a) => ({ emailAddress: { address: a } })),
      ccRecipients: cc.map((a) => ({ emailAddress: { address: a } })),
      isDraft: true,
    },
  });
}

// ── calendar ─────────────────────────────────────────────────────────────────

export async function calendarView({ user, start, end }) {
  if (config.mock) return fixture("calendar").events;
  const who = user ? encodeURIComponent(user) : mailbox();
  const res = await graph(
    `/users/${who}/calendarView?startDateTime=${encodeURIComponent(start)}&endDateTime=${encodeURIComponent(end)}` +
      `&$select=subject,start,end,attendees,organizer,location,bodyPreview,onlineMeeting&$orderby=start/dateTime&$top=50`,
    { headers: { Prefer: `outlook.timezone="${config.timezone}"` } }
  );
  return res.value || [];
}

// ── search (chats + files) ───────────────────────────────────────────────────

async function searchQuery(entityTypes, query, size = 15) {
  const res = await graph(`/search/query`, {
    method: "POST",
    body: {
      requests: [
        {
          entityTypes,
          query: { queryString: query },
          from: 0,
          size,
        },
      ],
    },
  });
  const hits = res?.value?.[0]?.hitsContainers?.[0]?.hits || [];
  return hits.map((h) => h.resource ?? h);
}

export async function searchChats(query, size = 15) {
  if (config.mock) {
    const q = query.toLowerCase();
    return fixture("chats").messages.filter((m) => JSON.stringify(m).toLowerCase().includes(q)).slice(0, size);
  }
  return searchQuery(["chatMessage"], query, size);
}

export async function searchFiles(query, size = 15) {
  if (config.mock) {
    const q = query.toLowerCase();
    return fixture("files").items.filter((f) => JSON.stringify(f).toLowerCase().includes(q)).slice(0, size);
  }
  return searchQuery(["driveItem"], query, size);
}

export async function readFile(driveId, itemId) {
  if (config.mock) return fixture("files").items.find((f) => f.id === itemId)?.content || "";
  const token = await graphToken();
  const res = await fetch(`${GRAPH}/drives/${driveId}/items/${itemId}/content`, {
    headers: { authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(`readFile ${itemId}: HTTP ${res.status}`);
  return res.text();
}

/** Upload/replace a small text file — used by the Librarian to file notes. */
export async function putTextFile(driveId, folderPath, filename, content) {
  if (config.mock) return { id: `mock-${filename}`, webUrl: `mock://${folderPath}/${filename}` };
  const token = await graphToken();
  const p = `${folderPath.replace(/\/$/, "")}/${filename}`.replace(/^\//, "");
  const res = await fetch(`${GRAPH}/drives/${driveId}/root:/${encodeURI(p)}:/content`, {
    method: "PUT",
    headers: { authorization: `Bearer ${token}`, "content-type": "text/markdown" },
    body: content,
  });
  if (!res.ok) throw new Error(`putTextFile ${p}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

// ── the RAID workbook ────────────────────────────────────────────────────────
//
// Three tables live in one workbook: tblWorkplan, tblWeeklyRAID, tblCRM.
// Rows are arrays in Graph; Flowie thinks in objects, so we map through the
// header row both ways.

const wbBase = () => {
  const { raidDriveId, raidItemId } = config.graph;
  if (!raidDriveId || !raidItemId) throw new Error("RAID workbook not configured (RAID_DRIVE_ID / RAID_ITEM_ID)");
  return `/drives/${raidDriveId}/items/${raidItemId}/workbook`;
};

export async function tableColumns(table) {
  if (config.mock) return workbook()[table].columns;
  const res = await graph(`${wbBase()}/tables/${table}/columns?$select=name`);
  return (res.value || []).map((c) => c.name);
}

export async function tableRows(table) {
  const columns = await tableColumns(table);
  let values;
  if (config.mock) {
    values = workbook()[table].rows;
  } else {
    const res = await graph(`${wbBase()}/tables/${table}/rows?$top=500&$select=index,values`);
    values = (res.value || []).map((r) => r.values[0]);
  }
  return values.map((row, index) => {
    const obj = { _index: index };
    columns.forEach((c, i) => (obj[c] = row[i] ?? ""));
    return obj;
  });
}

export async function workbookAppend(table, row) {
  const columns = await tableColumns(table);
  const unknown = Object.keys(row).filter((k) => !columns.includes(k) && !k.startsWith("_"));
  if (unknown.length) {
    throw new Error(`${table} has no column(s) ${unknown.join(", ")}. Columns are: ${columns.join(", ")}`);
  }
  const values = [columns.map((c) => String(row[c] ?? ""))];
  if (config.mock) {
    workbook()[table].rows.push(values[0]);
    return { index: workbook()[table].rows.length - 1, values };
  }
  return graph(`${wbBase()}/tables/${table}/rows/add`, { method: "POST", body: { values } });
}

export async function workbookUpdate(table, index, fields) {
  const columns = await tableColumns(table);
  const rows = await tableRows(table);
  const current = rows.find((r) => r._index === index);
  if (!current) throw new Error(`${table} has no row at index ${index}`);
  const merged = columns.map((c) => String(fields[c] ?? current[c] ?? ""));
  if (config.mock) {
    workbook()[table].rows[index] = merged;
    return { index, values: [merged] };
  }
  return graph(`${wbBase()}/tables/${table}/rows/itemAt(index=${index})`, {
    method: "PATCH",
    body: { values: [merged] },
  });
}

// There is deliberately no workbookDelete. Flowie cannot remove a row; it marks
// things Done or Cancelled and a human deletes if they really mean it.

log.debug("graph.ready", { mock: config.mock });
