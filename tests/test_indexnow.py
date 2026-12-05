"""Dormant IndexNow key file and manual ping payload. No live search pings."""
import json
from pathlib import Path
from xml.etree import ElementTree as ET

from services.indexnow import (
    INDEXNOW_ENDPOINT,
    build_payload,
    post_indexnow,
    sitemap_urls,
)


ROOT = Path(__file__).resolve().parents[1]
TEST_KEY = "0123456789abcdef0123456789abcdef"
WRONG_KEY = "fedcba9876543210fedcba9876543210"
SITEMAP = ROOT / "static" / "sitemap.xml"
ROBOTS = ROOT / "static" / "robots.txt"
LLMS = ROOT / "static" / "llms.txt"
SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
PINNED_SITEMAP_URLS = [
    "https://agentflow.origentechnolog.com/",
    "https://agentflow.origentechnolog.com/terms-privacy",
    "https://agentflow.origentechnolog.com/free-real-estate-crm",
    "https://agentflow.origentechnolog.com/follow-up-boss-alternative",
    "https://agentflow.origentechnolog.com/wise-agent-alternative",
    "https://agentflow.origentechnolog.com/kvcore-alternative",
]


def _content_type(resp):
    return (resp.content_type or "").split(";", 1)[0].strip().lower()


class TestIndexNowKeyRoute:
    def test_returns_key_as_text_plain_when_env_is_set(self, client, monkeypatch):
        monkeypatch.setenv("INDEXNOW_KEY", TEST_KEY)
        resp = client.get(f"/{TEST_KEY}.txt")
        assert resp.status_code == 200
        assert _content_type(resp) == "text/plain"
        assert resp.get_data(as_text=True) == TEST_KEY
        assert resp.headers.get("X-Robots-Tag") is None

    def test_404_when_env_is_unset(self, client, monkeypatch):
        monkeypatch.setenv("INDEXNOW_KEY", "")
        resp = client.get(f"/{TEST_KEY}.txt")
        assert resp.status_code == 404
        assert TEST_KEY not in resp.get_data(as_text=True)

    def test_404_when_path_does_not_match_key(self, client, monkeypatch):
        monkeypatch.setenv("INDEXNOW_KEY", TEST_KEY)
        resp = client.get(f"/{WRONG_KEY}.txt")
        assert resp.status_code == 404
        assert TEST_KEY not in resp.get_data(as_text=True)
        assert WRONG_KEY not in resp.get_data(as_text=True)

    def test_robots_and_llms_still_serve_when_key_is_set(self, client, monkeypatch):
        monkeypatch.setenv("INDEXNOW_KEY", TEST_KEY)
        robots = client.get("/robots.txt")
        llms = client.get("/llms.txt")
        assert robots.status_code == 200
        assert llms.status_code == 200
        assert _content_type(robots) == "text/plain"
        assert _content_type(llms) == "text/plain"
        assert robots.get_data() == ROBOTS.read_bytes()
        assert llms.get_data() == LLMS.read_bytes()


class TestIndexNowStaysOffSitemapAndLlms:
    def test_sitemap_has_no_key_file_url(self):
        locs = [
            (el.text or "").strip()
            for el in ET.parse(SITEMAP).getroot().findall("sm:url/sm:loc", SITEMAP_NS)
        ]
        assert locs == PINNED_SITEMAP_URLS
        for loc in locs:
            assert not loc.endswith(".txt")

    def test_llms_txt_does_not_list_a_key_file(self):
        text = LLMS.read_text()
        assert f"/{TEST_KEY}.txt" not in text
        assert "indexnow" not in text.lower()

    def test_robots_txt_does_not_disallow_txt_key_files(self):
        text = ROBOTS.read_text()
        assert "Allow: /" in text
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("disallow:"):
                path = stripped.split(":", 1)[1].strip()
                assert ".txt" not in path
                assert path != f"/{TEST_KEY}.txt"


class TestIndexNowPingPayload:
    def test_payload_matches_sitemap_without_network(self):
        payload = build_payload(TEST_KEY)
        assert payload == {
            "host": "agentflow.origentechnolog.com",
            "key": TEST_KEY,
            "keyLocation": (
                f"https://agentflow.origentechnolog.com/{TEST_KEY}.txt"
            ),
            "urlList": PINNED_SITEMAP_URLS,
        }
        assert sitemap_urls() == PINNED_SITEMAP_URLS

    def test_post_uses_injected_urlopen_and_indexnow_endpoint(self):
        payload = build_payload(TEST_KEY)
        captured = {}

        class FakeResponse:
            status = 202

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=None):
            captured["full_url"] = req.full_url
            captured["method"] = req.get_method()
            captured["data"] = req.data
            captured["content_type"] = req.get_header("Content-type")
            captured["timeout"] = timeout
            return FakeResponse()

        status = post_indexnow(payload, urlopen=fake_urlopen)
        assert status == 202
        assert captured["full_url"] == INDEXNOW_ENDPOINT
        assert captured["method"] == "POST"
        assert captured["content_type"] == "application/json; charset=utf-8"
        assert json.loads(captured["data"].decode("utf-8")) == payload
        assert captured["timeout"] == 30
