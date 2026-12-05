"""Canonical host, sitemap/robots/llms URLs, and www redirects."""
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from config import DEFAULT_APP_BASE_URL


ROOT = Path(__file__).resolve().parents[1]
SITEMAP = ROOT / "static" / "sitemap.xml"
ROBOTS = ROOT / "static" / "robots.txt"
LLMS = ROOT / "static" / "llms.txt"
SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
PUBLIC_PATHS = (
    "/",
    "/register",
    "/login",
    "/terms-privacy",
    "/free-real-estate-crm",
    "/follow-up-boss-alternative",
    "/wise-agent-alternative",
    "/kvcore-alternative",
)
SHARE_IMAGE = "https://agentflow.origentechnolog.com/static/images/og-share.png"
LLMS_LINK = re.compile(
    r"^- \[([^\]]+)\]\((https://agentflow\.origentechnolog\.com[^)]+)\): .+$",
    re.M,
)
PUBLIC_LLMS_URLS = (
    "https://agentflow.origentechnolog.com/",
    "https://agentflow.origentechnolog.com/terms-privacy",
    "https://agentflow.origentechnolog.com/free-real-estate-crm",
    "https://agentflow.origentechnolog.com/follow-up-boss-alternative",
    "https://agentflow.origentechnolog.com/wise-agent-alternative",
    "https://agentflow.origentechnolog.com/kvcore-alternative",
)


def test_default_app_base_url_is_agentflow():
    assert DEFAULT_APP_BASE_URL == "https://agentflow.origentechnolog.com"


def test_public_seo_share_images_use_absolute_agentflow_url(client):
    for path in PUBLIC_PATHS:
        html = client.get(path).get_data(as_text=True)
        assert f'property="og:image" content="{SHARE_IMAGE}"' in html, path
        assert f'name="twitter:image" content="{SHARE_IMAGE}"' in html, path
        assert 'content="/static/images/og-share.png"' not in html, path


def test_sitemap_locs_use_agentflow_host():
    locs = [
        el.text or ""
        for el in ET.parse(SITEMAP).getroot().findall("sm:url/sm:loc", SITEMAP_NS)
    ]
    assert locs
    for loc in locs:
        assert loc.startswith("https://agentflow.origentechnolog.com"), loc
        assert "www.origentechnolog.com" not in loc


def test_robots_sitemap_points_at_agentflow():
    text = ROBOTS.read_text()
    assert "Sitemap: https://agentflow.origentechnolog.com/sitemap.xml" in text
    assert "www.origentechnolog.com" not in text


def test_llms_txt_lists_agentflow_public_pages():
    text = LLMS.read_text()
    for url in PUBLIC_LLMS_URLS:
        assert url in text
    assert "https://agentflow.origentechnolog.com/register" not in text
    assert "https://agentflow.origentechnolog.com/login" not in text
    assert "www.origentechnolog.com" not in text
    assert "https://agentflow.origentechnolog.com/dashboard" not in text


def test_llms_txt_uses_markdown_link_lists():
    text = LLMS.read_text()
    assert "## Public pages" not in text
    assert "## Pages" in text
    assert "## Optional" in text
    assert re.search(r"^- https?://", text, re.M) is None
    links = LLMS_LINK.findall(text)
    urls = [url for _title, url in links]
    assert len(urls) == len(set(urls)) == 6
    assert set(urls) == set(PUBLIC_LLMS_URLS)
    pages, optional = text.split("## Pages", 1)[1].split("## Optional", 1)
    page_urls = [url for _title, url in LLMS_LINK.findall(pages)]
    optional_urls = [url for _title, url in LLMS_LINK.findall(optional)]
    assert "https://agentflow.origentechnolog.com/terms-privacy" in optional_urls
    assert "https://agentflow.origentechnolog.com/" in page_urls
    assert "https://agentflow.origentechnolog.com/terms-privacy" not in page_urls
    link_lines = [line for line in text.splitlines() if line.startswith("- [")]
    assert link_lines
    assert all(LLMS_LINK.match(line) for line in link_lines)


def test_www_get_redirects_to_agentflow(client):
    resp = client.get(
        "/free-real-estate-crm?utm=1",
        headers={"Host": "www.origentechnolog.com"},
    )
    assert resp.status_code == 301
    assert (
        resp.headers["Location"]
        == "https://agentflow.origentechnolog.com/free-real-estate-crm?utm=1"
    )


def test_apex_get_redirects_to_agentflow(client):
    resp = client.get("/", headers={"Host": "origentechnolog.com"})
    assert resp.status_code == 301
    assert resp.headers["Location"] == "https://agentflow.origentechnolog.com/"


def test_agentflow_host_is_not_redirected(client):
    resp = client.get("/", headers={"Host": "agentflow.origentechnolog.com"})
    assert resp.status_code == 200


def test_www_webhook_post_is_not_redirected(client):
    resp = client.post(
        "/webhooks/sendgrid/inbound-parse",
        headers={"Host": "www.origentechnolog.com"},
    )
    assert resp.status_code != 301
