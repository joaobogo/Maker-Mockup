"""A local web front end for the filtering pipeline.

The engine is a CLI, which is the right shape for a scheduled ten-million-row
run and the wrong shape for looking at a list and deciding what to do with it.
This wraps it: point it at a file, watch the funnel fill in, read the cost
model, download the buckets.

It is deliberately a *local* tool. It binds to the loopback interface, has no
authentication, and will happily read any CSV path the machine can see --
which is a feature when it is your machine and a serious problem the moment
it is reachable from anywhere else. Binding to a public interface therefore
takes an explicit flag and prints a warning.

Standard library only, in keeping with the rest of the package: an HTTP
server, a small multipart parser, and one background worker thread.
"""

from __future__ import annotations

import json
import mimetypes
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import asyncio

from .domaincache import DomainCache
from .pipeline import (
    Pipeline,
    RunConfig,
    open_text,
    resolve_email_column,
    sniff_delimiter,
)
from .report import build_json, smtp_cost_model, write_reports, write_smtp_reports
from .scoring import Policy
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

UI_PATH = Path(__file__).parent / "data" / "ui.html"

# Uploads are a convenience for small files. A ten-million-row list belongs on
# disk already -- pushing 700 MB through a browser form is slower than the
# filtering, and buys nothing when the server is the same machine.
MAX_UPLOAD_BYTES = 256 * 1024 * 1024

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"

DOWNLOADABLE_FILTER = {
    "verify": "verify.csv",
    "rejected": "rejected.csv",
    "review": "review.csv",
    "domains": "domains.csv",
    "report": "report.md",
    "report_json": "report.json",
}

DOWNLOADABLE_VERIFY = {
    "deliverable": "deliverable.csv",
    "undeliverable": "undeliverable.csv",
    "undetermined": "undetermined.csv",
    "smtp_report": "smtp-report.md",
    "smtp_report_json": "smtp-report.json",
}

KIND_FILTER = "filter"
KIND_VERIFY = "verify"

DOWNLOADABLE = {KIND_FILTER: DOWNLOADABLE_FILTER, KIND_VERIFY: DOWNLOADABLE_VERIFY}


@dataclass
class Job:
    id: str
    name: str
    input_path: Path
    output_dir: Path
    options: dict
    kind: str = KIND_FILTER
    source_job: str = ""
    status: str = STATUS_QUEUED
    phase: str = "queued"
    progress: dict = field(default_factory=dict)
    stats: dict | None = None
    error: str = ""
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "source_job": self.source_job,
            "status": self.status,
            "phase": self.phase,
            "progress": self.progress,
            "stats": self.stats,
            "error": self.error,
            "created": self.created,
            "elapsed": (self.finished or time.time()) - (self.started or self.created),
            "options": self.options,
            "downloads": self._downloads(),
        }

    def _downloads(self) -> list[str]:
        if self.status != STATUS_DONE:
            return []
        return [
            key
            for key, filename in DOWNLOADABLE[self.kind].items()
            if (self.output_dir / filename).exists()
        ]


