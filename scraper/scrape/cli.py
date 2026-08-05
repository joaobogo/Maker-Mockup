"""Command line entrypoint: `scrape <command>`."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Optional

import typer
from rich.console import Console
from rich.table import Table

from . import export
from .db import DEFAULT_DB, Store
from .http import Http
from .sources import jobs as jobs_src
from .sources import maps as maps_src
from .sources import website as web_src

app = typer.Typer(
    add_completion=False,
    help="Personal scraper: job boards, Google Maps, and websites into one SQLite file.",
)
console = Console()

DB_OPT = typer.Option(DEFAULT_DB, "--db", help="SQLite file to write into.")
LIMIT_OPT = typer.Option(50, "--limit", "-n", help="Stop after this many records.")
DELAY_OPT = typer.Option(1.0, "--delay", help="Seconds between requests to the same host.")
ROBOTS_OPT = typer.Option(True, "--robots/--no-robots", help="Respect robots.txt.")
OUT_OPT = typer.Option(None, "--out", "-o", help="Also write results to this file (.csv/.json/.md).")


def _http(delay: float, robots: bool) -> Http:
    return Http(delay=delay, obey_robots=robots)


def _collect(records: Iterator, store: Store, kind: str, source: str, query: str, out: Optional[str]):
    """Drain a source into the DB, printing as it goes."""
    run_id = store.start_run(kind, source, query)
    new = total = 0
    saved = []
    try:
        for record in records:
            total += 1
            is_new = store.save(record, run_id)
            new += is_new
            saved.append(record)
            label = getattr(record, "title", None) or getattr(record, "name", None) or record.url
            console.print(f"  [green]+[/]" if is_new else "  [dim]·[/]", f"[dim]{label[:90]}[/]")
    except KeyboardInterrupt:
        store.end_run(run_id, total, "interrupted")
        console.print("[yellow]interrupted — partial results kept[/]")
    except Exception as exc:
        store.end_run(run_id, total, "error", str(exc))
        console.print(f"[red]error:[/] {exc}")
        raise typer.Exit(1)
    else:
        store.end_run(run_id, total)

    console.print(f"[bold]{total}[/] records ({new} new) → {store.path} [dim](run {run_id})[/]")
    if out:
        rows = store.select(kind, run_id=run_id)
        path = export.write(rows, out, Path(out).suffix.lstrip(".") or "csv")
        console.print(f"exported → {path}")
    return run_id


# ------------------------------------------------------------------ jobs
@app.command()
def jobs(
    source: str = typer.Argument(..., help=f"One of: {', '.join(jobs_src.REGISTRY)}"),
    query: str = typer.Option("", "--query", "-q", help="Keywords; all terms must match."),
    location: str = typer.Option("", "--location", "-l"),
    company: str = typer.Option("", "--company", "-c", help="Board slug for greenhouse/lever/ashby."),
    limit: int = LIMIT_OPT,
    remote: bool = typer.Option(False, "--remote", help="Remote only (linkedin)."),
    since_days: Optional[int] = typer.Option(None, "--since-days", help="Posted within N days (linkedin)."),
    headed: bool = typer.Option(False, "--headed", help="Show the browser (indeed)."),
    delay: float = DELAY_OPT,
    robots: bool = ROBOTS_OPT,
    db: Path = DB_OPT,
    out: Optional[str] = OUT_OPT,
):
    """Scrape a job board."""
    src = jobs_src.get(source)
    store = Store(db)
    console.print(f"[bold]{source}[/] · {query or '(everything)'} {location}")
    records = src.fetch(
        query=query,
        location=location,
        company=company,
        limit=limit,
        remote=remote,
        since_days=since_days,
        headless=not headed,
        http=_http(delay, robots),
    )
    _collect(records, store, "jobs", source, f"{query} {location} {company}".strip(), out)


# ------------------------------------------------------------------ maps
@app.command()
def maps(
    query: str = typer.Argument(..., help='e.g. "dentists in Porto"'),
    limit: int = LIMIT_OPT,
    details: bool = typer.Option(
        False, "--details", help="Open each result for phone/website/coords (~2s each)."
    ),
    lang: str = typer.Option("en", "--lang", help="Interface language; keep 'en' unless parsing breaks."),
    headed: bool = typer.Option(False, "--headed", help="Show the browser."),
    db: Path = DB_OPT,
    out: Optional[str] = OUT_OPT,
):
    """Scrape Google Maps search results."""
    src = maps_src.get()
    store = Store(db)
    console.print(f"[bold]google maps[/] · {query}{' (details)' if details else ''}")
    records = src.fetch(query=query, limit=limit, details=details, lang=lang, headless=not headed)
    _collect(records, store, "places", src.name, query, out)


# ------------------------------------------------------------------ site
@app.command()
def site(
    urls: list[str] = typer.Argument(None, help="URLs to scrape."),
    select: list[str] = typer.Option(
        None, "--select", "-s", help="name=css-selector. Repeatable. Supports ::attr(href) and ::list."
    ),
    url_file: Optional[Path] = typer.Option(None, "--file", "-f", help="File with one URL per line."),
    render: bool = typer.Option(False, "--render", help="Use a browser (for JS-rendered pages)."),
    keep_text: bool = typer.Option(False, "--text", help="Store the page's visible text too."),
    delay: float = DELAY_OPT,
    robots: bool = ROBOTS_OPT,
    db: Path = DB_OPT,
    out: Optional[str] = OUT_OPT,
):
    """Extract fields from webpages using CSS selectors."""
    targets = _targets(urls, url_file)
    selectors = web_src.parse_selectors(select or [])
    store = Store(db)
    console.print(f"[bold]site[/] · {len(targets)} url(s), {len(selectors)} selector(s)")
    records = web_src.get("site").fetch(
        urls=targets,
        selectors=selectors,
        render=render,
        keep_text=keep_text,
        http=_http(delay, robots),
    )
    _collect(records, store, "pages", "site", ",".join(selectors), out)


@app.command()
def contacts(
    urls: list[str] = typer.Argument(None, help="Sites to harvest."),
    url_file: Optional[Path] = typer.Option(None, "--file", "-f", help="File with one URL per line."),
    from_places: bool = typer.Option(
        False, "--from-places", help="Use website URLs already stored in the places table."
    ),
    run_id: Optional[int] = typer.Option(None, "--run", help="With --from-places, limit to one run."),
    max_pages: int = typer.Option(8, "--max-pages", help="Pages to crawl per site."),
    render: bool = typer.Option(False, "--render", help="Use a browser."),
    delay: float = DELAY_OPT,
    robots: bool = ROBOTS_OPT,
    db: Path = DB_OPT,
    out: Optional[str] = OUT_OPT,
):
    """Crawl sites for emails, phone numbers and social links."""
    store = Store(db)
    targets = list(urls or [])
    if from_places:
        targets += [
            r["website"] for r in store.select("places", run_id=run_id) if r["website"]
        ]
    targets = _targets(targets, url_file)
    console.print(f"[bold]contacts[/] · {len(targets)} site(s), up to {max_pages} pages each")
    records = web_src.get("contacts").fetch(
        urls=targets, max_pages=max_pages, render=render, http=_http(delay, robots)
    )
    _collect(records, store, "pages", "contacts", f"{len(targets)} sites", out)


# --------------------------------------------------------------- readback
@app.command("export")
def export_cmd(
    table: str = typer.Argument(..., help="jobs | places | pages"),
    out: str = typer.Option("export.csv", "--out", "-o"),
    fmt: Optional[str] = typer.Option(None, "--format", help="csv | json | md (default: from extension)."),
    run_id: Optional[int] = typer.Option(None, "--run"),
    source: Optional[str] = typer.Option(None, "--source"),
    since: Optional[str] = typer.Option(None, "--since", help="ISO date, e.g. 2026-08-01."),
    contains: Optional[str] = typer.Option(None, "--contains", help="Substring filter across columns."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n"),
    db: Path = DB_OPT,
):
    """Write stored records to a file."""
    store = Store(db)
    rows = store.select(table, run_id=run_id, source=source, since=since, contains=contains, limit=limit)
    path = export.write(rows, out, fmt or Path(out).suffix.lstrip(".") or "csv")
    console.print(f"{len(rows)} rows → {path}")


@app.command("list")
def list_cmd(
    table: str = typer.Argument(..., help="jobs | places | pages"),
    limit: int = typer.Option(20, "--limit", "-n"),
    source: Optional[str] = typer.Option(None, "--source"),
    contains: Optional[str] = typer.Option(None, "--contains"),
    db: Path = DB_OPT,
):
    """Show stored records in the terminal."""
    store = Store(db)
    rows = store.select(table, source=source, contains=contains, limit=limit)
    cols = {
        "jobs": ["title", "company", "location", "salary", "posted_at", "url"],
        "places": ["name", "category", "address", "phone", "website", "rating", "reviews"],
        "pages": ["url", "title", "emails", "phones"],
    }[table]
    grid = Table(*cols, show_lines=False, header_style="bold")
    for row in rows:
        grid.add_row(*[str(row[c] or "")[:48] for c in cols])
    console.print(grid)
    console.print(f"[dim]{len(rows)} of {store.counts()[table]} rows[/]")


@app.command()
def runs(limit: int = typer.Option(15, "--limit", "-n"), db: Path = DB_OPT):
    """Show recent scrape runs."""
    store = Store(db)
    grid = Table("id", "kind", "source", "query", "items", "status", "started", header_style="bold")
    for r in store.recent_runs(limit):
        grid.add_row(
            str(r["id"]), r["kind"], r["source"], (r["query"] or "")[:36],
            str(r["items"]), r["status"], (r["started_at"] or "")[:16],
        )
    console.print(grid)
    counts = store.counts()
    console.print("[dim]" + " · ".join(f"{k}: {v}" for k, v in counts.items()) + "[/]")


@app.command()
def sources():
    """List available sources."""
    console.print("[bold]jobs[/]     ", ", ".join(jobs_src.REGISTRY))
    console.print("[bold]places[/]   ", ", ".join(maps_src.REGISTRY))
    console.print("[bold]pages[/]    ", ", ".join(web_src.REGISTRY))


def _targets(urls: Optional[list[str]], url_file: Optional[Path]) -> list[str]:
    targets = list(urls or [])
    if url_file:
        targets += [l.strip() for l in Path(url_file).read_text().splitlines() if l.strip()]
    targets = [u if u.startswith("http") else f"https://{u}" for u in dict.fromkeys(targets)]
    if not targets:
        raise typer.BadParameter("no URLs given (pass them as arguments or via --file)")
    return targets


def main() -> None:
    app()


if __name__ == "__main__":
    main()
