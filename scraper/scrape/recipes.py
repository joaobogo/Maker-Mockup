"""Saved searches.

A recipes file turns "the six things I actually scrape" into one command:

    scrape run                # everything enabled
    scrape run porto-dentists # just one

Same options as the CLI flags, spelled out in YAML so cron can run them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from rich.console import Console
from rich.table import Table

from .db import DEFAULT_DB, Store
from .http import Http
from .runner import Result, collect
from .sources import jobs as jobs_src
from .sources import maps as maps_src
from .sources import website as web_src

DEFAULT_PATH = Path("recipes.yml")
KINDS = ("jobs", "maps", "site", "contacts")

TEMPLATE = """\
# Saved searches. Run them all with `scrape run`, or one with `scrape run <name>`.
# Every key mirrors a CLI flag. Delete what you don't need.

db: data/scrape.db
export_dir: exports          # `scrape run --export` writes <name>-<date>.csv here

defaults:
  delay: 1.0                 # seconds between requests to the same host
  robots: true               # respect robots.txt
  limit: 50

recipes:
  - name: remote-python
    kind: jobs
    source: remoteok
    query: python

  - name: lisbon-data
    kind: jobs
    source: linkedin
    query: data engineer
    location: Lisbon
    since_days: 7
    delay: 2.0               # LinkedIn rate limits; go slower
    enabled: false

  - name: stripe-board
    kind: jobs
    source: greenhouse
    company: stripe
    query: backend
    enabled: false

  - name: porto-dentists
    kind: maps
    query: dentists in Porto
    limit: 40
    details: true            # opens each result for phone/website/coords
    enabled: false

  - name: leads
    kind: contacts           # emails/phones for every website the maps runs found
    from_places: true
    max_pages: 6
    enabled: false

  - name: competitor-pricing
    kind: site
    urls:
      - https://example.com/pricing
    selectors:
      title: h1
      price: .price
      features: li.feature::list
    enabled: false
