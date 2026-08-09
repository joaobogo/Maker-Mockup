// The heartbeat. What makes Flowie a teammate rather than a chatbot: it starts
// conversations.
//
// Everything here runs the *same* rubric files a person can invoke by asking.
// "Flowie, run the brief" and 07:30 are one code path.
import cron from "node-cron";
import { config } from "./config/flowie.config.js";
import { runSkill } from "./brain.js";
import * as store from "./store.js";
import { sendToKey, registerSender, senderRegistered } from "./lib/messaging.js";
import { checkDomain, watchedDomains } from "./lib/dnscheck.js";
import { log } from "./lib/log.js";

const tz = { timezone: config.timezone };

/** Never let one bad run kill the scheduler; tell the owner instead. */
async function guarded(name, fn) {
  const started = Date.now();
  try {
    await fn();
    log.info("cron.ok", { job: name, ms: Date.now() - started });
  } catch (err) {
    log.error("cron.failed", { job: name, error: err.message });
    store.audit({ actor: "cron", source: "cron", tool: `cron.${name}`, tier: "read", args: null, ok: false, result: err.message });
    await sendToKey(config.owner, { text: `My ${name} job failed: ${err.message}` }).catch(() => {});
  }
}

// ── 07:30 weekdays — the morning brief, as a DM to the owner ─────────────────

export const morningBrief = () =>
  guarded("morning brief", async () => {
    const brief = await runSkill("command-center", { source: "cron" });
    await sendToKey(config.owner, { text: brief });
  });

// ── every 30 minutes — the DNS sentinel ──────────────────────────────────────
//
// The looking is done in code (deterministic, free); the model is only woken up
// when there is something worth saying. That keeps the 48 runs/day near zero
// cost and stops the sentinel inventing problems.

export const dnsSentinel = () =>
  guarded("DNS sentinel", async () => {
    const findings = [];
    for (const { client, domain, expect } of watchedDomains()) {
      const previous = store.getCursor(`dns:${domain}`);
      const result = await checkDomain(domain, { expect, previous });
      store.setCursor(`dns:${domain}`, {
        domain: result.domain,
        a: result.a,
        mx: result.mx,
        txt: result.txt,
        ns: result.ns,
        dmarc: result.dmarc,
      });
      if (result.problems.length || result.changes.length) {
        findings.push({ client, domain, problems: result.problems, changes: result.changes, cert: result.cert });
      }
    }
    if (!findings.length) return;

    const alert = await runSkill("dns-sentinel", { input: JSON.stringify(findings), source: "cron" });
    await sendToKey(config.alertsChannel, { text: alert });
  });

// ── business hours — keep the RAID honest ────────────────────────────────────

export const raidUpdater = () =>
  guarded("RAID updater", async () => {
    const out = await runSkill("raid-updater", { source: "cron" });
    // The rubric answers "NOTHING" when the workbook already matches reality.
    if (out && !/^nothing\b/i.test(out.trim())) {
      await sendToKey(config.owner, { text: out });
    }
  });

// ── Friday 17:00 — memory becomes company knowledge ──────────────────────────

export const librarian = () =>
  guarded("librarian", async () => {
    const out = await runSkill("librarian", { source: "cron" });
    await sendToKey(config.owner, { text: out });
  });

// ── nightly housekeeping ─────────────────────────────────────────────────────

export const housekeeping = () =>
  guarded("housekeeping", async () => {
    const expired = store.expireProposals(72);
    if (expired) log.info("proposals.expired", { count: expired });
    store.db.pragma("wal_checkpoint(TRUNCATE)");
  });

// ── schedule ─────────────────────────────────────────────────────────────────

export function schedule() {
  cron.schedule("30 7 * * 1-5", morningBrief, tz);
  cron.schedule("*/30 * * * *", dnsSentinel, tz);
  cron.schedule("0 8,10,12,14,16,18 * * 1-5", raidUpdater, tz);
  cron.schedule("0 17 * * 5", librarian, tz);
  cron.schedule("15 3 * * *", housekeeping, tz);
  log.info("cron.scheduled", {
    tz: config.timezone,
    jobs: ["morning brief 07:30 M-F", "dns every 30m", "raid 8/10/12/14/16/18 M-F", "librarian Fri 17:00", "housekeeping 03:15"],
  });
}

// Run one job by name and exit — `node cron.js morning-brief` for testing.
const JOBS = {
  "morning-brief": morningBrief,
  "dns-sentinel": dnsSentinel,
  "raid-updater": raidUpdater,
  librarian,
  housekeeping,
};

if (import.meta.url === `file://${process.argv[1]}`) {
  // Normally cron runs inside the server process, which owns the Bot Framework
  // adapter. Run standalone (`node cron.js morning-brief`) and there is nobody
  // to speak through, so print what would have been posted.
  if (!senderRegistered()) {
    registerSender({
      toConversation: async (id, a) => (console.log(`\n── would post to ${id} ──\n${a.text ?? "[card]"}\n`), { id: null }),
      toKey: async (key, a) => (console.log(`\n── would post to @${key} ──\n${a.text ?? "[card]"}\n`), { id: null }),
    });
  }
  const [, , jobName] = process.argv;
  if (jobName) {
    const job = JOBS[jobName];
    if (!job) {
      console.error(`Unknown job "${jobName}". Try: ${Object.keys(JOBS).join(", ")}`);
      process.exit(1);
    }
    await job();
    process.exit(0);
  } else {
    schedule();
  }
}
