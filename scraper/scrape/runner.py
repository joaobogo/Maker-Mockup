"""Shared execution path: drain a source into the store, report what happened."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

from rich.console import Console

from . import export
from .db import Store


@dataclass
class Result:
    run_id: int
    total: int = 0
    new: int = 0
    status: str = "ok"
    error: str = ""
    exported: Optional[Path] = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def collect(
    records: Iterator,
    store: Store,
    kind: str,
    source: str,
    query: str = "",
    out: str | Path | None = None,
    console: Console | None = None,
    verbose: bool = True,
) -> Result:
    """Pull every record from a source, upsert it, and log the run.

    Never raises for scrape-time failures — the caller gets a Result with the
    error on it, so a batch of recipes can keep going after one bad source.
    """
    console = console or Console()
    result = Result(run_id=store.start_run(kind, source, query))

    try:
        for record in records:
            result.total += 1
            is_new = store.save(record, result.run_id)
            result.new += is_new
            if verbose:
                label = getattr(record, "title", None) or getattr(record, "name", None) or record.url
                console.print("  [green]+[/]" if is_new else "  [dim]·[/]", f"[dim]{str(label)[:90]}[/]")
    except KeyboardInterrupt:
        result.status = "interrupted"
        store.end_run(result.run_id, result.total, "interrupted")
        console.print("[yellow]interrupted — partial results kept[/]")
        raise
    except Exception as exc:  # a broken source shouldn't take the batch down
        result.status = "error"
        result.error = str(exc)
        store.end_run(result.run_id, result.total, "error", str(exc))
        console.print(f"  [red]error:[/] {exc}")
        return result

    store.end_run(result.run_id, result.total)
    console.print(
        f"  [bold]{result.total}[/] records ({result.new} new) [dim]run {result.run_id}[/]"
    )

    if out:
        rows = store.select(kind, run_id=result.run_id)
        result.exported = export.write(rows, out, Path(out).suffix.lstrip(".") or "csv")
        console.print(f"  exported → {result.exported}")
    return result
