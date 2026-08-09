// Attio (the CRM). Read records, log activity, create tasks and notes.
// No delete, by design — same rule as the workbook.
import fs from "node:fs";
import path from "node:path";
import { config, ROOT } from "../config/flowie.config.js";
import { fetchJson } from "./http.js";

const fixture = () => JSON.parse(fs.readFileSync(path.join(ROOT, "fixtures", "attio.json"), "utf8"));
let mockState = null;
const state = () => (mockState ??= fixture());
export function __resetMocks() {
  mockState = null;
}

async function attio(pathname, { method = "GET", body } = {}) {
  if (!config.attio.apiKey) throw new Error("ATTIO_API_KEY is not set");
  return fetchJson(`${config.attio.base}${pathname}`, {
    method,
    headers: {
      authorization: `Bearer ${config.attio.apiKey}`,
      "content-type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
}

/** Search an object ("companies", "people", "deals") by free text. */
export async function findRecord(object, query, limit = 5) {
  if (config.mock) {
    const q = String(query).toLowerCase();
    return (state()[object] || []).filter((r) => JSON.stringify(r).toLowerCase().includes(q)).slice(0, limit);
  }
  const res = await attio(`/objects/${object}/records/query`, {
    method: "POST",
    body: { limit, filter: { $or: [{ name: { $contains: query } }, { domains: { domain: { $contains: query } } }] } },
  });
  return res.data || [];
}

export async function getRecord(object, recordId) {
  if (config.mock) return (state()[object] || []).find((r) => r.id === recordId) || null;
  const res = await attio(`/objects/${object}/records/${recordId}`);
  return res.data || null;
}

export async function createNote({ object = "companies", recordId, title, content }) {
  if (config.mock) {
    const note = { id: `note-${state().notes.length + 1}`, parent_record_id: recordId, title, content };
    state().notes.push(note);
    return note;
  }
  const res = await attio(`/notes`, {
    method: "POST",
    body: {
      data: {
        parent_object: object,
        parent_record_id: recordId,
        title,
        format: "plaintext",
        content,
      },
    },
  });
  return res.data;
}

export async function createTask({ content, deadline, assignees = [], object = "companies", recordId }) {
  if (config.mock) {
    const task = { id: `task-${state().tasks.length + 1}`, content, deadline_at: deadline, linked: recordId };
    state().tasks.push(task);
    return task;
  }
  const res = await attio(`/tasks`, {
    method: "POST",
    body: {
      data: {
        content,
        format: "plaintext",
        deadline_at: deadline || null,
        is_completed: false,
        linked_records: recordId ? [{ target_object: object, target_record_id: recordId }] : [],
        assignees: assignees.map((id) => ({ referenced_actor_type: "workspace-member", referenced_actor_id: id })),
      },
    },
  });
  return res.data;
}

export async function listTasks({ limit = 25 } = {}) {
  if (config.mock) return state().tasks.slice(0, limit);
  const res = await attio(`/tasks?limit=${limit}`);
  return res.data || [];
}

/** "We had a call / they replied / the deal moved" → a dated note on the record. */
export async function recordActivity({ recordId, object = "companies", summary, kind = "note" }) {
  return createNote({
    object,
    recordId,
    title: `${kind} · ${new Date().toISOString().slice(0, 10)} · logged by Flowie`,
    content: summary,
  });
}