"""


@dataclass
class Recipe:
    name: str
    kind: str
    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def source(self) -> str:
        if self.kind == "jobs":
            return self.options.get("source", "remoteok")
        return {"maps": "gmaps", "site": "site", "contacts": "contacts"}[self.kind]

    @property
    def table(self) -> str:
        return {"jobs": "jobs", "maps": "places", "site": "pages", "contacts": "pages"}[self.kind]

    def describe(self) -> str:
        bits = [self.options.get("query", ""), self.options.get("location", ""),
                self.options.get("company", "")]
        urls = self.options.get("urls") or []
        if urls:
            bits.append(f"{len(urls)} url(s)")
        if self.options.get("from_places"):
            bits.append("from stored places")
        return " ".join(b for b in bits if b) or "(no query)"


@dataclass
class Config:
    path: Path
    db: Path = DEFAULT_DB
    export_dir: Path = Path("exports")
    recipes: list[Recipe] = field(default_factory=list)

    def select(self, names: list[str] | None) -> list[Recipe]:
        if not names:
            return [r for r in self.recipes if r.enabled]
        known = {r.name: r for r in self.recipes}
        missing = [n for n in names if n not in known]
        if missing:
            raise SystemExit(
                f"no recipe named {', '.join(missing)}. available: "
                + ", ".join(r.name for r in self.recipes)
            )
        return [known[n] for n in names]  # explicit name beats `enabled: false`


def load(path: Path | str = DEFAULT_PATH) -> Config:
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"{path} not found — run `scrape init` to create one.")

    raw_text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        raw = json.loads(raw_text)
    else:
        try:
            import yaml
        except ImportError:
            raise SystemExit("YAML recipes need PyYAML: pip install pyyaml (or use a .json file)")
        raw = yaml.safe_load(raw_text) or {}

    defaults = raw.get("defaults") or {}
    config = Config(
        path=path,
        db=Path(raw.get("db") or DEFAULT_DB),
        export_dir=Path(raw.get("export_dir") or "exports"),
    )
    for entry in raw.get("recipes") or []:
        entry = dict(entry)
        name = entry.pop("name", None)
        kind = entry.pop("kind", None)
        if not name or kind not in KINDS:
            raise SystemExit(f"recipe {name or entry!r} needs a name and kind ({', '.join(KINDS)})")
        enabled = entry.pop("enabled", True)
        config.recipes.append(
            Recipe(name=name, kind=kind, enabled=enabled, options={**defaults, **entry})
        )
    return config


def records_for(recipe: Recipe, store: Store) -> Iterator:
    """Turn a recipe into the record stream its source produces."""
    opts = dict(recipe.options)
    http = Http(delay=float(opts.pop("delay", 1.0)), obey_robots=bool(opts.pop("robots", True)))
    headless = not opts.pop("headed", False)

    if recipe.kind == "jobs":
        src = jobs_src.get(opts.pop("source", "remoteok"))
        return src.fetch(http=http, headless=headless, **opts)

    if recipe.kind == "maps":
        opts.pop("source", None)
        return maps_src.get().fetch(headless=headless, **opts)

    if recipe.kind == "site":
        urls = opts.pop("urls", [])
        if not urls:
            raise SystemExit(f"recipe {recipe.name!r} needs `urls`")
        return web_src.get("site").fetch(
            urls=urls, selectors=opts.pop("selectors", {}) or {}, http=http, **opts
        )

    # contacts
    urls = list(opts.pop("urls", []) or [])
    if opts.pop("from_places", False):
        urls += [r["website"] for r in store.select("places") if r["website"]]
    if not urls:
        raise SystemExit(f"recipe {recipe.name!r} has no sites (set `urls` or `from_places: true`)")
    opts.pop("limit", None)  # not a contacts option
    return web_src.get("contacts").fetch(urls=list(dict.fromkeys(urls)), http=http, **opts)


def run(
    config: Config,
    names: list[str] | None = None,
    console: Console | None = None,
    do_export: bool = False,
    dry_run: bool = False,
    verbose: bool = True,
) -> list[tuple[Recipe, Result | None]]:
    console = console or Console()
    chosen = config.select(names)
    if not chosen:
        console.print("[yellow]nothing enabled in[/] " + str(config.path))
        return []

    if dry_run:
        for r in chosen:
            console.print(f"[bold]{r.name}[/] [dim]{r.kind}/{r.source}[/] · {r.describe()}")
        return [(r, None) for r in chosen]

    store = Store(config.db)
    results: list[tuple[Recipe, Result | None]] = []
    for recipe in chosen:
        console.print(f"[bold cyan]{recipe.name}[/] [dim]{recipe.kind}/{recipe.source}[/] · {recipe.describe()}")
        out = None
        if do_export:
            out = config.export_dir / f"{recipe.name}-{date.today().isoformat()}.csv"
        try:
            records = records_for(recipe, store)
        except (SystemExit, ValueError) as exc:
            console.print(f"  [red]skipped:[/] {exc}")
            results.append((recipe, Result(run_id=0, status="error", error=str(exc))))
            continue
        results.append((
            recipe,
            collect(records, store, recipe.table, recipe.source, recipe.describe(),
                    out=out, console=console, verbose=verbose),
        ))

    _summary(results, console, store)
    return results


def _summary(results, console: Console, store: Store) -> None:
    grid = Table("recipe", "found", "new", "status", header_style="bold", title="run summary")
    for recipe, result in results:
        if result is None:
            continue
        grid.add_row(
            recipe.name,
            str(result.total),
            f"[green]{result.new}[/]" if result.new else "0",
            "[green]ok[/]" if result.ok else f"[red]{result.status}[/]",
        )
    console.print(grid)
    console.print("[dim]" + " · ".join(f"{k}: {v}" for k, v in store.counts().items()) + f" → {store.path}[/]")


def init(path: Path | str = DEFAULT_PATH, force: bool = False) -> Path:
    path = Path(path)
    if path.exists() and not force:
        raise SystemExit(f"{path} already exists (pass --force to overwrite)")
    path.write_text(TEMPLATE, encoding="utf-8")
    return path
