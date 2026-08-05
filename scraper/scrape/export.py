"""CSV / JSON / Markdown output."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Sequence

from .db import row_to_dict


def write(rows: Sequence, path: str | Path, fmt: str = "csv") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [row_to_dict(r) for r in rows]

    if fmt == "json":
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    elif fmt == "csv":
        with path.open("w", newline="", encoding="utf-8") as fh:
            if not data:
                fh.write("")
            else:
                writer = csv.DictWriter(fh, fieldnames=list(data[0]), extrasaction="ignore")
                writer.writeheader()
                for row in data:
                    writer.writerow({k: json.dumps(v) if isinstance(v, (dict, list)) else v
                                     for k, v in row.items()})
    elif fmt == "md":
        if data:
            cols = [c for c in data[0] if c not in ("description", "text")]
            lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            for row in data:
                lines.append(
                    "| " + " | ".join(str(row.get(c, "")).replace("|", "/")[:80] for c in cols) + " |"
                )
            path.write_text("\n".join(lines), encoding="utf-8")
        else:
            path.write_text("_no rows_\n", encoding="utf-8")
    else:
        raise SystemExit(f"unknown format {fmt!r} (csv, json, md)")
    return path
