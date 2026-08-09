// The DNS sentinel's eyes. Resolve the records that matter for a client's mail
// and web presence, plus TLS expiry, then diff against what we expect.
import dns from "node:dns/promises";
import tls from "node:tls";
import { config } from "../config/flowie.config.js";

const settle = async (p, dflt) => {
  try {
    return await p;
  } catch {
    return dflt;
  }
};

export async function lookupDomain(domain) {
  const [a, mx, txt, ns, dmarcTxt] = await Promise.all([
    settle(dns.resolve4(domain), []),
    settle(dns.resolveMx(domain), []),
    settle(dns.resolveTxt(domain), []),
    settle(dns.resolveNs(domain), []),
    settle(dns.resolveTxt(`_dmarc.${domain}`), []),
  ]);
  return {
    domain,
    a: a.sort(),
    mx: mx.map((m) => `${m.priority} ${m.exchange}`).sort(),
    txt: txt.map((t) => t.join("")).sort(),
    ns: ns.sort(),
    dmarc: dmarcTxt.map((t) => t.join("")).sort(),
    checkedAt: new Date().toISOString(),
  };
}

export function tlsExpiry(host, port = 443, timeoutMs = 8000) {
  return new Promise((resolve) => {
    const socket = tls.connect({ host, port, servername: host, timeout: timeoutMs }, () => {
      const cert = socket.getPeerCertificate();
      socket.end();
      if (!cert?.valid_to) return resolve(null);
      const validTo = new Date(cert.valid_to);
      resolve({
        validTo: validTo.toISOString(),
        daysLeft: Math.floor((validTo - Date.now()) / 86_400_000),
        issuer: cert.issuer?.O || null,
      });
    });
    socket.on("error", () => resolve(null));
    socket.on("timeout", () => {
      socket.destroy();
      resolve(null);
    });
  });
}

/** Pure: given records + expectations, what is wrong right now? */
export function evaluate(records, expect = {}, cert = null) {
  const problems = [];
  const hasSpf = records.txt?.some((t) => t.toLowerCase().startsWith("v=spf1"));
  const hasDmarc = records.dmarc?.some((t) => t.toLowerCase().startsWith("v=dmarc1"));

  if (expect.spf && !hasSpf) problems.push("SPF record missing");
  if (expect.dmarc && !hasDmarc) problems.push("DMARC record missing");
  if (expect.dmarc && hasDmarc) {
    const policy = records.dmarc.find((t) => t.toLowerCase().startsWith("v=dmarc1")) || "";
    if (/p=none/i.test(policy)) problems.push("DMARC policy is p=none (monitoring only)");
  }
  if (expect.mx && (!records.mx || records.mx.length === 0)) problems.push("no MX records — mail will bounce");
  if (expect.a && (!records.a || records.a.length === 0)) problems.push("no A record");
  if (expect.tlsMinDays && cert && cert.daysLeft < expect.tlsMinDays) {
    problems.push(`TLS certificate expires in ${cert.daysLeft} days (${cert.validTo.slice(0, 10)})`);
  }
  if (expect.tlsMinDays && cert === null) problems.push("could not complete a TLS handshake on :443");
  return problems;
}

/** Pure: what changed since the last snapshot? */
export function diff(previous, current) {
  if (!previous) return [];
  const changes = [];
  for (const key of ["a", "mx", "txt", "ns", "dmarc"]) {
    const before = (previous[key] || []).join(" | ");
    const after = (current[key] || []).join(" | ");
    if (before !== after) changes.push({ record: key.toUpperCase(), before, after });
  }
  return changes;
}

/** Full check for one domain: records + cert + problems + drift. */
export async function checkDomain(domain, { expect = {}, previous = null, checkTls = true } = {}) {
  const records = await lookupDomain(domain);
  const cert = checkTls && (expect.tlsMinDays || expect.tls) ? await tlsExpiry(domain) : null;
  return {
    ...records,
    cert,
    problems: evaluate(records, expect, cert),
    changes: diff(previous, records),
  };
}

/** Every domain we're told to watch in config/clients.json. */
export function watchedDomains(clients = config.clients) {
  return clients
    .filter((c) => c.dns?.watch)
    .flatMap((c) => (c.domains || []).map((d) => ({ client: c.key, domain: d, expect: c.dns.expect || {} })));
}
