"""Command line interface."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import sys
import time
from pathlib import Path

from . import __version__
from . import classify as classify_mod
from . import syntax as syntax_mod
from .dnsclient import DEFAULT_RESOLVERS
from .domaincache import DomainCache
from .pipeline import (
    Pipeline,
    RunConfig,
    open_text,
    resolve_email_column,
    sniff_delimiter,
)
from .report import write_reports, write_smtp_reports
from .resolve import STATUS_UNKNOWN, resolve_domains_sync
from .scoring import Policy, score_address
from .verify import (
    VerifyConfig,
    VerifyStats,
    iter_csv_addresses,
    preflight,
    resolve_missing_mx,
    run_rounds,
    write_outputs,
)
from .verifycache import VerifyCache


def _policy_from_args(args: argparse.Namespace) -> Policy:
    return Policy(
        reject_below=args.reject_below,
        drop_disposable=not args.keep_disposable,
        drop_role=args.drop_role,
        drop_free=args.drop_free,
        review_typos=not args.reject_typos,
        drop_unknown=args.drop_unknown,
    )


def _add_policy_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("filtering policy")
    group.add_argument(
        "--reject-below",
        type=int,
        default=30,
        metavar="N",
        help="reject addresses scoring below N out of 100 (default: 30)",
    )
    group.add_argument(
        "--keep-disposable",
        action="store_true",
        help="keep throwaway-mailbox domains instead of rejecting them",
    )
    group.add_argument(
        "--drop-role",
        action="store_true",
        help="reject role mailboxes such as info@ and sales@",
    )
    group.add_argument(
        "--drop-free",
        action="store_true",
        help="reject consumer mailbox providers such as gmail.com",
    )
    group.add_argument(
        "--reject-typos",
        action="store_true",
        help="reject probable domain typos outright instead of routing them "
        "to review.csv",
    )
    group.add_argument(
        "--drop-unknown",
        action="store_true",
        help="reject domains DNS could not resolve. Off by default: a "
        "resolver failure is not evidence about a lead",
    )


def _add_dns_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("DNS")
    group.add_argument(
        "--concurrency",
        type=int,
        default=50,
        metavar="N",
        help="concurrent DNS queries in flight (default: 50). Public "
        "resolvers stop rewarding more than this; raise it only when "
        "pointing --resolvers at a resolver you run yourself",
    )
    group.add_argument(
        "--qps",
        type=float,
        default=100.0,
        metavar="N",
        help="starting query rate, adjusted automatically as the resolvers "
        "push back (default: 100). With a local recursive resolver, start "
        "at several thousand",
    )
    group.add_argument(
        "--resolvers",
        default=",".join(DEFAULT_RESOLVERS),
        metavar="IP,IP",
        help=f"comma-separated resolver addresses (default: {','.join(DEFAULT_RESOLVERS)})",
    )
    group.add_argument(
        "--dns-timeout",
        type=float,
        default=3.0,
        metavar="SECONDS",
        help="per-attempt DNS timeout (default: 3.0)",
    )
    group.add_argument(
        "--dns-attempts",
        type=int,
        default=3,
        metavar="N",
        help="attempts per query before giving up (default: 3)",
    )


def cmd_filter(args: argparse.Namespace) -> int:
    config = RunConfig(
        input_path=Path(args.input),
        output_dir=Path(args.output),
        cache_path=Path(args.cache),
        email_column=args.email_column,
        delimiter=args.delimiter,
        has_header=not args.no_header,
        dedupe=not args.no_dedupe,
        aggressive_dedupe=args.aggressive_dedupe,
        detect_typos=not args.no_typo_check,
        sort_by_score=args.sort_by_score,
        policy=_policy_from_args(args),
        concurrency=args.concurrency,
        resolvers=[r.strip() for r in args.resolvers.split(",") if r.strip()],
        dns_timeout=args.dns_timeout,
        dns_attempts=args.dns_attempts,
        qps=args.qps,
        limit=args.limit,
        skip_dns=args.skip_dns,
        refresh_cache=args.refresh_cache,
        progress_every=args.progress_every,
        write_domains=not args.no_domain_report,
        quiet=args.quiet,
    )

    pipeline = Pipeline(config)
    stats, paths = pipeline.run()
    json_path, md_path = write_reports(
        config.output_dir, stats, config.policy, args.price_per_email
    )

    if not args.quiet:
        print("", file=sys.stderr)
        print(md_path.read_text(encoding="utf-8"), file=sys.stderr)
        print(f"Outputs written to {config.output_dir}/", file=sys.stderr)
        for bucket, path in paths.items():
            print(f"  {bucket:8s} {path}", file=sys.stderr)
        print(f"  report   {md_path}", file=sys.stderr)
        print(f"  report   {json_path}", file=sys.stderr)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """Explain the verdict for one or more addresses."""
    policy = _policy_from_args(args)
    resolvers = [r.strip() for r in args.resolvers.split(",") if r.strip()]
    results = []

    with DomainCache(Path(args.cache)) as cache:
        parsed = [(raw, syntax_mod.validate(raw)) for raw in args.emails]
        domains = {r.domain for _, r in parsed if r.ok}
        if domains and not args.skip_dns:
            resolve_domains_sync(
                sorted(domains - cache.fresh_statuses().keys()),
                cache,
                concurrency=min(args.concurrency, max(1, len(domains))),
                resolvers=tuple(resolvers) if resolvers else DEFAULT_RESOLVERS,
                timeout=args.dns_timeout,
                attempts=args.dns_attempts,
                qps=args.qps,
            )
        statuses = cache.fresh_statuses()

        for raw, result in parsed:
            classification = (
                classify_mod.classify(result.local, result.domain)
                if result.ok
                else classify_mod.Classification()
            )
            status = statuses.get(result.domain, STATUS_UNKNOWN) if result.ok else ""
            verdict = score_address(
                syntax_ok=result.ok,
                syntax_reason=result.reason,
                classification=classification,
                domain_status=status or STATUS_UNKNOWN,
                policy=policy,
            )
            record = cache.get(result.domain) if result.ok else None
            results.append(
                {
                    "input": raw,
                    "normalised": result.email,
                    "syntax_ok": result.ok,
                    "syntax_reason": result.reason,
                    "domain": result.domain,
                    "domain_status": status,
                    "mx_hosts": record.mx_hosts if record else "",
                    "flags": classification.flags,
                    "suggested_domain": classification.typo_suggestion,
                    "score": verdict.score,
                    "bucket": verdict.bucket,
                    "reason": verdict.reason,
                }
            )

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for item in results:
            print(f"{item['input']}")
            print(f"  normalised   {item['normalised'] or '-'}")
            print(f"  syntax       {'ok' if item['syntax_ok'] else item['syntax_reason']}")
            print(f"  domain       {item['domain'] or '-'} [{item['domain_status'] or '-'}]")
            if item["mx_hosts"]:
                print(f"  mx           {item['mx_hosts']}")
            if item["flags"]:
                print(f"  flags        {item['flags']}")
            print(f"  score        {item['score']}/100")
            print(f"  verdict      {item['bucket']} ({item['reason']})")
            print("")
    return 0


def cmd_domains(args: argparse.Namespace) -> int:
    """Resolve a newline-delimited list of domains into the cache."""
    path = Path(args.input)
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        domains = sorted(
            {
                line.strip().lower().lstrip("@")
                for line in handle
                if line.strip() and not line.startswith("#")
            }
        )
    print(f"{len(domains):,} distinct domains", file=sys.stderr)

    with DomainCache(Path(args.cache)) as cache:
        todo = sorted(set(domains) - cache.fresh_statuses().keys())
        print(f"{len(todo):,} need resolving", file=sys.stderr)

        def progress(done: int, total: int, counts) -> None:
            print(f"  {done:,}/{total:,}", file=sys.stderr, flush=True)

        if todo:
            resolve_domains_sync(
                todo,
                cache,
                concurrency=args.concurrency,
                resolvers=tuple(r.strip() for r in args.resolvers.split(",") if r.strip()),
                timeout=args.dns_timeout,
                attempts=args.dns_attempts,
                qps=args.qps,
                progress=progress,
                progress_every=max(1, len(todo) // 20),
            )
        counts = cache.status_counts()
    for status, count in counts.most_common():
        print(f"{status:12s} {count:,}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Probe the remaining addresses over SMTP."""
    input_path = Path(args.input)
    output_dir = Path(args.output)
    delimiter = sniff_delimiter(input_path, args.delimiter)

    with open_text(input_path) as handle:
        header = [c.strip() for c in next(csv.reader(handle, delimiter=delimiter), [])]
    if not header:
        print(f"error: {input_path} is empty", file=sys.stderr)
        return 2

    # Prefer the normalised column written by the filter stage.
    column = args.email_column
    if column is None and "ef_email" in header:
        column = "ef_email"
    index = resolve_email_column(header, column)

    try:
        config = VerifyConfig(
            helo=args.helo,
            mail_from=args.mail_from,
            port=args.port,
            timeout=args.smtp_timeout,
            probe_delay=args.probe_delay,
            max_probes_per_session=args.max_probes_per_session,
            domain_concurrency=args.domain_concurrency,
            max_attempts=max(args.rounds, 1),
            detect_catch_all=not args.no_catch_all_check,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    domain_cache = DomainCache(Path(args.cache))
    verify_cache = VerifyCache(Path(args.verify_cache))
    try:
        added = verify_cache.enqueue(
            (email, domain)
            for _row, email, domain in iter_csv_addresses(
                input_path, delimiter, index, not args.no_header
            )
            if email
        )
        print(
            f"queued {added:,} new addresses ({len(verify_cache):,} total)",
            file=sys.stderr,
        )

        missing = resolve_missing_mx(
            verify_cache,
            domain_cache,
            config,
            dns_kwargs={
                "concurrency": args.concurrency,
                "resolvers": tuple(
                    r.strip() for r in args.resolvers.split(",") if r.strip()
                ),
                "timeout": args.dns_timeout,
                "attempts": args.dns_attempts,
                "qps": args.qps,
            },
        )
        if missing:
            print(f"resolved MX for {missing:,} domains", file=sys.stderr)

        pending = verify_cache.pending_domains(config.max_attempts)
        if not args.skip_preflight and pending:
            problem = asyncio.run(
                preflight(domain_cache, config, [d for d, _ in pending])
            )
            if problem:
                print(f"error: {problem}", file=sys.stderr)
                return 3
            print("preflight ok: port 25 reachable", file=sys.stderr)

        def progress(stats: VerifyStats) -> None:
            print(
                f"  smtp: {stats.addresses_done:,} probed across "
                f"{stats.domains_done:,} domains · "
                f"{stats.statuses.get('deliverable', 0):,} deliverable",
                file=sys.stderr,
                flush=True,
            )

        def on_phase(phase: str, info: dict) -> None:
            if phase == "waiting":
                print(
                    f"waiting {info['seconds']}s before round {info['round']} "
                    "(greylisting needs time to clear)",
                    file=sys.stderr,
                )

        total = run_rounds(
            verify_cache,
            domain_cache,
            config,
            rounds=args.rounds,
            retry_after=args.retry_after,
            progress=progress,
            on_phase=on_phase,
        )

        paths = write_outputs(
            input_path, output_dir, delimiter, index, not args.no_header,
            header, verify_cache,
        )
        json_path, md_path = write_smtp_reports(output_dir, total, args.price_per_email)
    finally:
        domain_cache.close()
        verify_cache.close()

    print("", file=sys.stderr)
    print(md_path.read_text(encoding="utf-8"), file=sys.stderr)
    for name, path in paths.items():
        print(f"  {name:14s} {path}", file=sys.stderr)
    print(f"  report         {md_path}", file=sys.stderr)
    print(f"  report         {json_path}", file=sys.stderr)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Merge both stages into one final answer per address."""
    from .export import export, render

    try:
        stats, paths = export(
            Path(args.filter_dir),
            Path(args.output),
            verify_cache_path=Path(args.verify_cache) if args.verify_cache else None,
            write_mailable=not args.no_mailable,
            write_suppression=not args.no_suppression,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(render(stats, paths), file=sys.stderr)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Report whether this host can verify addresses over SMTP."""
    from .doctor import diagnose_sync, render

    diagnosis = diagnose_sync(
        args.helo, args.mail_from, port=args.port, skip_smtp=args.skip_smtp
    )
    print(render(diagnosis))
    return 0 if diagnosis.can_verify else 1


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the local web interface."""
    from .web import serve

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.allow_remote:
        print(
            f"error: refusing to bind {args.host}. This interface has no "
            "authentication and can read any CSV path the machine can see. "
            "Pass --allow-remote if you understand that and the network is "
            "trusted.",
            file=sys.stderr,
        )
        return 2

    server = serve(
        host=args.host,
        port=args.port,
        workdir=Path(args.workdir),
        cache_path=Path(args.cache),
        verbose=args.verbose,
    )
    shown = "localhost" if args.host in ("127.0.0.1", "::1") else args.host
    print(f"emailfilter ui  \u2192  http://{shown}:{args.port}", file=sys.stderr)
    print(f"runs stored in  {Path(args.workdir).resolve()}", file=sys.stderr)
    if args.allow_remote:
        print(
            "WARNING: reachable off this machine, with no authentication.",
            file=sys.stderr,
        )
    print("Ctrl-C to stop.", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping", file=sys.stderr)
    finally:
        server.server_close()
    return 0


def cmd_sample(args: argparse.Namespace) -> int:
    """Generate a synthetic list for benchmarking and smoke tests."""
    rng = random.Random(args.seed)
    live = ["gmail.com", "yahoo.com", "outlook.com", "protonmail.com", "icloud.com"]
    corporate = [f"company{i}.com" for i in range(1, 60)]
    broken = [
        "no-at-sign", "double@@at.com", "trailing.dot.@acme.com",
        "spaces in@acme.com", "missing-tld@acme", "@nolocal.com",
        "bad..dots@acme.com", "unicode✉@acme.com",
    ]
    typos = ["gmial.com", "gmai.com", "yaho.com", "hotmial.com", "outlok.com"]
    disposable = ["mailinator.com", "10minutemail.com", "guerrillamail.com"]
    roles = ["info", "sales", "support", "admin", "noreply"]
    names = ["jane", "john", "amir", "sofia", "wei", "priya", "diego", "lena"]

    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write("first_name,company,email\n")
        for i in range(args.rows):
            roll = rng.random()
            if roll < 0.06:
                email = rng.choice(broken)
            elif roll < 0.11:
                email = f"{rng.choice(names)}@{rng.choice(typos)}"
            elif roll < 0.15:
                email = f"{rng.choice(names)}{i}@{rng.choice(disposable)}"
            elif roll < 0.22:
                email = f"{rng.choice(roles)}@{rng.choice(corporate)}"
            elif roll < 0.30:
                email = f"{rng.choice(names)}{i}@nonexistent-{i % 500}-zzq.example"
            elif roll < 0.40:
                email = f"{rng.choice(names)}{rng.randrange(50)}@{rng.choice(live)}"
            else:
                email = f"{rng.choice(names)}.{i}@{rng.choice(corporate)}"
            handle.write(f"{rng.choice(names).title()},Acme {i % 90},{email}\n")
    print(f"wrote {args.rows:,} rows to {path}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="emailfilter",
        description=(
            "Prefilter a bulk email list before paying a verification vendor. "
            "Removes syntax failures, duplicates, dead domains, throwaway "
            "mailboxes and probable typos, then scores what is left."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # filter -------------------------------------------------------------
    p_filter = sub.add_parser("filter", help="run the full pipeline over a CSV")
    p_filter.add_argument("input", help="input CSV or CSV.GZ (use - for stdin)")
    p_filter.add_argument(
        "-o", "--output", default="out", metavar="DIR",
        help="output directory (default: out)",
    )
    p_filter.add_argument(
        "--cache", default="domain-cache.sqlite", metavar="PATH",
        help="domain lookup cache; reuse it across runs (default: domain-cache.sqlite)",
    )
    p_filter.add_argument(
        "--email-column", metavar="NAME|INDEX",
        help="column holding the address; auto-detected from the header if omitted",
    )
    p_filter.add_argument("--delimiter", metavar="CHAR", help="override delimiter sniffing")
    p_filter.add_argument("--no-header", action="store_true", help="input has no header row")
    p_filter.add_argument("--no-dedupe", action="store_true", help="keep duplicate addresses")
    p_filter.add_argument(
        "--aggressive-dedupe", action="store_true",
        help="also collapse plus-tags and Gmail dot aliases",
    )
    p_filter.add_argument(
        "--no-typo-check", action="store_true", help="skip near-miss domain detection"
    )
    p_filter.add_argument(
        "--sort-by-score", action="store_true",
        help="write verify.csv ordered best-first, so a capped budget can take "
        "the top slice of the file rather than an arbitrary one",
    )
    p_filter.add_argument(
        "--no-domain-report", action="store_true", help="skip writing domains.csv"
    )
    p_filter.add_argument(
        "--skip-dns", action="store_true",
        help="syntax and policy only; every domain is treated as unknown",
    )
    p_filter.add_argument(
        "--refresh-cache", action="store_true", help="re-resolve every domain, ignoring the cache"
    )
    p_filter.add_argument(
        "--limit", type=int, metavar="N", help="process only the first N data rows"
    )
    p_filter.add_argument(
        "--price-per-email", type=float, default=0.0008, metavar="USD",
        help="vendor price per address, used for the savings estimate (default: 0.0008)",
    )
    p_filter.add_argument(
        "--progress-every", type=int, default=250_000, metavar="N",
        help="rows between progress lines (default: 250000)",
    )
    p_filter.add_argument("-q", "--quiet", action="store_true", help="suppress progress output")
    _add_policy_args(p_filter)
    _add_dns_args(p_filter)
    p_filter.set_defaults(func=cmd_filter)

    # check --------------------------------------------------------------
    p_check = sub.add_parser("check", help="explain the verdict for individual addresses")
    p_check.add_argument("emails", nargs="+")
    p_check.add_argument("--cache", default="domain-cache.sqlite", metavar="PATH")
    p_check.add_argument("--json", action="store_true", help="emit JSON")
    p_check.add_argument("--skip-dns", action="store_true")
    _add_policy_args(p_check)
    _add_dns_args(p_check)
    p_check.set_defaults(func=cmd_check)

    # domains ------------------------------------------------------------
    p_domains = sub.add_parser("domains", help="resolve a newline-delimited domain list")
    p_domains.add_argument("input")
    p_domains.add_argument("--cache", default="domain-cache.sqlite", metavar="PATH")
    _add_dns_args(p_domains)
    p_domains.set_defaults(func=cmd_domains)

    # verify -------------------------------------------------------------
    p_verify = sub.add_parser(
        "verify",
        help="probe remaining addresses over SMTP (needs outbound port 25)",
        description=(
            "Ask each receiving mail server whether it would accept the "
            "recipient, stopping at RCPT TO. Never sends mail. Requires "
            "outbound port 25, a hostname that resolves to this machine, and "
            "a sender address at a domain you control."
        ),
    )
    p_verify.add_argument("input", help="CSV to verify, typically out/verify.csv")
    p_verify.add_argument("-o", "--output", default="out/smtp", metavar="DIR")
    p_verify.add_argument(
        "--helo", required=True, metavar="HOSTNAME",
        help="name to send in EHLO; must resolve to this machine's IP",
    )
    p_verify.add_argument(
        "--mail-from", required=True, metavar="ADDRESS",
        help="envelope sender; must be at a domain you control",
    )
    p_verify.add_argument("--cache", default="domain-cache.sqlite", metavar="PATH",
                          help="domain cache from the filter stage")
    p_verify.add_argument("--verify-cache", default="verify-cache.sqlite", metavar="PATH",
                          help="resumable SMTP result store (default: verify-cache.sqlite)")
    p_verify.add_argument("--email-column", metavar="NAME|INDEX")
    p_verify.add_argument("--delimiter", metavar="CHAR")
    p_verify.add_argument("--no-header", action="store_true")
    p_verify.add_argument("--port", type=int, default=25, metavar="N")
    p_verify.add_argument("--smtp-timeout", type=float, default=20.0, metavar="SECONDS")
    p_verify.add_argument(
        "--probe-delay", type=float, default=0.4, metavar="SECONDS",
        help="pause between recipients on one connection (default: 0.4)",
    )
    p_verify.add_argument(
        "--max-probes-per-session", type=int, default=50, metavar="N",
        help="recipients per connection before reconnecting (default: 50)",
    )
    p_verify.add_argument(
        "--domain-concurrency", type=int, default=20, metavar="N",
        help="domains probed in parallel (default: 20). One session per "
        "domain at a time, always",
    )
    p_verify.add_argument(
        "--rounds", type=int, default=2, metavar="N",
        help="passes over the queue; later rounds retry greylisted addresses "
        "(default: 2)",
    )
    p_verify.add_argument(
        "--retry-after", type=int, default=900, metavar="SECONDS",
        help="wait between rounds (default: 900, since greylisting clears in "
        "minutes not seconds)",
    )
    p_verify.add_argument(
        "--no-catch-all-check", action="store_true",
        help="skip the random-recipient control probe. Not recommended: "
        "without it, catch-all domains report every address as deliverable",
    )
    p_verify.add_argument(
        "--skip-preflight", action="store_true",
        help="do not test port 25 before starting",
    )
    p_verify.add_argument(
        "--price-per-email", type=float, default=0.0008, metavar="USD",
        help="vendor price per address, for the savings estimate",
    )
    _add_dns_args(p_verify)
    p_verify.set_defaults(func=cmd_verify)

    # export -------------------------------------------------------------
    p_export = sub.add_parser(
        "export",
        help="merge both stages into one final answer per address",
        description=(
            "Collapse the filter and SMTP results into a single row per "
            "original address, plus the two lists you feed a mail system: "
            "addresses safe to send to, and addresses to suppress."
        ),
    )
    p_export.add_argument(
        "filter_dir", metavar="FILTER_DIR",
        help="the filter stage's output directory (contains verify.csv)",
    )
    p_export.add_argument(
        "-o", "--output", default="final.csv", metavar="PATH",
        help="merged output (default: final.csv)",
    )
    p_export.add_argument(
        "--verify-cache", default="verify-cache.sqlite", metavar="PATH",
        help="SMTP result store; omit if the SMTP stage has not run",
    )
    p_export.add_argument("--no-mailable", action="store_true",
                          help="skip writing the send-to list")
    p_export.add_argument("--no-suppression", action="store_true",
                          help="skip writing the suppression list")
    p_export.set_defaults(func=cmd_export)

    # doctor -------------------------------------------------------------
    p_doctor = sub.add_parser(
        "doctor",
        help="check whether this host can run SMTP verification",
        description=(
            "Check the things that decide whether SMTP verification works: "
            "outbound port 25, forward-confirmed reverse DNS, the HELO name, "
            "the sender domain, and public blocklists. Run this before "
            "committing hours to a verification run."
        ),
    )
    p_doctor.add_argument(
        "--helo", required=True, metavar="HOSTNAME",
        help="the hostname you intend to announce",
    )
    p_doctor.add_argument(
        "--mail-from", required=True, metavar="ADDRESS",
        help="the envelope sender you intend to use",
    )
    p_doctor.add_argument("--port", type=int, default=25, metavar="N")
    p_doctor.add_argument(
        "--skip-smtp", action="store_true",
        help="run only the DNS checks, making no outbound connections",
    )
    p_doctor.set_defaults(func=cmd_doctor)

    # serve --------------------------------------------------------------
    p_serve = sub.add_parser(
        "serve",
        help="run the local web interface",
        description=(
            "Serve a browser interface for the filtering pipeline: choose a "
            "list, watch it run, read the funnel and cost model, download the "
            "buckets. Binds to localhost only unless told otherwise."
        ),
    )
    p_serve.add_argument("--host", default="127.0.0.1", metavar="ADDR")
    p_serve.add_argument("--port", type=int, default=8000, metavar="N")
    p_serve.add_argument(
        "--workdir", default="runs", metavar="DIR",
        help="where run outputs are stored (default: runs)",
    )
    p_serve.add_argument("--cache", default="domain-cache.sqlite", metavar="PATH")
    p_serve.add_argument(
        "--allow-remote", action="store_true",
        help="permit binding a non-loopback address. There is no "
        "authentication, so only do this on a trusted network",
    )
    p_serve.add_argument("-v", "--verbose", action="store_true", help="log HTTP requests")
    p_serve.set_defaults(func=cmd_serve)

    # sample -------------------------------------------------------------
    p_sample = sub.add_parser("sample", help="generate a synthetic list for testing")
    p_sample.add_argument("-o", "--output", default="sample.csv", metavar="PATH")
    p_sample.add_argument("-n", "--rows", type=int, default=10_000, metavar="N")
    p_sample.add_argument("--seed", type=int, default=7, metavar="N")
    p_sample.set_defaults(func=cmd_sample)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\ninterrupted; resolved domains are saved in the cache", file=sys.stderr)
        return 130
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
