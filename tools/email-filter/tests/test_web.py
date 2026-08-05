"""Web interface tests, driven against a real server over real HTTP."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emailfilter import cli
from emailfilter.web import MAX_UPLOAD_BYTES, parse_multipart, serve

SAMPLE = (
    "first_name,email\n"
    "Jane,jane@gmail.com\n"
    "Dup,JANE@gmail.com\n"
    "Bad,not-an-email\n"
    "Typo,bob@gmial.com\n"
    "Trash,x@mailinator.com\n"
    "Sue,sue@yahoo.com\n"
)


class _LiveServer:
    """Starts the real HTTP server on an ephemeral port."""

    def __init__(self, root: Path):
        self.root = root
        self.server = serve(
            host="127.0.0.1",
            port=0,
            workdir=root / "runs",
            cache_path=root / "cache.sqlite",
        )
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_LiveServer":
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path: str):
        with urllib.request.urlopen(self.url(path), timeout=10) as response:
            return response.status, response.read()

    def get_json(self, path: str):
        """GET returning the decoded body, error responses included."""
        try:
            return json.loads(self.get(path)[1])
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    def post_json(self, path: str, payload: dict):
        request = urllib.request.Request(
            self.url(path),
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def post_multipart(self, path: str, filename: str, content: bytes, options: dict):
        boundary = "----efboundary1234"
        body = b""
        for name, value in (("options", json.dumps(options).encode()),):
            body += (
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="{name}"\r\n\r\n'
            ).encode() + value + b"\r\n"
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="file"; filename="{filename}"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode() + content + b"\r\n"
        body += f"--{boundary}--\r\n".encode()

        request = urllib.request.Request(
            self.url(path),
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait_for(self, job_id: str, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.get_json(f"/api/jobs/{job_id}")
            if job["status"] in ("done", "error"):
                return job
            time.sleep(0.05)
        raise AssertionError(f"job {job_id} did not finish within {timeout}s")


class _WebHarness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "leads.csv"
        self.source.write_text(SAMPLE, encoding="utf-8")


class TestMultipart(unittest.TestCase):
    def test_parses_fields_and_files(self):
        boundary = b"xyz"
        body = (
            b"--xyz\r\nContent-Disposition: form-data; name=\"options\"\r\n\r\n"
            b'{"a":1}\r\n'
            b"--xyz\r\nContent-Disposition: form-data; name=\"file\"; "
            b'filename="leads.csv"\r\nContent-Type: text/csv\r\n\r\n'
            b"col\r\nvalue\r\n"
            b"--xyz--\r\n"
        )
        parts = parse_multipart(body, boundary)
        self.assertEqual(parts["options"][1], b'{"a":1}')
        self.assertEqual(parts["file"][0], "leads.csv")
        self.assertEqual(parts["file"][1], b"col\r\nvalue")

    def test_ignores_parts_without_a_name(self):
        body = b"--b\r\nContent-Type: text/plain\r\n\r\norphan\r\n--b--\r\n"
        self.assertEqual(parse_multipart(body, b"b"), {})

    def test_binary_payload_survives(self):
        payload = bytes(range(256))
        body = (
            b"--b\r\nContent-Disposition: form-data; name=\"file\"; "
            b'filename="x.bin"\r\n\r\n' + payload + b"\r\n--b--\r\n"
        )
        self.assertEqual(parse_multipart(body, b"b")["file"][1], payload)


class TestWebAPI(_WebHarness):
    def test_ui_is_served(self):
        with _LiveServer(self.root) as server:
            status, body = server.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"<title>emailfilter</title>", body)
        # Self-contained: a strict environment must not need to fetch anything.
        self.assertNotIn(b"http://cdn", body.lower())
        self.assertNotIn(b"<script src=", body.lower())

    def test_preview_returns_header_and_sample(self):
        with _LiveServer(self.root) as server:
            data = server.get_json(f"/api/preview?path={self.source}")
        self.assertEqual(data["header"], ["first_name", "email"])
        self.assertEqual(data["sample"][0], ["Jane", "jane@gmail.com"])
        self.assertEqual(data["delimiter"], ",")

    def test_preview_rejects_missing_file(self):
        with _LiveServer(self.root) as server:
            data = server.get_json("/api/preview?path=/nope/missing.csv")
        self.assertIn("no such file", data["error"])

    def test_run_from_path_produces_results(self):
        with _LiveServer(self.root) as server:
            status, created = server.post_json(
                "/api/jobs",
                {"path": str(self.source), "options": {"skip_dns": True}},
            )
            self.assertEqual(status, 201)
            job = server.wait_for(created["id"])

            self.assertEqual(job["status"], "done", job.get("error"))
            totals = job["stats"]["totals"]
            self.assertEqual(totals["rows_read"], 6)
            self.assertEqual(totals["duplicates"], 1)
            self.assertEqual(totals["syntax_invalid"], 1)

            self.assertIn("verify", job["downloads"])
            code, body = server.get(f"/api/jobs/{job['id']}/download/verify")
            self.assertEqual(code, 200)
            self.assertIn(b"jane@gmail.com", body)
            self.assertIn(b"ef_score", body)

    def test_upload_path_produces_results(self):
        with _LiveServer(self.root) as server:
            status, created = server.post_multipart(
                "/api/jobs", "uploaded.csv", SAMPLE.encode(), {"skip_dns": True}
            )
            self.assertEqual(status, 201)
            job = server.wait_for(created["id"])
        self.assertEqual(job["status"], "done", job.get("error"))
        self.assertEqual(job["name"], "uploaded.csv")
        self.assertEqual(job["stats"]["totals"]["rows_read"], 6)

    def test_policy_options_are_honoured(self):
        with _LiveServer(self.root) as server:
            _, created = server.post_json(
                "/api/jobs",
                {
                    "path": str(self.source),
                    "options": {"skip_dns": True, "drop_free": True},
                },
            )
            job = server.wait_for(created["id"])
            code, body = server.get(f"/api/jobs/{job['id']}/download/verify")
        # gmail and yahoo are free providers, so nothing should survive.
        self.assertEqual(code, 200)
        self.assertNotIn(b"jane@gmail.com", body)
        self.assertNotIn(b"sue@yahoo.com", body)

    def test_sorted_output_is_the_default(self):
        with _LiveServer(self.root) as server:
            _, created = server.post_json(
                "/api/jobs", {"path": str(self.source), "options": {"skip_dns": True}}
            )
            job = server.wait_for(created["id"])
            _, body = server.get(f"/api/jobs/{job['id']}/download/verify")
        import csv as _csv
        import io

        rows = list(_csv.DictReader(io.StringIO(body.decode())))
        scores = [int(r["ef_score"]) for r in rows]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_missing_path_is_rejected(self):
        with _LiveServer(self.root) as server:
            status, data = server.post_json("/api/jobs", {"path": "/nope/x.csv"})
        self.assertEqual(status, 400)
        self.assertIn("no such file", data["error"])

    def test_empty_path_is_rejected(self):
        with _LiveServer(self.root) as server:
            status, data = server.post_json("/api/jobs", {"path": "   "})
        self.assertEqual(status, 400)
        self.assertIn("path is required", data["error"])

    def test_unknown_job_and_route(self):
        with _LiveServer(self.root) as server:
            for path in ("/api/jobs/deadbeef", "/api/nope"):
                with self.subTest(path=path):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        server.get(path)
                    self.assertEqual(ctx.exception.code, 404)

    def test_download_key_cannot_escape_the_job_directory(self):
        secret = self.root / "secret.txt"
        secret.write_text("classified", encoding="utf-8")
        with _LiveServer(self.root) as server:
            _, created = server.post_json(
                "/api/jobs", {"path": str(self.source), "options": {"skip_dns": True}}
            )
            job = server.wait_for(created["id"])
            for key in ("../../secret.txt", "..%2F..%2Fsecret.txt", "etc/passwd"):
                with self.subTest(key=key):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        server.get(f"/api/jobs/{job['id']}/download/{key}")
                    self.assertEqual(ctx.exception.code, 404)

    def test_jobs_are_listed_newest_first(self):
        with _LiveServer(self.root) as server:
            first, _ = server.post_json(
                "/api/jobs", {"path": str(self.source), "options": {"skip_dns": True}}
            ), None
            _, a = server.post_json(
                "/api/jobs", {"path": str(self.source), "options": {"skip_dns": True}}
            )
            server.wait_for(a["id"])
            jobs = server.get_json("/api/jobs")["jobs"]
        self.assertGreaterEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["id"], a["id"])

    def test_progress_is_reported_while_running(self):
        big = self.root / "big.csv"
        with open(big, "w", encoding="utf-8") as handle:
            handle.write("email\n")
            for i in range(120_000):
                handle.write(f"user{i}@example{i % 50}.com\n")

        with _LiveServer(self.root) as server:
            _, created = server.post_json(
                "/api/jobs", {"path": str(big), "options": {"skip_dns": True}}
            )
            phases = set()
            deadline = time.time() + 60
            while time.time() < deadline:
                job = server.get_json(f"/api/jobs/{created['id']}")
                phases.add(job["phase"])
                if job["status"] in ("done", "error"):
                    break
                time.sleep(0.02)
            final = server.wait_for(created["id"])

        self.assertEqual(final["status"], "done", final.get("error"))
        self.assertEqual(final["stats"]["totals"]["rows_read"], 120_000)
        # Structured progress must actually have been observable, not just a
        # spinner that flips straight to done.
        self.assertTrue(
            phases & {"scan", "write"}, f"no intermediate phase seen: {phases}"
        )


class TestServeCLI(unittest.TestCase):
    def test_refuses_public_bind_without_opt_in(self):
        self.assertEqual(cli.main(["serve", "--host", "0.0.0.0", "--port", "0"]), 2)

    def test_upload_ceiling_is_declared(self):
        self.assertGreater(MAX_UPLOAD_BYTES, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
