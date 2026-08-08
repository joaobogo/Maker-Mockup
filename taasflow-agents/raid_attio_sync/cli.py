"""Command line entry point: python -m raid_attio_sync <command>."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .attio import AttioAuthError, AttioClient, InMemoryAttio, normalize_task
from .config import Config, ConfigError
from .digest import load_decisions, save_decision
from .engine import SyncEngine
from .parse import attio_task_to_item
from .workbook import RaidWorkbook


def build_config(args) -> Config:
    overrides: dict = {}
    if getattr(args, "dry_run", None) is True:
        overrides["dry_run"] = True
    if getattr(args, "live", False):
        overrides["dry_run"] = False
    if getattr(args, "workbook", None):
        overrides["workbook_path"] = args.workbook
    if getattr(args, "full", False):
        overrides["attio"] = {"full_scan": True}
    return Config.load(config_path=getattr(args, "config", None), overrides=overrides)


def build_client(cfg: Config, args):
    if getattr(args, "mock", False):
        path = Path(getattr(args, "mock_tasks", "") or (cfg.state_dir / "mock-tasks.json"))
        tasks = []
        if path.exists():
            raw = json.loads(path.read_text())
            tasks = [normalize_task(t) for t in (raw.get("tasks") if isinstance(raw, dict) else raw)]
        # Persist back, so a sequence of rehearsal runs behaves like a workspace
        # that remembers -- otherwise every run starts from the seed and nothing
        # a run does can be observed by the next one.
        return InMemoryAttio(tasks, persist_path=path)
    return AttioClient.from_config(cfg)


# ---------- commands ----------


def cmd_sync(args) -> int:
    cfg = build_config(args)
    client = build_client(cfg, args)
    result = SyncEngine(cfg, client).run()
    return 1 if result.errors else 0


def cmd_export(args) -> int:
    cfg = build_config(args)
    client = build_client(cfg, args)
    with RaidWorkbook(cfg.workbook_path, cfg.data) as wb:
        raid_items = wb.read_workplan()
    attio_items = [attio_task_to_item(t) for t in client.list_tasks()]
    payload = {
        "raid": [i.to_json() for i in raid_items],
        "attio": [i.to_json() for i in attio_items],
    }
    cfg.export_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.export_path.write_text(json.dumps(payload, indent=2))
    print(f"{len(raid_items)} RAID rows + {len(attio_items)} Attio tasks -> {cfg.export_path}")
    return 0


def cmd_digest(args) -> int:
    cfg = build_config(args)
    path = cfg.state_dir / "digest-latest.md"
    if not path.exists():
        print("no digest yet — run a sync first")
        return 1
    print(path.read_text())
    return 0


def cmd_decide(args) -> int:
    cfg = build_config(args)
    verdict = args.verdict.lower()
    if verdict not in ("yes", "no"):
        print("verdict must be 'yes' or 'no'")
        return 2
    path = save_decision(cfg, args.pair_id, verdict)
    print(f"recorded {args.pair_id} = {verdict} in {path}")
    print("It commits on the next run.")
    return 0


def cmd_decisions(args) -> int:
    cfg = build_config(args)
    decisions = load_decisions(cfg)
    if not decisions:
        print("no decisions recorded")
        return 0
    for ident, verdict in decisions.items():
        print(f"{verdict:>3}  {ident}")
    return 0


def cmd_status(args) -> int:
    cfg = build_config(args)
    path = cfg.state_dir / "last-run.json"
    if not path.exists():
        print("no runs yet")
        return 1
    print(json.dumps(json.loads(path.read_text()), indent=2))
    return 0


def cmd_verify(args) -> int:
    """Cheap preflight: config, workbook, schema, client map, credentials."""
    problems: list[str] = []
    cfg = build_config(args)

    print(f"config       : ok  (dry_run={cfg.dry_run})")
    print(f"workbook     : {cfg.workbook_path}")

    if not cfg.workbook_path.exists():
        problems.append("workbook does not exist")
        print("               MISSING")
    else:
        try:
            with RaidWorkbook(cfg.workbook_path, cfg.data) as wb:
                sheets = [ws.title for ws in wb.wb.worksheets]
                print(f"               sheets: {sheets}")
                rows = wb.read_workplan()
                print(f"               {len(rows)} RAID rows, "
                      f"{sum(1 for r in rows if r.attio_id)} already linked")
                try:
                    wb.check_writable()
                    print("               writable: yes")
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"workbook not writable: {exc}")
                    print(f"               writable: NO ({exc})")
                unresolved = cfg.unresolved_clients([r.client for r in rows])
                if unresolved:
                    print(f"               clients not mapped: {unresolved}")
        except Exception as exc:  # noqa: BLE001
            problems.append(str(exc))
            print(f"               ERROR: {exc}")

    verified = sum(
        1 for e in (cfg._clients_doc.get("clients") or {}).values() if e.get("verified")
    )
    total = len(cfg._clients_doc.get("clients") or {})
    print(f"clients.json : {verified}/{total} verified against the live workspace")

    if getattr(args, "mock", False):
        print("attio        : mock transport")
    else:
        try:
            AttioClient.from_config(cfg)
            print("attio        : api key present")
        except AttioAuthError as exc:
            problems.append(str(exc))
            print(f"attio        : {exc}")

    print()
    if problems:
        print(f"{len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("all checks passed")
    return 0


# ---------- wiring ----------


def build_parser() -> argparse.ArgumentParser:
    # Shared flags, accepted on either side of the subcommand. SUPPRESS keeps the
    # subparser copies from clobbering a value given before the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="path to config.json")
    common.add_argument("--workbook", default=argparse.SUPPRESS,
                        help="override workbook_path (use a COPY while testing)")
    common.add_argument("--mock", action="store_true", default=argparse.SUPPRESS,
                        help="use the in-memory Attio transport")
    common.add_argument("--mock-tasks", default=argparse.SUPPRESS,
                        help="JSON file of tasks to seed the mock transport")
    common.add_argument("--live", action="store_true", default=argparse.SUPPRESS,
                        help="actually write (overrides dry_run)")
    common.add_argument("--dry-run", dest="dry_run", action="store_true",
                        default=argparse.SUPPRESS, help="force dry run")
    common.add_argument("--full", action="store_true", default=argparse.SUPPRESS,
                        help="scan all Attio tasks, not just the last 24h")

    parser = argparse.ArgumentParser(
        prog="raid_attio_sync", description=__doc__, parents=[common]
    )

    sub = parser.add_subparsers(dest="command")

    def add(name: str, help_text: str, func):
        child = sub.add_parser(name, help=help_text, parents=[common])
        child.set_defaults(func=func)
        return child

    add("sync", "the nightly reconcile (default)", cmd_sync)
    add("export", "write /tmp/sync-input.json and stop", cmd_export)
    add("digest", "print the latest digest", cmd_digest)
    add("status", "print the last run result", cmd_status)
    add("verify", "preflight checks", cmd_verify)
    add("decisions", "list recorded pair decisions", cmd_decisions)

    decide = add("decide", "answer a digest pair; commits next run", cmd_decide)
    decide.add_argument("pair_id")
    decide.add_argument("verdict", choices=["yes", "no"])

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args.func = cmd_sync
    try:
        return args.func(args)
    except (ConfigError, AttioAuthError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
