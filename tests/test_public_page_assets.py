"""Public marketing pages must not load the Tailwind Play CDN or Font Awesome."""
from pathlib import Path

PUBLIC_PATHS = (
    "/",
    "/free-real-estate-crm",
    "/follow-up-boss-alternative",
    "/wise-agent-alternative",
    "/kvcore-alternative",
)

PUBLIC_CSS = "css/public.css"
APP_CSS = "dist/app.css"
VENDOR_FA = "vendor/fontawesome/css/all.min.css"
PLAY_CDN = "cdn.tailwindcss.com"
FA_CDN = "cdnjs.cloudflare.com/ajax/libs/font-awesome"
COMPARISON_PATHS = PUBLIC_PATHS[2:]


def _html(resp):
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


def _head(html):
    assert "</head>" in html
    return html.split("</head>", 1)[0]


class TestPublicMarketingAssets:
    def test_public_pages_use_built_css_not_play_cdn_or_font_awesome(self, client):
        for path in PUBLIC_PATHS:
            html = _html(client.get(path))
            head = _head(html)
            assert PLAY_CDN not in html, path
            assert FA_CDN not in html, path
            assert "font-awesome" not in html.lower(), path
            assert PUBLIC_CSS in head, path
            sales_at = head.find("css/public-sales.css")
            public_at = head.find(PUBLIC_CSS)
            assert 0 <= sales_at < public_at, path
            assert APP_CSS not in html, path
            assert VENDOR_FA not in html, path
            assert "ga4-measurement-id" in head

    def test_desktop_nav_hover_color_is_brand_900(self):
        """hover:text-brand-900 is rgb(16, 42, 67). Cascade order is checked above."""
        css = (Path(__file__).resolve().parents[1] / "static/css/public.css").read_text()
        marker = ".hover\\:text-brand-900:hover"
        at = css.find(marker)
        assert at != -1
        snippet = css[at : at + 140]
        assert "16 42 67" in snippet

    def test_comparison_pages_wrap_body_in_main(self, client):
        for path in COMPARISON_PATHS:
            html = _html(client.get(path))
            assert "<main>" in html, path

    def test_footer_logo_is_lazy(self, client):
        for path in PUBLIC_PATHS:
            html = _html(client.get(path))
            assert "logo_agentflow_dark_nav.png" in html, path
            assert 'loading="lazy"' in html, path
            assert "logo_agentflow_light_nav.png" in html, path


class TestAppPagesUnchanged:
    def test_login_still_uses_app_bundle_and_vendor_fontawesome(self, client, seed):
        html = _html(client.get("/login"))
        assert VENDOR_FA in html
        assert APP_CSS in html
        assert PLAY_CDN not in html
        assert PUBLIC_CSS not in html
        assert FA_CDN not in html

    def test_dashboard_still_uses_app_bundle_and_vendor_fontawesome(self, owner_a_client, seed):
        html = _html(owner_a_client.get("/dashboard"))
        assert VENDOR_FA in html
        assert APP_CSS in html
        assert PLAY_CDN not in html
        assert PUBLIC_CSS not in html
        assert FA_CDN not in html

    def test_contact_modal_stops_spinner_when_motion_is_reduced(self, client, seed):
        html = _html(client.get("/login"))
        assert "#contactSubmitBtn .public-icon" in html
        assert "prefers-reduced-motion: reduce" in html
        assert "animation: none" in html
