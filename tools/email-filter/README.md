# emailfilter

Bulk email list verification in two stages. Stage one removes what is
*provably* undeliverable using parsing and DNS. Stage two asks the receiving
mail servers directly, over SMTP, which of the survivors actually have
mailboxes.

Built for the case where you have millions of addresses, a vendor quote priced
per address, and a strong suspicion that a large share of the list is junk you
would be paying to be told is junk.

Pure standard library: no dependencies to resolve, no services, no API
keys. It installs with pip or runs straight from the source tree.

```
leads.csv ──► filter ──► verify.csv ──► verify ──► deliverable.csv  ─┐
              (DNS)      rejected.csv   (SMTP)     undeliverable.csv ├─► export
                         review.csv                undetermined.csv ─┘      │
                                                                            ▼
                                                    final.csv · one verdict per address
                                                    final-mailable.csv · send to these
                                                    final-suppress.csv · never send
```

Stage one is cheap, fast and needs nothing but a network connection. Stage two
is slow, needs outbound port 25 and a reputable IP, and is the part most people
should still consider buying. Run stage one always; run stage two when the
volume justifies owning the infrastructure.

---

## Install

Nothing to resolve, so this works on a bare host with no package index:

```bash
cd tools/email-filter
pip install .          # provides the `emailfilter` command
```

Or run it straight from the source tree with `python3 -m emailfilter`.

**For a real verification host**, `deploy/bootstrap.sh` prepares a fresh
Debian or Ubuntu box in one command:

```bash
sudo ./deploy/bootstrap.sh \
    --helo mail.yourdomain.com \
    --mail-from probe@yourdomain.com \
    --with-service
```

It installs and tunes **unbound** as a local recursive resolver — which is what
removes the ~50 domains/sec ceiling that public resolvers impose — installs the
package into a venv, optionally registers the web interface as a loopback-only
systemd service, and finishes by running `doctor` so you learn immediately
whether the host can do SMTP at all. It is idempotent, so re-run it after
fixing anything it flags.

## What it decides, and what it refuses to decide

**Stage one** answers what parsing and DNS can answer definitively:

