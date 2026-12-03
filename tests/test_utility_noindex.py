"""Utility URLs stay out of the index via robots meta and X-Robots-Tag.

Login and register use noindex,follow. Does not rewrite robots.txt,
marketing copy, or gold FAQ/H1s.
"""

from app import (
    NOINDEX_FOLLOW_PATHS,
    NOINDEX_UTILITY_PATHS,
    X_ROBOTS_TAG_NOINDEX,
    X_ROBOTS_TAG_NOINDEX_FOLLOW,
)


ROBOTS_META = '<meta name="robots" content="noindex, nofollow">'
ROBOTS_META_FOLLOW = '<meta name="robots" content="noindex,follow">'

NOINDEX_PATHS = (
    "/reset_password",
    "/health",
    "/health/ui",
    "/registration-status",
)

HTML_NOINDEX_PATHS = (
    "/reset_password",
    "/health/ui",
)

INDEXABLE_PUBLIC_PATHS = (
    "/",
    "/terms-privacy",
)

AUTH_NOINDEX_FOLLOW_PATHS = (
    "/login",
    "/register",
)

PINNED_ROBOTS = """\
User-agent: *
Allow: /
Disallow: /dashboard
Disallow: /reset_password
Disallow: /registration-status
Disallow: /health
Disallow: /health/ui

User-agent: GPTBot
Allow: /

User-agent: ChatGPT-User
Allow: /

User-agent: PerplexityBot
Allow: /

User-agent: ClaudeBot
Allow: /

User-agent: Google-Extended
Allow: /

Sitemap: https://agentflow.origentechnolog.com/sitemap.xml
"""

PINNED_SITEMAP_LASTMODS = {
    "https://agentflow.origentechnolog.com/": "2026-12-03",
    "https://agentflow.origentechnolog.com/terms-privacy": "2026-09-03",
    "https://agentflow.origentechnolog.com/free-real-estate-crm": "2026-12-03",
    "https://agentflow.origentechnolog.com/follow-up-boss-alternative": "2026-09-07",
    "https://agentflow.origentechnolog.com/wise-agent-alternative": "2026-09-07",
    "https://agentflow.origentechnolog.com/kvcore-alternative": "2026-09-07",
}


def _head(html):
    close = html.lower().find("</head>")
    assert close != -1
    return html[:close]


class TestUtilityNoindexHtml:
    def test_reset_password_html_has_robots_meta(self, client, seed):
        resp = client.get("/reset_password")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert ROBOTS_META in _head(html)

    def test_health_ui_html_has_robots_meta(self, client, seed):
        resp = client.get("/health/ui")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert ROBOTS_META in _head(html)

    def test_public_marketing_pages_stay_indexable(self, client, seed):
        for path in INDEXABLE_PUBLIC_PATHS:
            html = client.get(path).get_data(as_text=True)
            assert "noindex" not in html.lower(), path


class TestAuthNoindexFollow:
    def test_login_and_register_html_have_noindex_follow(self, client, seed):
        assert frozenset(AUTH_NOINDEX_FOLLOW_PATHS) == NOINDEX_FOLLOW_PATHS
        for path in AUTH_NOINDEX_FOLLOW_PATHS:
            resp = client.get(path)
            assert resp.status_code == 200, path
            html = resp.get_data(as_text=True)
            head = _head(html)
            assert ROBOTS_META_FOLLOW in head, path
            assert ROBOTS_META not in head, path
            assert resp.headers.get("X-Robots-Tag") == X_ROBOTS_TAG_NOINDEX_FOLLOW, path


class TestUtilityNoindexHeaders:
    def test_utility_paths_send_x_robots_tag(self, client, seed):
        assert frozenset(NOINDEX_PATHS) == NOINDEX_UTILITY_PATHS
        for path in NOINDEX_PATHS:
            resp = client.get(path)
            assert resp.headers.get("X-Robots-Tag") == X_ROBOTS_TAG_NOINDEX, path

    def test_public_pages_do_not_send_x_robots_tag(self, client, seed):
        for path in INDEXABLE_PUBLIC_PATHS:
            resp = client.get(path)
            assert resp.headers.get("X-Robots-Tag") is None, path


class TestRobotsAndSitemapUntouched:

    def test_served_robots_txt_matches_pin(self, client):
        resp = client.get("/robots.txt")
        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == PINNED_ROBOTS

    def test_served_sitemap_preserves_lastmods_and_locs(self, client):
        from xml.etree import ElementTree as ET

        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        response = client.get("/sitemap.xml")
        assert response.status_code == 200
        urls = ET.fromstring(response.data).findall("sm:url", ns)
        found = {}
        for url in urls:
            loc = (url.findtext("sm:loc", default="", namespaces=ns) or "").strip()
            lastmod = (url.findtext("sm:lastmod", default="", namespaces=ns) or "").strip()
            found[loc] = lastmod
        assert found == PINNED_SITEMAP_LASTMODS
        for path in NOINDEX_PATHS + AUTH_NOINDEX_FOLLOW_PATHS:
            assert all(path not in loc for loc in found), path
