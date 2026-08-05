"""Offline tests: no network, no browser. Run with `pytest` from scraper/."""

from __future__ import annotations

import functools
import http.server
import json
import threading
from pathlib import Path

import pytest

from scrape.db import Store
from scrape.export import write
from scrape.models import Job, Place
from scrape.sources import jobs as jobs_src
from scrape.sources import maps as maps_src
from scrape.sources import website as web_src

FIXTURES = Path(__file__).parent / "fixtures"


# ----------------------------------------------------------------- helpers
class FakeHttp:
    """Stands in for scrape.http.Http, serving canned bodies."""

    def __init__(self, payload):
        self.payload = payload
        self.calls: list[str] = []

    def get(self, url, **_):
        self.calls.append(url)
        body = self.payload
        return type("R", (), {"text": body if isinstance(body, str) else json.dumps(body)})()

    def json(self, url, **_):
        self.calls.append(url)
        return self.payload


@pytest.fixture
def server():
    """Serve tests/fixtures over http so the crawler has something real to walk."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FIXTURES))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


# ---------------------------------------------------------------------- db
def test_upsert_is_idempotent(tmp_path):
    store = Store(tmp_path / "t.db")
    job = Job(source="x", title="Dev", company="Acme", url="https://e.com/1", external_id="1")
    run = store.start_run("jobs", "x", "q")

    assert store.save(job, run) is True
    assert store.save(job, run) is False  # same key -> update, not a second row
    assert store.counts()["jobs"] == 1

    job.salary = "€60k"
    store.save(job, run)
    row = store.select("jobs")[0]
    assert row["salary"] == "€60k"
    assert row["first_seen"] <= row["last_seen"]


def test_filters_and_export(tmp_path):
    store = Store(tmp_path / "t.db")
    run = store.start_run("places", "gmaps", "cafes")
    store.save(Place(source="gmaps", name="Café Central", address="Porto", phone="+351 1"), run)
    store.save(Place(source="gmaps", name="Bakery", address="Lisbon"), run)

    assert len(store.select("places", contains="Porto")) == 1
    assert len(store.select("places", run_id=run)) == 2
    assert store.select("places", source="nope") == []

    out = write(store.select("places"), tmp_path / "p.csv", "csv")
    assert "Café Central" in out.read_text(encoding="utf-8")
    rows = json.loads(write(store.select("places"), tmp_path / "p.json", "json").read_text())
    assert {r["name"] for r in rows} == {"Café Central", "Bakery"}


def test_unknown_table_rejected(tmp_path):
    with pytest.raises(ValueError):
        Store(tmp_path / "t.db").select("../etc")


# ------------------------------------------------------------------- jobs
def test_remoteok_parses_and_filters():
    payload = [
        {"legal": "notice"},
        {
            "id": "1", "position": "Senior Python Engineer", "company": "Acme",
            "tags": ["python", "django"], "location": "Worldwide", "date": "2026-08-01T10:00:00+00:00",
            "salary_min": 60000, "salary_max": 90000, "url": "https://remoteok.com/l/1",
            "description": "<p>Build things</p>",
        },
        {"id": "2", "position": "Rust Engineer", "company": "Beta", "tags": ["rust"],
         "url": "https://remoteok.com/l/2", "description": ""},
    ]
    got = list(jobs_src.RemoteOK().fetch(query="python", http=FakeHttp(payload)))
    assert len(got) == 1
    job = got[0]
    assert (job.title, job.company, job.remote) == ("Senior Python Engineer", "Acme", 1)
    assert job.salary == "$60,000–$90,000"
    assert job.description == "Build things"  # tags stripped
    assert job.posted_at == "2026-08-01"


def test_linkedin_card_parsing():
    html = """
    <ul><li>
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/dev-at-acme-4012345678?trk=x"></a>
      <h3 class="base-search-card__title"> Backend Developer </h3>
      <h4 class="base-search-card__subtitle">Acme Lda</h4>
      <span class="job-search-card__location">Lisbon, Portugal</span>
      <time datetime="2026-07-30"></time>
    </li></ul>
    """
    got = list(jobs_src.LinkedIn().fetch(query="dev", limit=1, http=FakeHttp(html)))
    assert len(got) == 1
    job = got[0]
    assert job.title == "Backend Developer"
    assert job.company == "Acme Lda"
    assert job.location == "Lisbon, Portugal"
    assert job.url == "https://www.linkedin.com/jobs/view/dev-at-acme-4012345678"
    assert job.external_id == "4012345678"
    assert job.posted_at == "2026-07-30"


def test_greenhouse_requires_company():
    with pytest.raises(ValueError):
        list(jobs_src.Greenhouse().fetch(query="x", http=FakeHttp({})))


def test_lever_maps_fields():
    payload = [{
        "id": "abc", "text": "Data Engineer",
        "categories": {"location": "Remote - EU", "team": "Data", "commitment": "Full-time"},
        "hostedUrl": "https://jobs.lever.co/acme/abc", "createdAt": 1750000000000,
        "descriptionPlain": "SQL and pipelines",
    }]
    job = list(jobs_src.Lever().fetch(company="acme", http=FakeHttp(payload)))[0]
    assert job.company == "acme"
    assert job.remote == 1
    assert job.tags == "Data,Full-time"


def test_unknown_source_exits():
    with pytest.raises(SystemExit):
        jobs_src.get("monster")


# ------------------------------------------------------------------- maps
def test_maps_card_parsing(monkeypatch):
    raw = [{
        "name": "Clínica Dentária Porto",
        "url": "https://www.google.com/maps/place/Clinica/data=!3d41.1496!4d-8.6109",
        "rating": "4.8 stars 231 reviews",
        "website": "https://clinica.pt",
        "info": "Dentist · Rua de Santa Catarina 100 | +351 222 000 111 · Open now",
    }, {
        "name": "Duplicate",
        "url": "https://www.google.com/maps/place/Clinica/data=!3d41.1496!4d-8.6109",
        "rating": "", "website": "", "info": "",
    }]
    fake_page = type("P", (), {"evaluate": lambda self, script, sel: raw})()
    places = maps_src.GoogleMaps()._read_cards(fake_page)

    assert len(places) == 1  # same URL deduped
    p = places[0]
    assert p.name == "Clínica Dentária Porto"
    assert p.category == "Dentist"
    assert p.address == "Rua de Santa Catarina 100"
    assert p.phone == "+351 222 000 111"
    assert (p.rating, p.reviews) == (4.8, 231)
    assert (round(p.lat, 4), round(p.lng, 4)) == (41.1496, -8.6109)


# ---------------------------------------------------------------- website
def test_selector_syntax():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(
        '<h1>Title</h1><a class="l" href="/a">A</a><a class="l" href="/b">B</a>', "lxml"
    )
    assert web_src.apply_selector(soup, "h1") == "Title"
    assert web_src.apply_selector(soup, "a.l::attr(href)") == "/a"
    assert web_src.apply_selector(soup, "a.l::attr(href)::list") == "/a | /b"
    assert web_src.apply_selector(soup, ".missing") == ""
    assert web_src.parse_selectors(["price=.p .price"]) == {"price": ".p .price"}
    with pytest.raises(SystemExit):
        web_src.parse_selectors(["nope"])


def test_site_extract_against_local_server(server):
    from scrape.http import Http

    http = Http(delay=0, obey_robots=False)
    pages = list(web_src.SiteExtract().fetch(
        urls=[f"{server}/index.html"],
        selectors={"heading": "h1", "links": "a::attr(href)::list"},
        http=http,
    ))
    assert len(pages) == 1
    data = json.loads(pages[0].data)
    assert data["heading"] == "Acme Widgets"
    assert "/contact.html" in data["links"]
    assert pages[0].title == "Acme Widgets"


def test_contacts_crawl_follows_contact_page(server):
    from scrape.http import Http

    page = list(web_src.Contacts().fetch(
        urls=[f"{server}/index.html"], max_pages=5, http=Http(delay=0, obey_robots=False)
    ))[0]

    assert "hello@acme.example" in page.emails      # from the homepage footer
    assert "sales@acme.example" in page.emails      # only on /contact.html -> it followed
    assert "logo@2x.png" not in page.emails         # asset noise filtered
    assert "+351 220 123 456" in page.phones
    assert any("linkedin.com" in s for s in page.socials.split(", "))
    assert json.loads(page.data)["pages_crawled"] >= 2