class JobManager:
    """Runs one job at a time on a background thread.

    Sequential on purpose. Both heavy stages are already saturating something
    -- the CPU during parsing, the resolver's patience during DNS -- so
    running two lists at once makes both slower and the DNS results worse.
    """

    def __init__(self, workdir: Path, cache_path: Path):
        self.workdir = workdir
        self.cache_path = cache_path
        # Shared across jobs so SMTP results and catch-all findings carry
        # over, and an interrupted run resumes instead of re-probing.
        self.verify_cache_path = workdir / "verify-cache.sqlite"
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._queue: queue.Queue[str] = queue.Queue()
        self._worker = threading.Thread(target=self._run_forever, daemon=True)
        self._worker.start()

    # -- accessors --------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[dict]:
        with self._lock:
            return [self._jobs[i].public() for i in reversed(self._order)]

    # -- submission -------------------------------------------------------

    def submit(
        self,
        name: str,
        input_path: Path,
        options: dict,
        *,
        kind: str = KIND_FILTER,
        source_job: str = "",
    ) -> Job:
        job_id = uuid.uuid4().hex[:12]
        job = Job(
            id=job_id,
            name=name,
            input_path=input_path,
            output_dir=self.workdir / job_id,
            options=options,
            kind=kind,
            source_job=source_job,
        )
        with self._lock:
            self._jobs[job_id] = job
            self._order.append(job_id)
        self._queue.put(job_id)
        return job

    # -- execution --------------------------------------------------------

    def _run_forever(self) -> None:
        while True:
            job_id = self._queue.get()
            job = self.get(job_id)
            if job is None:
                continue
            try:
                if job.kind == KIND_VERIFY:
                    self._execute_verify(job)
                else:
                    self._execute(job)
            except Exception:
                job.status = STATUS_ERROR
                job.error = traceback.format_exc(limit=4)
                job.finished = time.time()

    def _execute(self, job: Job) -> None:
        job.status = STATUS_RUNNING
        job.started = time.time()
        job.phase = "scan"

        options = job.options
        policy = Policy(
            reject_below=int(options.get("reject_below", 30)),
            drop_disposable=bool(options.get("drop_disposable", True)),
            drop_role=bool(options.get("drop_role", False)),
            drop_free=bool(options.get("drop_free", False)),
            review_typos=bool(options.get("review_typos", True)),
            drop_unknown=bool(options.get("drop_unknown", False)),
        )

        def on_event(event: dict) -> None:
            phase = event.get("phase", "")
            if phase.endswith("_done"):
                job.phase = phase[:-5]
            elif phase:
                job.phase = phase
            job.progress = event

        config = RunConfig(
            input_path=job.input_path,
            output_dir=job.output_dir,
            cache_path=self.cache_path,
            email_column=options.get("email_column") or None,
            dedupe=bool(options.get("dedupe", True)),
            aggressive_dedupe=bool(options.get("aggressive_dedupe", False)),
            sort_by_score=bool(options.get("sort_by_score", True)),
            policy=policy,
            skip_dns=bool(options.get("skip_dns", False)),
            limit=int(options["limit"]) if options.get("limit") else None,
            quiet=True,
            on_event=on_event,
        )

        stats, _paths = Pipeline(config).run()
        price = float(options.get("price_per_email", 0.0008))
        write_reports(job.output_dir, stats, policy, price)

        job.stats = build_json(stats, policy, price)
        job.status = STATUS_DONE
        job.phase = "done"
        job.finished = time.time()

    def _execute_verify(self, job: Job) -> None:
        """Run the SMTP stage for one job."""
        job.status = STATUS_RUNNING
        job.started = time.time()
        job.phase = "preparing"

        options = job.options
        try:
            config = VerifyConfig(
                helo=(options.get("helo") or "").strip(),
                mail_from=(options.get("mail_from") or "").strip(),
                port=int(options.get("port", 25)),
                probe_delay=float(options.get("probe_delay", 0.4)),
                domain_concurrency=int(options.get("domain_concurrency", 20)),
                max_attempts=max(int(options.get("rounds", 2)), 1),
                detect_catch_all=bool(options.get("detect_catch_all", True)),
            )
        except ValueError as exc:
            return self._fail(job, str(exc))

        delimiter = sniff_delimiter(job.input_path, None)
        with open_text(job.input_path) as handle:
            import csv as _csv

            header = [c.strip() for c in next(_csv.reader(handle, delimiter=delimiter), [])]
        if not header:
            return self._fail(job, f"{job.input_path} is empty")

        column = options.get("email_column") or ("ef_email" if "ef_email" in header else None)
        try:
            index = resolve_email_column(header, column)
        except ValueError as exc:
            return self._fail(job, str(exc))

        domain_cache = DomainCache(self.cache_path)
        verify_cache = VerifyCache(self.verify_cache_path)
        try:
            queued = verify_cache.enqueue(
                (email, domain)
                for _row, email, domain in iter_csv_addresses(
                    job.input_path, delimiter, index, True
                )
                if email
            )
            job.progress = {"phase": "preparing", "queued": queued}

            job.phase = "resolving"
            resolve_missing_mx(verify_cache, domain_cache, config)

            pending = verify_cache.pending_domains(config.max_attempts)
            total = sum(count for _domain, count in pending)

            if not options.get("skip_preflight") and pending:
                job.phase = "preflight"
                problem = asyncio.run(
                    preflight(domain_cache, config, [d for d, _ in pending])
                )
                if problem:
                    return self._fail(job, problem)

            def progress(stats: VerifyStats) -> None:
                job.progress = {
                    "phase": "probing",
                    "done": stats.addresses_done,
                    "total": total,
                    "domains": stats.domains_done,
                    "statuses": dict(stats.statuses),
                }

            state = {"round": 1}

            def on_phase(phase: str, info: dict) -> None:
                state.update(info)
                job.phase = phase

            def sleeper(seconds: float) -> None:
                # Surface the greylisting wait as a countdown rather than
                # letting the UI sit on a stalled progress bar for a quarter
                # of an hour.
                deadline = time.time() + seconds
                while True:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        return
                    job.progress = {
                        "phase": "waiting",
                        "remaining": int(remaining),
                        "round": state.get("round", 1),
                    }
                    time.sleep(min(1.0, remaining))

            job.phase = "probing"
            stats = run_rounds(
                verify_cache,
                domain_cache,
                config,
                rounds=int(options.get("rounds", 2)),
                retry_after=int(options.get("retry_after", 900)),
                progress=progress,
                on_phase=on_phase,
                sleeper=sleeper,
            )

            job.phase = "writing"
            write_outputs(
                job.input_path, job.output_dir, delimiter, index, True,
                header, verify_cache,
            )
            price = float(options.get("price_per_email", 0.0008))
            write_smtp_reports(job.output_dir, stats, price)
            job.stats = {
                "domains": stats.domains_done,
                "addresses": stats.addresses_done,
                "sessions": stats.sessions_opened,
                "catch_all_domains": stats.catch_all_domains,
                "statuses": dict(stats.statuses.most_common()),
                "cost_model": smtp_cost_model(stats, price),
            }
        finally:
            domain_cache.close()
            verify_cache.close()

        job.status = STATUS_DONE
        job.phase = "done"
        job.finished = time.time()

    @staticmethod
    def _fail(job: Job, message: str) -> None:
        job.status = STATUS_ERROR
        job.error = message
        job.phase = "error"
        job.finished = time.time()


