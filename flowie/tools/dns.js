// The DNS sentinel, on demand. Same code the 30-minute cron runs.
import { z } from "zod";
import { createSdkMcpServer } from "@anthropic-ai/claude-agent-sdk";
import { defineTool, TIER, text } from "../lib/tiers.js";
import { checkDomain, watchedDomains } from "../lib/dnscheck.js";
import { findClient } from "../config/flowie.config.js";
import * as store from "../store.js";

export const dnsTools = createSdkMcpServer({
  name: "dns",
  version: "2.0.0",
  instructions: "DNS and TLS health for client domains.",
  tools: [
    defineTool(
      "check",
      TIER.READ,
      "Check a domain (or a client name) — A/MX/TXT/NS, SPF, DMARC, TLS expiry, and drift since the last check.",
      { target: z.string().describe("domain or client key/name"), tls: z.boolean().default(true) },
      async ({ target, tls }) => {
        const client = findClient(target);
        const domains = client?.domains?.length ? client.domains : [target];
        const out = [];
        for (const domain of domains) {
          const expect = client?.dns?.expect || { spf: true, dmarc: true, mx: true, tlsMinDays: tls ? 21 : 0 };
          const previous = store.getCursor(`dns:${domain}`);
          const result = await checkDomain(domain, { expect, previous, checkTls: tls });
          out.push(result);
        }
        return text(JSON.stringify(out, null, 2));
      }
    ),

    defineTool(
      "watchlist",
      TIER.READ,
      "Which domains the sentinel watches and what it expects of each.",
      {},
      async () => text(JSON.stringify(watchedDomains(), null, 2))
    ),
  ],
});
