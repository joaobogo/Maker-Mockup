"""Recipe loading and the `scrape run` path — offline, against a local server."""

from __future__ import annotations

import functools
import http.server
import json
import threading
from pathlib import Path

import pytest
from rich.console import Console

from scrape import recipes as rcp
from scrape.db import Store

FIXTURES = Path(__file__).parent / "fixtures"
QUIET = Console(quiet=True)


@pytest.fixture
def server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIXTURES))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "recipes.yml"
    path.write_text(body, encoding="utf-8")
    return path


def test_init_writes_template_and_refuses_overwrite(tmp_path):
    path = rcp.init(tmp_path / "recipes.yml")
    assert "recipes:" in path.read_text()
    with pytest.raises(SystemExit):
        rcp.init(path)
    rcp.init(path, force=True)  # explicit force is fine

    config = rcp.load(path)  # the shipped template must actually parse
    assert [r.name for r in config.recipes]
    assert all(r.kind in rcp.KINDS for r in config.recipes)


def test_defaults_merge_and_recipe_overrides(tmp_path):
    config = rcp.load(write_config(tmp_path, """
db: out/x.db
defaults:
  delay: 1.0
  limit: 50
recipes:
  - name: a
    kind: jobs
    source: remoteok
    query: python
  - name: b
    kind: jobs
    source: linkedin
    query: rust
    delay: 3.0
    enabled: false
"""))
    assert config.db == Path("out/x.db")
    a, b = config.recipes
    assert a.options["limit"] == 50 and a.options["delay"] == 1.0
    assert b.options["delay"] == 3.0          # recipe wins over defaults
    assert (a.enabled, b.enabled) == (True, False)
    assert a.source == "remoteok" and a.table == "jobs"

    assert [r.name for r in config.select(None)] == ["a"]        # disabled skipped
    assert [r.name for r in config.select(["b"])] == ["b"]       # naming it runs it anyway
    with pytest.raises(SystemExit):
        config.select(["nope"])


def test_bad_recipe_rejected(tmp_path):
    with pytest.raises(SystemExit):
        rcp.load(write_config(tmp_path, "recipes:\n  - name: x\n    kind: telepathy\n"))
    with pytest.raises(SystemExit):
        rcp.load(tmp_path / "missing.yml")


def test_dry_run_scrapes_nothing(tmp_path):
    config = rcp.load(write_config(tmp_path, """
db: %s
recipes:
  - name: a
    kind: jobs
    source: remoteok
""" % (tmp_path / "d.db")))
    results = rcp.run(config, console=QUIET, dry_run=True)
    assert [r.name for r, _ in results] == ["a"]
    assert not (tmp_path / "d.db").exists()


def test_run_site_and_contacts_recipes(tmp_path, server):
    config = rcp.load(write_config(tmp_path, f"""
db: {tmp_path / 'run.db'}
export_dir: {tmp_path / 'exports'}
defaults:
  delay: 0
  robots: false
recipes:
  - name: pages
    kind: site
    urls: ["{server}/index.html"]
    selectors:
      heading: h1
  - name: leads
    kind: contacts
    urls: ["{server}/index.html"]
    max_pages: 3
"""))
    results = rcp.run(config, console=QUIET, do_export=True)

    assert len(results) == 2
    assert all(result.ok and result.total == 1 for _, result in results)
    assert all(result.exported.exists() for _, result in results)

    store = Store(config.db)
    rows = store.select("pages")
    assert len(rows) == 2
    leads = next(r for r in rows if r["source"] == "contacts")
    assert "sales@acme.example" in leads["emails"]
    extracted = next(r for r in rows if r["source"] == "site")
    assert json.loads(extracted["data"])["heading"] == "Acme Widgets"
    assert {r["status"] for r in store.recent_runs()} == {"ok"}


def test_broken_recipe_does_not_stop_the_batch(tmp_path, server):
    config = rcp.load(write_config(tmp_path, f"""
db: {tmp_path / 'run.db'}
defaults:
  delay: 0
  robots: false
recipes:
  - name: broken
    kind: contacts        # no urls and no from_places
  - name: good
    kind: site
    urls: ["{server}/about.html"]
    selectors:
      heading: h1
"""))
    results = rcp.run(config, console=QUIET)

    broken, good = results
    assert broken[1].status == "error" and good[1].ok
    assert Store(config.db).counts()["pages"] == 1


def test_contacts_from_places_reuses_stored_websites(tmp_path, server):
    from scrape.models import Place

    db = tmp_path / "chain.db"
    store = Store(db)
    store.save(Place(source="gmaps", name="Acme", website=f"{server}/index.html"))
    store.save(Place(source="gmaps", name="No site", website=""))

    config = rcp.load(write_config(tmp_path, f"""
db: {db}
defaults:
  delay: 0
  robots: false
recipes:
  - name: leads
    kind: contacts
    from_places: true
    max_pages: 2
"""))
    results = rcp.run(config, console=QUIET)

    assert results[0][1].total == 1  # only the one with a website
    assert "hello@acme.example" in Store(db).select("pages")[0]["emails"]