# --------------------------------------------------------------------------
# Multipart parsing
# --------------------------------------------------------------------------


def parse_multipart(body: bytes, boundary: bytes) -> dict[str, tuple[str, bytes]]:
    """Split a multipart/form-data body into ``{field: (filename, value)}``.

    Small and strict rather than general: it handles what a browser form
    actually sends and rejects anything else, which is a better trade for a
    local tool than reimplementing a spec.
    """
    delimiter = b"--" + boundary
    parts: dict[str, tuple[str, bytes]] = {}

    for chunk in body.split(delimiter):
        chunk = chunk.strip(b"\r\n")
        if not chunk or chunk == b"--":
            continue
        header_blob, _, payload = chunk.partition(b"\r\n\r\n")
        if not _:
            continue
        headers = header_blob.decode("latin-1", "replace")
        name_match = re.search(r'name="([^"]*)"', headers)
        if not name_match:
            continue
        file_match = re.search(r'filename="([^"]*)"', headers)
        parts[name_match.group(1)] = (
            file_match.group(1) if file_match else "",
            payload,
        )
    return parts


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "emailfilter"
    manager: JobManager

    def log_message(self, fmt: str, *args) -> None:  # quieter default logging
        if self.server.verbose:  # type: ignore[attr-defined]
            super().log_message(fmt, *args)

    # -- helpers ----------------------------------------------------------

    def _send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = 400) -> None:
        self._send_json({"error": message}, status)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD_BYTES:
            raise ValueError(
                f"upload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB; "
                "use a server-side path instead"
            )
        return self.rfile.read(length) if length else b""

    # -- routes -----------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path

        if route in ("/", "/index.html"):
            return self._serve_ui()
        if route == "/favicon.ico":
            # The page carries an inline icon; answer the automatic request
            # so it does not show up as a 404 in the console.
            self.send_response(204)
            self.end_headers()
            return
        if route == "/api/jobs":
            return self._send_json({"jobs": self.manager.list()})
        if route.startswith("/api/jobs/"):
            return self._job_route(route)
        if route == "/api/preview":
            return self._preview(parse_qs(parsed.query))
        if route == "/api/doctor":
            return self._doctor(parse_qs(parsed.query))
        self._send_error_json("not found", 404)

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/jobs":
            return self._send_error_json("not found", 404)
        try:
            self._create_job()
        except ValueError as exc:
            self._send_error_json(str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            self._send_error_json(f"{type(exc).__name__}: {exc}", 500)

    # -- handlers ---------------------------------------------------------

    def _serve_ui(self) -> None:
        try:
            body = UI_PATH.read_bytes()
        except OSError:
            return self._send_error_json("UI asset missing", 500)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _job_route(self, route: str) -> None:
        rest = route[len("/api/jobs/") :]
        parts = [p for p in rest.split("/") if p]
        if not parts:
            return self._send_error_json("not found", 404)

        job = self.manager.get(parts[0])
        if job is None:
            return self._send_error_json("no such job", 404)
        if len(parts) == 1:
            return self._send_json(job.public())
        if len(parts) == 3 and parts[1] == "download":
            return self._download(job, parts[2])
        self._send_error_json("not found", 404)

    def _download(self, job: Job, key: str) -> None:
        filename = DOWNLOADABLE[job.kind].get(key)
        if filename is None:
            return self._send_error_json("unknown file", 404)
        # Resolved against the job's own directory, so a crafted key cannot
        # walk out of it.
        path = (job.output_dir / filename).resolve()
        if not str(path).startswith(str(job.output_dir.resolve())) or not path.exists():
            return self._send_error_json("not available", 404)

        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header(
            "Content-Disposition", f'attachment; filename="{job.id}-{filename}"'
        )
        self.end_headers()
        with open(path, "rb") as handle:
            shutil.copyfileobj(handle, self.wfile)

    def _preview(self, query: dict) -> None:
        raw = (query.get("path") or [""])[0]
        path = Path(unquote(raw)).expanduser()
        if not raw:
            return self._send_error_json("path is required")
        if not path.exists() or not path.is_file():
            return self._send_error_json(f"no such file: {path}")

        try:
            delimiter = sniff_delimiter(path, None)
            with open_text(path) as handle:
                lines = [handle.readline() for _ in range(6)]
        except OSError as exc:
            return self._send_error_json(f"could not read: {exc}")

        import csv as _csv

        rows = list(_csv.reader([line for line in lines if line], delimiter=delimiter))
        self._send_json(
            {
                "path": str(path),
                "size": path.stat().st_size,
                "delimiter": delimiter,
                "header": rows[0] if rows else [],
                "sample": rows[1:6],
            }
        )

    def _doctor(self, query: dict) -> None:
        """Report whether this host can run SMTP verification."""
        from .doctor import diagnose_sync

        helo = (query.get("helo") or [""])[0].strip()
        mail_from = (query.get("mail_from") or [""])[0].strip()
        if not helo or not mail_from:
            return self._send_error_json(
                "a HELO hostname and a MAIL FROM address are both required"
            )

        skip_smtp = (query.get("skip_smtp") or ["0"])[0] in ("1", "true")
        diagnosis = diagnose_sync(helo, mail_from, skip_smtp=skip_smtp)
        self._send_json(
            {
                "can_verify": diagnosis.can_verify,
                "public_ip": diagnosis.public_ip,
                "ip_trusted": diagnosis.ip_trusted,
                "checks": [
                    {"name": c.name, "status": c.status, "detail": c.detail, "fix": c.fix}
                    for c in diagnosis.checks
                ],
            }
        )

    def _create_job(self) -> None:
        content_type = self.headers.get("Content-Type") or ""

        if content_type.startswith("multipart/form-data"):
            match = re.search(r"boundary=([^;]+)", content_type)
            if not match:
                raise ValueError("malformed multipart request")
            fields = parse_multipart(
                self._read_body(), match.group(1).strip('"').encode("latin-1")
            )
            options = json.loads(
                (fields.get("options", ("", b"{}"))[1] or b"{}").decode("utf-8")
            )
            filename, payload = fields.get("file", ("", b""))
            if not payload:
                raise ValueError("no file was uploaded")
            uploads = self.manager.workdir / "uploads"
            uploads.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "upload.csv")
            target = uploads / f"{uuid.uuid4().hex[:8]}-{safe}"
            target.write_bytes(payload)
            name, input_path = (filename or target.name), target
        else:
            payload = json.loads(self._read_body() or b"{}")
            options = payload.get("options", {})
            kind = payload.get("kind", KIND_FILTER)

            if kind == KIND_VERIFY:
                return self._create_verify_job(payload, options)

            raw = (payload.get("path") or "").strip()
            if not raw:
                raise ValueError("path is required")
            input_path = Path(raw).expanduser()
            if not input_path.exists():
                raise ValueError(f"no such file: {input_path}")
            name = input_path.name

        job = self.manager.submit(name, input_path, options)
        self._send_json(job.public(), 201)

    def _create_verify_job(self, payload: dict, options: dict) -> None:
        """Queue an SMTP run, usually against a finished filter run."""
        source_id = (payload.get("source_job") or "").strip()
        source_job = ""

        if source_id:
            source = self.manager.get(source_id)
            if source is None:
                raise ValueError("no such source run")
            if source.status != STATUS_DONE:
                raise ValueError("the source run has not finished")
            input_path = source.output_dir / "verify.csv"
            if not input_path.exists():
                raise ValueError("that run produced no verify.csv")
            name = f"SMTP · {source.name}"
            source_job = source.id
        else:
            raw = (payload.get("path") or "").strip()
            if not raw:
                raise ValueError("choose a completed run, or give a path")
            input_path = Path(raw).expanduser()
            if not input_path.exists():
                raise ValueError(f"no such file: {input_path}")
            name = f"SMTP · {input_path.name}"

        if not (options.get("helo") or "").strip():
            raise ValueError(
                "a HELO hostname is required, and it must resolve to this machine"
            )
        if not (options.get("mail_from") or "").strip():
            raise ValueError(
                "a MAIL FROM address is required, at a domain you control"
            )

        job = self.manager.submit(
            name, input_path, options, kind=KIND_VERIFY, source_job=source_job
        )
        self._send_json(job.public(), 201)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, *, verbose: bool = False):
        super().__init__(address, handler)
        self.verbose = verbose


def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    workdir: Path | None = None,
    cache_path: Path | None = None,
    verbose: bool = False,
) -> Server:
    """Build (but do not start) the HTTP server."""
    manager = JobManager(
        workdir or Path("runs"),
        cache_path or Path("domain-cache.sqlite"),
    )
    handler = type("BoundHandler", (Handler,), {"manager": manager})
    return Server((host, port), handler, verbose=verbose)
