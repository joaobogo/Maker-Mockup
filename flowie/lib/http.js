// One fetch wrapper for every outbound API: timeout, retry on 429/5xx, and
// errors that say what actually happened (Flowie is told never to bluff, so the
// plumbing must not hand it vague failures).
import { log } from "./log.js";

export class HttpError extends Error {
  constructor(status, url, body) {
    super(`HTTP ${status} ${url} — ${typeof body === "string" ? body.slice(0, 400) : JSON.stringify(body).slice(0, 400)}`);
    this.name = "HttpError";
    this.status = status;
    this.url = url;
    this.body = body;
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function fetchJson(url, opts = {}) {
  const { retries = 3, timeoutMs = 30_000, ...init } = opts;
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(), timeoutMs);
    try {
      const res = await fetch(url, { ...init, signal: ac.signal });
      const text = await res.text();
      const body = text ? safeParse(text) : null;
      if (res.ok) return body;
      if (res.status === 429 || res.status >= 500) {
        const wait = retryAfter(res) ?? 2 ** attempt * 500;
        lastErr = new HttpError(res.status, url, body ?? text);
        log.warn("http.retry", { url, status: res.status, attempt, wait });
        if (attempt < retries) {
          await sleep(wait);
          continue;
        }
      }
      throw new HttpError(res.status, url, body ?? text);
    } catch (err) {
      if (err instanceof HttpError) throw err;
      lastErr = err;
      if (attempt < retries) {
        await sleep(2 ** attempt * 500);
        continue;
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }
  throw lastErr;
}

function retryAfter(res) {
  const h = res.headers.get("retry-after");
  if (!h) return null;
  const secs = Number(h);
  return Number.isFinite(secs) ? secs * 1000 : null;
}

function safeParse(text) {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}
