# Bot 6 — DNS / Domain Sentinel

Every 30 minutes it checks every domain you and your clients depend on: are the
MX records still there, did the nameservers change, is SPF intact, is the TLS
cert expiring, is the domain itself near expiry. On any drift it alerts Teams
and Slack with before/after and the exact fix line.

On Aug 6, taasflow.com's MX records vanished in a GoDaddy zone edit and email
was dead ~12 hours before anyone noticed. This notices in 30 minutes.

**There is no LLM in the runtime loop.** Detection is deterministic shell —
free, and faster than any model call. Runtime cost: zero API spend.

---

## Quick start

```bash
cd dns-sentinel
cp .env.example .env && $EDITOR .env     # webhook + slack token
$EDITOR config/domains.txt               # your domains + every client domain
./tests/run-tests.sh                     # 26 offline tests, no network needed
./scripts/dns-check.sh --test            # fires one test alert to both channels
./scripts/dns-check.sh                   # first real run: seeds baselines, silent
./scripts/install-cron.sh                # */30 cron entry
```

### Setup steps in full

1. **Teams** — alerts channel → Workflows (or classic Connectors) → Incoming
   Webhook → paste the URL into `.env` as `TEAMS_WEBHOOK`. The script detects
   Power Automate URLs (`logic.azure.com`, `powerplatform.com`) and sends an
   Adaptive Card; anything else gets the classic `{"text": …}` payload.
2. **Slack** — reuse the existing bot token (needs `chat:write`), set
   `SLACK_TOKEN` and the alert channel ID as `SLACK_ALERT_CH`.
   Either channel can be left blank — an unset one is skipped, not an error.
3. **Domains** — fill `config/domains.txt`. Put domains you *own and control*
   in `config/zone-audit.txt` too (see below).
4. **First run seeds baselines silently.** Nothing alerts until something moves.
5. **Prove it fires**: `./scripts/dns-check.sh --test`, then break a baseline on
   purpose (`echo '[]' > state/dns/<domain>.MX.json`) and run again — you should
   get a CRITICAL in both channels. Restore with `--all` accept afterwards.

Requires `bash`, `curl`, `jq`, `openssl`. No other dependencies.

---

## What it watches

| Scope | Records |
|---|---|
| Every domain in `domains.txt` | MX, NS, TXT, A |
| Domains also in `zone-audit.txt` | + AAAA, SOA, CAA, and `www` / `mail` / `autodiscover` / `_dmarc` (A, CNAME, TXT each) |
| Every domain | TLS cert expiry (< 14 days), registrar expiry via RDAP (< 30 days, checked Mondays) |

The zone-audit list is the "any record change pings you" tier from the
incident review: yesterday's edit came from someone or something with GoDaddy
access and that's still unidentified, so every change on your own zones should
page until it is.

---

## Runbook — what each alert means

| Alert | First move |
|---|---|
| **MX gone** (CRITICAL) | Registrar → DNS → restore MX. M365: `{domain-with-dashes}.mail.protection.outlook.com`, priority 0. Mail retries mean most messages arrive once fixed — speed matters, panic doesn't. |
| **NS changed** (CRITICAL) | Highest severity. If nobody on the team did it, treat as possible domain hijack: registrar support + lock the account. |
| **SPF / TXT changed** (HIGH) | Check who edited the zone. Wrong SPF silently sends your mail to spam. |
| **A / AAAA / CAA / SOA changed** (WARN) | Correlate with deploys. Unexplained = same hijack question as NS. |
| **TLS cert < 14 days** (WARN) | Usually auto-renew failed — check the host's cert manager. |
| **Domain < 30 days** (WARN) | Confirm auto-renew + card on file at the registrar. Client domains: invoice them now, not on day 29. |
| **"back to baseline"** (INFO) | The drift reverted on its own. Still worth knowing who did it. |

---

## Accepting an intentional change

The baseline is never overwritten automatically — a drift sits in a `.drift`
file until a human accepts it, and the bot alerts **once per distinct drift
state**, not once per run. So a real change pages you once, not 48 times a day.

```bash
./scripts/dns-status.sh                    # what changed, was → now
./scripts/dns-accept.sh taasflow.com MX    # accept one record type
./scripts/dns-accept.sh taasflow.com       # accept everything for a domain
./scripts/dns-accept.sh --all              # accept everything pending
```

---

## Design notes (why this differs from the napkin version)

Four things that matter in production and cost nothing:

- **A resolver failure is not an empty zone.** A failed lookup, a non-zero DoH
  status, or an unreachable resolver is logged and skipped. Without this, one
  flaky 30 seconds of network pages "EMAIL IS DOWN" at 3am.
- **Two-resolver confirmation.** Any drift is re-checked against Cloudflare
  before it pages. Mid-propagation disagreement holds the alert until the two
  agree — the change will still be there in 30 minutes.
- **Alert payloads are built with `jq`, not string interpolation.** TXT records
  contain quotes; hand-built JSON breaks on the exact records you most need the
  alert for (SPF, DKIM, verification tokens).
- **Cooldowns on expiry warnings.** TLS and registrar warnings have no baseline
  to suppress them, so they'd fire every 30 minutes for two weeks straight.
  One per domain per day (`COOLDOWN_HOURS`).

## Files

```
config/domains.txt      domains to watch
config/zone-audit.txt   domains under full any-change audit
scripts/dns-check.sh    the sentinel (cron calls this)
scripts/dns-accept.sh   promote a drift to the new baseline
scripts/dns-status.sh   current baselines + pending drift
scripts/install-cron.sh idempotent */30 cron install
tests/run-tests.sh      26 offline tests — fixtures, no network, no webhooks
state/dns/              baselines (gitignored, machine-local)
logs/dns.log            run log
```

`dns-check.sh` flags: `--dry-run` (detect, print instead of post), `--test`
(one alert to both channels), `--quiet` (cron mode: alerts and errors only).
Exit code is 1 if any lookup failed, so a monitoring wrapper can see it.