- Is this a syntactically valid address at all?
- Is it a duplicate of one we already kept?
- Does the domain exist?
- Does the domain accept mail — an MX record, an address record, or an
  explicit refusal ([RFC 7505](https://www.rfc-editor.org/rfc/rfc7505) null MX)?
- Is it a throwaway-mailbox provider, a role alias, or a one-character slip
  off a major consumer domain?

**Stage two** answers the only remaining question worth money: does this
specific mailbox exist? It opens a normal SMTP session and stops at `RCPT TO`.

Neither stage sends mail. The SMTP client has no `DATA` command in it, and a
test asserts the server never sees one.

What stage two still cannot answer, and says so rather than guessing:

- **Catch-all domains** accept every recipient and decide later. Each domain
  gets a random-address control probe first; if that is accepted, every address
  there is reported `accept_all` rather than `deliverable`.
- **Servers that refuse us** — throttling, greylisting, blocking the connecting
  IP — are telling us about our connection, not about the mailbox. Those
  outcomes never become `undeliverable`.

---

## Quick start

```bash
cd tools/email-filter

# The interface: run both stages, watch progress, download results
python3 -m emailfilter serve
# → http://localhost:8000

# See what it makes of a few addresses
python3 -m emailfilter check jane@gmail.com bob@gmial.com x@mailinator.com

# Stage one: parse, dedupe, check domains
python3 -m emailfilter filter leads.csv -o out/

# Stage two: ask the mail servers (needs outbound port 25)
python3 -m emailfilter verify out/verify.csv -o out/smtp/ \
    --helo mail.yourdomain.com \
    --mail-from probe@yourdomain.com

# Merge both stages into one answer per address
python3 -m emailfilter export out/ -o final.csv

# Try stage one without touching the network first
python3 -m emailfilter filter leads.csv -o out/ --skip-dns
```

Outputs land in `out/`:

| File | Contents |
| --- | --- |
| `verify.csv` | **Send this to the vendor.** Everything still worth paying for. |
| `rejected.csv` | Dropped, each row carrying the reason it was dropped. |
| `review.csv` | Probable typos, with the suggested correction. Your call. |
| `domains.csv` | Every distinct domain and its DNS verdict. |
| `report.md` / `report.json` | Funnel, cost model, breakdowns. |

Every output preserves your original columns and appends seven:

```
ef_email              normalised address
ef_score              0-100 likelihood of accepting mail
ef_bucket             verify | reject | review
ef_reason             why it landed there
ef_flags              disposable | free | role | typo->gmail.com
ef_domain_status      mx_ok | a_fallback | nxdomain | null_mx | no_mail | unknown
ef_suggested_domain   correction, when one was found
```

Stage two writes to `out/smtp/`:

| File | Contents |
| --- | --- |
| `deliverable.csv` | The server accepted the recipient. Mail these. |
| `undeliverable.csv` | The server said no such mailbox. Suppress these. |
| `undetermined.csv` | **Send this to the vendor.** Catch-all, blocked, greylisted. |
| `smtp-report.md` / `.json` | Outcomes and what is left to buy. |

with three more columns appended: `ef_smtp_status`, `ef_smtp_code`,
`ef_smtp_detail`.

---

## The final answer

Running both stages leaves results across six files. That is the right shape
while working and the wrong shape when the question is "so what do I send
to?". `export` collapses it back to one row per original address:

```bash
python3 -m emailfilter export out/ -o final.csv \
    --verify-cache verify-cache.sqlite
```

Every input row appears exactly once, carrying its original columns plus a
single `ef_final` verdict:

| Verdict | Meaning | What to do |
| --- | --- | --- |
| `deliverable` | SMTP confirmed a mailbox | Mail these. |
| `undetermined` | Catch-all, blocked or greylisted | Send to a vendor, or accept the risk. |
| `unverified` | Passed the filter, SMTP never ran | Run stage two to resolve. |
| `review` | Probable typo | Needs a decision. |
| `undeliverable` | SMTP confirmed no mailbox | Suppress. |
| `rejected` | Dropped by the filter stage | Suppress. |

It also writes the two lists you actually feed a mail system:
`final-mailable.csv` (only `deliverable`) and `final-suppress.csv`
(`undeliverable` plus `rejected`).

Note that `unverified` is its own outcome rather than being folded into
something reassuring. An address that passed the DNS filter and never met a
mail server has not been verified, and saying otherwise is how a list looks
clean right up until the bounce rate arrives.

## The web interface

`python3 -m emailfilter serve` puts a browser front end on **both stages**,
which is the difference between a tool that runs a list and a tool you can hand
to someone.

**Stage one:** point it at a CSV, preview the header to confirm the right
column was found, set the policy with checkboxes, and watch the funnel fill in
with live row and domain counts. When it finishes you get the funnel, the cost
model, the domain breakdown, and a download link for each bucket.

**Stage two chains off it.** Pick a finished filter run from the dropdown, give
it a HELO hostname and a MAIL FROM address, and start the SMTP run. Progress
reports addresses probed against domains covered, and the greylisting pause
between rounds shows a live countdown rather than a stalled progress bar. The
results split into deliverable, undeliverable and undetermined, with the
outcome breakdown spelled out in plain language — `accept_all` reads as "domain
accepts everything; SMTP cannot tell", not as a status code to go look up.

Two ways in for stage one: a **server path**, which is what you want for
anything large, and an **upload** capped at 256 MB for convenience. Uploading a
700 MB list through a browser form takes longer than filtering it does, so the
path input is the default tab.

**It binds to localhost and has no authentication.** It will read any CSV path
the machine can see, which is exactly right when it is your machine and a
serious problem the moment it is reachable from elsewhere. Binding a
non-loopback address is refused unless you pass `--allow-remote`, and that
prints a warning. Do not put this on a public interface.

Runs are stored under `--workdir` (default `runs/`), one directory per job, so
results survive a restart even though the job list itself is in memory. The
SMTP result store is shared across runs in the same workdir, so an address that
already gave a definitive answer is never probed twice — starting the same run
again costs nothing and only picks up what was left undetermined.

The preflight check runs before any probing and fails the job immediately with
an explanation if port 25 is unreachable, rather than letting it grind for
hours and report everything as undetermined.

---

## Before you verify: can this host even do it?

The SMTP stage fails in a way that looks like success. Get the prerequisites
wrong and you do not get an error — you get a run where every address comes
back undetermined, hours later, which reads exactly like a list full of
unverifiable addresses. So check the host first:

```bash
python3 -m emailfilter doctor \
    --helo mail.yourdomain.com \
    --mail-from probe@yourdomain.com
```

It reports, with a fix for anything that is wrong:

| Check | Why it matters |
| --- | --- |
| **Outbound port 25** | The one that decides whether any of this is possible. |
| **Reverse DNS** | Forward-confirmed. Receivers weigh this heavily; without it, well-run servers refuse the probe. |
| **HELO hostname** | Announcing a name that is not yours is a standard spam signal. |
| **Sender domain / SPF** | Some receivers reject a sender whose domain cannot itself take mail. |
| **Blocklists** | Spamhaus, Barracuda, SpamCop. A listed IP gets refused, and the run reports `blocked` for thousands of addresses that are fine. |

Exit status is 0 when the host is usable and 1 when it is not, so it drops
into a provisioning script. `--skip-smtp` runs the DNS checks only, making no
outbound connections. The same check is a **"Check this host"** button in the
web interface.

Everything except the port-25 check is a DNS lookup, so you get a useful
answer even on a host where port 25 is firewalled.

One honest caveat about the IP it reports: DNS-based address detection tells
you what reached the *authoritative* server, which is this host only when it
queries directly. Behind a forwarding resolver or an egress proxy that is the
infrastructure's address instead. The tool detects that case, says so, and
downgrades the reverse-DNS and blocklist results to advisory rather than
presenting a confident verdict on somebody else's IP.

## Running the SMTP stage

This is the part with operational prerequisites, and they are not optional:

- **Outbound port 25.** Most cloud providers block it by default and will
  unblock on request; residential ISPs almost never will. The tool runs a
  preflight connection before starting and refuses to burn hours discovering
  this at the end.
- **Forward and reverse DNS that match.** `--helo` must be a hostname that
  resolves to the connecting IP, and that IP must reverse-resolve back to it.
  Well-run mail servers reject probes that fail this, which means the answers
  worth having are exactly the ones you lose.
- **A sender domain you control.** `--mail-from` is checked against SPF by
  some receivers.

There are no defaults for `--helo` and `--mail-from` on purpose. A plausible
fake gets you rejected by the servers whose answers you wanted.

```bash
python3 -m emailfilter verify out/verify.csv -o out/smtp/ \
    --helo mail.yourdomain.com \
    --mail-from probe@yourdomain.com \
    --domain-concurrency 20 \
    --probe-delay 0.4 \
    --rounds 2
```

**Pacing is the whole game.** Defaults are one session per domain at a time,
20 domains in parallel, 0.4s between recipients, reconnecting every 50. A
receiving server reads that very differently from a thousand parallel
connections, and the difference is whether your IP still works tomorrow.
Turning these up does not make the run faster in any way that matters; it
makes it stop learning anything.

**Greylisting needs a second pass.** Many servers return a 4xx to any sender
they have not seen before and expect a retry minutes later. `--rounds 2` with
`--retry-after 900` handles it. Round two only revisits addresses that came
back undetermined.

The queue lives in SQLite (`--verify-cache`), so a run that dies at hour three
resumes where it stopped, and addresses that already gave a definitive answer
are never re-probed.

---

## Measured performance

All figures measured on this codebase, 4 cores, Python 3.11.

**Parsing, deduplication and routing** — 2,000,000 rows in 69 seconds,
**28,800 rows/sec**, 181 MiB peak. This scales linearly, so ten million rows
is about **six minutes** of CPU.

Memory is dominated by the duplicate set, which holds a 64-bit digest per
distinct address rather than the address itself. Measured directly: a
ten-million-entry set is **723 MiB**, so budget about 1 GiB for a 10M run with
deduplication on. `--no-dedupe` removes that entirely.

**DNS** is the slow stage and the one that depends on your network. Against
public resolvers from this environment, throughput levelled off around
**45-50 domains/sec** and would not go higher no matter how much concurrency
was thrown at it.

That ceiling is the important thing to understand before tuning:

| In-flight queries | Throughput | First-attempt timeouts | Domains left `unknown` |
| ---: | ---: | ---: | ---: |
| 10 | 50/sec | 3.5% | 0 |
| 50 | 47/sec | 22.4% | 18 |
| 100 | 47/sec | 34.8% | 40 |

Concurrency past a few dozen bought **no throughput at all** and cost an order
of magnitude in accuracy. Raising it does not make the run faster, it makes the
run wrong: dropped packets become timeouts, and timeouts become domains the
pipeline can only record as `unknown` — which you then pay the vendor to check.

The tool therefore paces itself. An adaptive limiter watches for timeouts and
REFUSED responses and adjusts the query rate up or down to sit just under
whatever the upstream will tolerate. Across 8,201 real domains this took the
`unknown` rate from **27% down to 1.7%**, at a cost of about 40% more wall
clock. That trade is heavily worth taking: those 2,000 domains were not
mysterious, they were our own dropped packets.

Practical planning number: a 10M-address list typically holds a few hundred
thousand distinct domains. At ~50/sec that is **3-4 hours**, once. The cache
makes every later run against overlapping data effectively free.

### SMTP throughput

This one is set by your pacing, not by your hardware, and the ceiling is
arithmetic: `--domain-concurrency 20` with `--probe-delay 0.4` allows at most
**50 addresses/sec**, and real servers are slower than the floor the delay
sets. Plan on **1-2M addresses per day** in practice.

That is the honest reason a vendor still makes sense for a one-off batch. Ten
million addresses is a week of probing you have to babysit; the vendor has
already done the IP warmup. Where owning this pays off is the second batch and
every batch after, when the marginal cost is a server instead of a five-figure
invoice.

These numbers are derived from the configured pacing, not measured against
live mail servers — this sandbox has no outbound port 25, so the SMTP layer
was validated against a scriptable local server rather than the internet.

---

## Scaling up: run your own resolver

The 50/sec ceiling is a property of public resolvers throttling a single
source address, not of this tool. If you are processing lists of this size
regularly, run a local recursive resolver and point the tool at it:

```bash
# Debian/Ubuntu
sudo apt-get install unbound
sudo systemctl start unbound

python3 -m emailfilter filter leads.csv -o out/ \
    --resolvers 127.0.0.1 \
    --concurrency 1000 \
    --qps 5000
```

With no third party rate-limiting you, the limiter will ramp up instead of
backing off, and the ceiling becomes your uplink and the authoritative servers
themselves. This turns the DNS stage from hours into minutes. It is the single
highest-leverage change available, and it is one `apt-get`.

---

## Tuning what gets dropped

Defaults are deliberately conservative — spend vendor credits on anything that
might convert, drop only what is provably worthless.

```
--reject-below N     score threshold, default 30
--keep-disposable    keep throwaway-mailbox domains
--drop-role          drop info@, sales@, support@ and friends
--drop-free          drop consumer providers (gmail.com, yahoo.com, ...)
--reject-typos       reject probable typos instead of routing them to review
--drop-unknown       drop domains DNS could not resolve
```

Two of these deserve comment.

**`--drop-role` is off by default**, and role accounts carry no score penalty.
A `sales@` alias at a healthy domain is *highly* likely to accept mail; that it
is worth little to an outbound campaign is a business judgement, not a
deliverability one. Those are kept as separate axes on purpose, so the score
stays honest and the routing decision stays yours.

**`--drop-unknown` is off by default** and should usually stay off. A resolver
having a bad minute is not evidence about a lead. Dropping on `unknown` deletes
real customers silently, which is the most expensive failure mode a prefilter
has — you never see what you lost.

---

## How it works

**Pass one** streams the input, validates and normalises every address, and
collects the distinct domains. Nothing is held in memory but the domain set and
the duplicate digests.

**The DNS stage** resolves only the distinct domains — the entire reason this
is tractable, since ten million addresses collapse to a few hundred thousand
domains. Results go into a SQLite cache with per-status TTLs (30 days for a
live domain, 7 for `NXDOMAIN`, 12 hours for `unknown`). The cache makes runs
resumable: interrupt it, restart it, and it continues from where it stopped.

**Pass two** re-reads the input, joins against the resolved domains, scores
each row and writes it to its bucket.

Reading the file twice rather than staging an intermediate is deliberate.
Syntax validation is pure CPU and costs about a minute across ten million rows;
staging that result to disk would cost gigabytes and a second serialisation
pass. The validator is deterministic, so pass two reproduces pass one exactly.

### The distinction the whole design rests on

There is a difference between *"this domain cannot receive mail"* and *"we
could not find out"*, and collapsing the second into the first is the most
expensive mistake a prefilter can make. It throws away real leads permanently
and silently, and the report still looks great.

So `unknown` is a first-class outcome, kept separate from `nxdomain`,
`null_mx` and `no_mail` all the way through to the output. SERVFAIL and REFUSED
are treated as retryable rather than as answers. Anything still unresolved at
the end is passed *through* to paid verification, not dropped.

The same principle drives the rest of the pipeline: probable typos go to
`review.csv` rather than being auto-corrected, because `gmial.com` is a real
registered domain with working MX and rewriting someone's address on a guess is
not a prefilter's job.

Stage two applies the identical rule at a different layer. A `550` is only read
as "no such mailbox" when the enhanced status code or the reply text actually
says so; a `550` mentioning blocklists, reputation or rate limits is recorded
as `blocked`, and a bare `550` with nothing to go on is *not guessed at*. The
asymmetry is deliberate: wrongly marking a live mailbox dead deletes a real
customer and is invisible afterwards, while wrongly marking a dead one
undetermined costs one vendor credit.

---

## Command reference

```
emailfilter export FILTER_DIR -o FILE     merge both stages into one verdict
emailfilter doctor --helo H --mail-from A   can this host verify over SMTP?
emailfilter serve                    web interface for both stages
emailfilter filter INPUT -o DIR      stage one: parse, dedupe, check domains
emailfilter verify INPUT -o DIR      stage two: probe mailboxes over SMTP
emailfilter check EMAIL...           explain the verdict for single addresses
emailfilter domains FILE             resolve a newline-delimited domain list
emailfilter sample -n N -o FILE      generate a synthetic list for testing
```

Input handling: gzip is transparent (`.csv.gz`), the delimiter is sniffed, and
the address column is auto-detected from the header (override with
`--email-column`, by name or 0-based index). Encoding errors are replaced
rather than fatal — a ten-million-row run should not die on row 4,812,003.

Useful flags: `--limit N` to trial a slice, `--refresh-cache` to ignore cached
DNS, `--aggressive-dedupe` to also collapse plus-tags and Gmail dot-aliases,
`--price-per-email` to match your vendor's quote in the cost report.

`--sort-by-score` writes `verify.csv` best-first, which matters when the budget
is capped rather than the list: `head -n 2000000` then gets you the two million
most likely to be deliverable instead of the first two million in file order.
Scores are integers 0-100, so this is a counting sort over 101 shard files —
one linear pass at constant memory. Measured on 2M rows it cost no additional
time (68.4s against 69.4s unsorted) and no additional memory (180 MiB against
181 MiB).

---

## Development

```bash
cd tools/email-filter
python3 -m unittest discover -s tests -v
```

155 tests, no dependencies, no network access required and no live mail servers
touched. The DNS layer is exercised against synthesised wire-format packets;
the SMTP layer runs against `tests/fakemta.py`, a scriptable local server that
reproduces the ways real mail exchangers misbehave — greylisting, mid-session
disconnects, catch-all acceptance, blocking the connecting IP — so each
behaviour gets a deterministic test instead of a live experiment on somebody
else's infrastructure.

Two of those tests assert the client never sends `DATA`: one at the session
level, one driving the full CLI.

The suite also covers the two concurrency bugs that were found and fixed during
development, both of which corrupted results rather than crashing:

- A DNS reply arriving after its query timed out could be delivered to an
  unrelated query that had recycled its message ID. An `A` response satisfying
  a waiting `MX` query made a healthy domain look like it had no mail
  exchanger. Replies are now matched on the question, not just the ID.
- The default receive buffer overflowed under burst, and the kernel dropped
  replies silently. Those losses surfaced as timeouts and then as `unknown`.

### Data files

`emailfilter/data/` holds the domain lists, one entry per line, `#` for
comments. `disposable_domains.txt` is seeded from the
[disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains)
blocklist (8,201 entries); refresh it by overwriting the file.
