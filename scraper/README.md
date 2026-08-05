# scrape

A small personal scraper. Three targets — **job boards**, **Google Maps**, **websites** —
one SQLite file, one CLI. No queues, no workers, no dashboard.

```bash
./setup.sh          # venv + deps + chromium + a starter recipes.yml
scrape run          # run every saved search
```

Or drive it one command at a time:

```bash
scrape jobs remoteok -q "python" -n 50
scrape maps "dentists in Porto" -n 40 --details
scrape contacts --from-places -o leads.csv
```

Everything lands in `data/scrape.db` (override with `--db` or `$SCRAPE_DB`). Re-running a
scrape **updates** existing rows instead of duplicating them — dedupe is by source + id/URL,
and every row carries `first_seen` / `last_seen`, so "what's new since Monday" is a filter.

## Install

```bash
cd scraper && ./setup.sh          # or: make setup
source .venv/bin/activate
scrape doctor                     # tells you what's missing, if anything
```

By hand, if you'd rather:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
pip install playwright && playwright install chromium   # maps, indeed, --render
```

Already have Chrome? Skip the download and point at it:
`export SCRAPE_BROWSER_PATH=/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome`
(`SKIP_BROWSER=1 ./setup.sh` skips the download entirely.)

## Saved searches

`scrape init` writes a `recipes.yml` — the handful of searches you actually run,
so you don't retype flags. Every key mirrors a CLI flag.

```yaml
db: data/scrape.db
export_dir: exports
defaults:
  delay: 1.0
  limit: 50

recipes:
  - name: remote-python
    kind: jobs
    source: remoteok
    query: python

  - name: porto-dentists
    kind: maps
    query: dentists in Porto
    limit: 40
    details: true

  - name: leads               # emails for every website the maps runs found
    kind: contacts
    from_places: true
    max_pages: 6

  - name: competitor-pricing
    kind: site
    urls: [https://example.com/pricing]
    selectors:
      title: h1
      price: .price
    enabled: false            # skipped by `scrape run`, still runnable by name
```

```bash
scrape run                    # everything enabled, in order
scrape run porto-dentists     # just one (runs even if enabled: false)
scrape run --dry-run          # show the plan, scrape nothing
scrape run --export           # also write exports/<name>-<date>.csv
scrape run --quiet            # summary only, for cron
```

Recipes run independently: one broken source logs an error, the rest carry on, and
the exit code is non-zero if anything failed — so cron can tell you about it.

## Job boards

```bash
scrape sources                                    # what's available
scrape jobs remoteok -q "python django" -n 50
scrape jobs weworkremotely -q "golang"
scrape jobs linkedin -q "data engineer" -l "Lisbon" --remote --since-days 7 -n 75
scrape jobs greenhouse -c stripe -q "backend"     # -c = the boards.greenhouse.io/<slug> name
scrape jobs lever -c netflix
scrape jobs ashby -c linear
scrape jobs hnhiring -q "remote rust"             # latest "Who is hiring?" thread
scrape jobs indeed -q "product manager" -l "Berlin" -n 30
```

| source | transport | notes |
|---|---|---|
| `remoteok` | JSON API | whole board in one request, filtered locally |
| `weworkremotely` | RSS | `-q` hits their search feed |
| `greenhouse` / `lever` / `ashby` | JSON API | per-company; needs `--company` |
| `hnhiring` | Algolia API | parses `company \| role \| location` headers, best-effort |
| `linkedin` | guest HTML endpoint | no login, but rate limited — keep `--delay 2` |
| `indeed` | Playwright | Cloudflare fights back; see below |

`indeed` is the fragile one. If it hits a challenge it says so — re-run with `--headed`,
solve it once, or just use the API-backed sources. The per-company boards
(greenhouse/lever/ashby) are the highest-signal option if you have a target list.

## Google Maps

```bash
scrape maps "dentists in Porto" -n 40
scrape maps "gyms in Lisbon" -n 60 --details -o gyms.csv
```

Drives a real browser: runs the search, scrolls the results feed until it stops growing,
reads each card. Cards give name, category, address, rating, reviews, and often a website.
`--details` opens every result for phone, website and coordinates — accurate, ~2s per place.

Google reshuffles its markup every few months. When extraction goes empty, the fix is the
`SELECTORS` dict at the top of `scrape/sources/maps.py`; nothing else hardcodes markup.
Keep `--lang en` unless you also adjust the rating regex.

## Websites

**Selector extraction** — one row per URL:

```bash
scrape site https://example.com/p/1 https://example.com/p/2 \
  -s "title=h1" -s "price=.price" -s "img=img.hero::attr(src)" -s "specs=li.spec::list"
scrape site -f urls.txt -s "title=h1" --render      # --render for JS-heavy pages
```

Selector syntax: `css`, `css::attr(name)`, `css::list` (join all matches with ` | `).

**Contact harvesting** — crawls a site's contact/about/imprint pages and pulls out emails,
phones and social links:

```bash
scrape contacts acme.com other.com --max-pages 8
scrape contacts --from-places -o leads.csv          # feed it every website Maps found
```

`--from-places` is the chain that makes this worth building: Maps gives you businesses,
this gives you their emails. Add `--run 7` to limit it to one scrape run.

## Getting data back out

```bash
scrape list jobs -n 20 --contains remote           # quick look in the terminal
scrape export jobs -o jobs.csv --since 2026-08-01
scrape export places -o places.json --source gmaps
scrape export pages -o leads.md --contains "@"
scrape runs                                        # history + row counts
```

Format comes from the extension (`.csv`, `.json`, `.md`) or `--format`.
The DB is plain SQLite — `sqlite3 data/scrape.db` and query it directly whenever the CLI
filters aren't enough.

## Being polite

`robots.txt` is respected by default (`--no-robots` to override), requests to the same host
are throttled (`--delay`, default 1s + jitter), and 429/5xx retry with backoff. Defaults are
tuned for personal-scale use — a few hundred records at a time, not continuous crawling.
Ctrl-C mid-run keeps whatever was already saved.

## Cron

```cron
0 8 * * * cd ~/scraper && .venv/bin/scrape run --quiet --export
```

Because upserts are keyed, the daily run only ever adds genuinely new postings; find them
with `scrape export jobs --since $(date -I)`.

## Layout

```
scrape/
  cli.py          # commands
  recipes.py      # recipes.yml -> saved searches
  runner.py       # drain a source into the store, log the run
  db.py           # SQLite schema + upsert
  models.py       # Job / Place / Page
  http.py         # throttling, retries, robots
  browser.py      # Playwright wrapper
  export.py       # csv / json / md
  sources/
    jobs.py       # one small class per board
    maps.py       # Google Maps
    website.py    # selector extraction + contact crawl
tests/            # offline: fixtures + a local http server, no network needed
```

Adding a source is one class with `name`, `kind`, and a `fetch()` that yields records —
then a line in that module's `REGISTRY`.

```bash
make test     # 19 tests, all offline
```
