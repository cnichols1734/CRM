"""Public /kvcore-alternative page: route, SEO, sitemap, and copy guards."""
import json
import re
from pathlib import Path

from tier_config.tier_limits import get_tier_defaults


ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "templates" / "kvcore_alternative.html").read_text()
FUB = (ROOT / "templates" / "follow_up_boss_alternative.html").read_text()
FREE_LIMITS = get_tier_defaults("free")

PAGE_PATH = "/kvcore-alternative"
TITLE = "kvCORE Alternative: A Free CRM for Solo Agents | AgentFlow"
H1 = "Looking for a kvCORE alternative?"
META = (
    "kvCORE is now BoldTrail, and its price is quote-only. Here is what it covers, "
    "what to ask for in a quote, and how a free CRM for agents compares."
)
BANNED_SLOP = (
    "unlock",
    "empower",
    "elevate",
    "seamless",
    "seamlessly",
    "streamline",
    "streamlined",
    "revolutionize",
    "transform",
    "supercharge",
    "robust",
    "comprehensive",
    "game-changing",
    "all-in-one solution",
    "take your business to the next level",
    "designed for your success",
    "focus on what matters most",
    "powerful platform",
)
FAQ_ITEMS = (
    (
        "How much does kvCORE / BoldTrail cost?",
        "They do not publish a standard public price. Their pricing page is quote-only (Talk to Sales), and their blog says cost depends on team size, market, features, and whether you get it through a brokerage.\n\nThat blog also says BoldTrail has historically charged an onboarding fee, and that BackOffice, recruiting and marketplace add-ons are priced separately. Ask for all of it in writing.",
    ),
    (
        "Is kvCORE the same as BoldTrail?",
        "Not exactly. BoldTrail's own FAQ calls it the next generation of kvCORE: the same underlying architecture, a new interface, and added AI features.\n\nExisting kvCORE users kept their contacts, data and workflows. BoldTrail also says reviews from before mid-2024 describe kvCORE, not BoldTrail.",
    ),
    (
        "Is AgentFlow really free?",
        "Yes. AgentFlow has a free plan, not just a free trial. You don't need a credit card to start.\n\nThe current free plan includes one user, up to 10,000 contacts and 25 B.O.B. messages per day.",
    ),
    (
        "What is B.O.B.?",
        "B.O.B. is the AI assistant inside AgentFlow. You can ask it questions about your CRM or tell it to do CRM work for you.\n\nIf you can do something in AgentFlow, you can ask B.O.B. to do it for you.",
    ),
    (
        "Can I try AgentFlow without moving everything over?",
        "Yes. You can create a free account and try AgentFlow with a few contacts first. There's no need to commit to a paid plan just to see whether it works for you.",
    ),
    (
        "Is AgentFlow a full replacement for kvCORE / BoldTrail?",
        "That depends. If you need IDX websites, lead generation, recruiting, BackOffice, or the rest of the BoldTrail ecosystem, AgentFlow doesn't currently try to duplicate all of that.",
    ),
    (
        "Is BoomTown the same as kvCORE?",
        "No. They were separate products until Inside Real Estate bought BoomTown in 2023. BoldTrail's blog says the standalone BoomTown platform is being phased out.",
    ),
)
FAKE_SEO_QUESTIONS = (
    "origentech",
    "Is this HubSpot",
    "Is this Follow Up Boss or HubSpot",
    "Is this origentech.com or Origin CRM",
    "What can B.O.B. do?",
    "How much is kvCORE?",
    "How much is BoldTrail?",
    "Does BoldTrail have a free plan?",
    "What does AgentFlow include?",
    "Can I buy Pro today?",
)
TABLE_ROWS = (
    ("Starting price", "Quote-only", "Free"),
    ("Free plan", "No", "Yes"),
    ("IDX / lead gen / recruiting / BackOffice", "BoldTrail ecosystem", "Not included"),
    ("Credit card", "Not published", "No"),
    ("Contacts", "Not published", "Up to 10,000 on free"),
    ("Users", "Not published", "1"),
    ("Calendar", "Not published", "Google Calendar task sync"),
)
SECTION_HEADINGS = (
    "AgentFlow vs. kvCORE / BoldTrail",
    "What kvCORE and BoldTrail cost",
    "The biggest difference is what you actually need",
    "Then there's B.O.B.",
    "When BoldTrail is probably the better fit",
    "When AgentFlow may be the better fit",
    "BoomTown vs kvCORE",
    "kvCORE competitors that publish a price",
    "Common questions",
)
HERO_LINES = (
    "kvCORE is now BoldTrail, from Inside Real Estate. It is a large real estate platform for agents, teams and brokerages. Pricing is quote-only. There is no published free plan. It is built for a lot more than a solo agent's daily CRM work.",
    "AgentFlow gives individual agents a simpler place to manage contacts, tasks and follow-ups, with a free real estate CRM you can keep using.",
    "No credit card required.",
    "Free plan · 1 user · Up to 10,000 contacts · 25 B.O.B. messages per day",
)
DISCLAIMER = (
    "kvCORE and BoldTrail are trademarks of their owners. AgentFlow is not affiliated. "
    "Facts from boldtrail.com as of 2026-12-05."
)
BOOMTOWN_LINE = "Inside Real Estate acquired BoomTown in 2023."
BOB_SECTION_LINES = (
    "Then there's B.O.B.",
    "B.O.B. is the AI assistant built into AgentFlow.",
    "Instead of clicking through the CRM every time you want to get something done, tell B.O.B. what you need.",
    "Find a client. Update a contact. Add a note. Complete a task. Log activity. Organize contacts. Ask questions about what's already in your CRM.",
    "If you can do it in AgentFlow, you can ask B.O.B. to do it for you.",
    "The free plan includes 25 B.O.B. messages per day.",
    "B.O.B. can also be connected to Telegram, so you don't always have to be sitting inside the CRM to use it.",
)


def _faq_paragraphs(answer):
    return tuple(part for part in answer.split("\n\n") if part)


def _json_ld_answer(answer):
    return "\\n\\n".join(_faq_paragraphs(answer))


def _app_base_url(app):
    return (app.config.get("APP_BASE_URL") or "https://agentflow.origentechnolog.com").rstrip("/")


def _json_ld_graph(html):
    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.S)
    assert match is not None
    data = json.loads(match.group(1))
    assert data.get("@context") == "https://schema.org"
    return data["@graph"]


def _visible_copy(html):
    html = re.sub(r"<script\b[^>]*>.*?</script>", " ", html, flags=re.I | re.S)
    html = re.sub(r"<style\b[^>]*>.*?</style>", " ", html, flags=re.I | re.S)
    html = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", html)


def _body_copy(html):
    match = re.search(r"<body\b[^>]*>(.*)</body>", html, flags=re.I | re.S)
    body = match.group(1) if match else html
    return _visible_copy(body)


def _hero_section(html):
    match = re.search(r'<section class="hero-bg[^"]*">.*?</section>', html, flags=re.S)
    assert match is not None
    return match.group(0)


class TestKvcoreAlternativeRoute:
    def test_page_returns_200(self, client):
        resp = client.get(PAGE_PATH)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert H1 in html
        assert 'href="/register"' in html

    def test_logged_in_user_still_gets_200(self, owner_a_client):
        resp = owner_a_client.get(PAGE_PATH)
        assert resp.status_code == 200


class TestKvcoreAlternativeSeo:
    def test_unique_title_canonical_and_og(self, app, client):
        page = client.get(PAGE_PATH).get_data(as_text=True)
        home = client.get("/").get_data(as_text=True)
        base = _app_base_url(app)
        page_url = f"{base}{PAGE_PATH}"
        home_url = f"{base}/"

        assert f"<title>{TITLE}</title>" in page
        assert f'rel="canonical" href="{page_url}"' in page
        assert f'property="og:title" content="{TITLE}"' in page
        assert f'property="og:url" content="{page_url}"' in page
        assert f'property="og:description" content="{META}"' in page
        assert f'property="og:image" content="{base}/static/images/og-share.png"' in page
        assert f'name="twitter:image" content="{base}/static/images/og-share.png"' in page

        assert page.count("<title>") == 1
        assert f'rel="canonical" href="{home_url}"' not in page
        assert TITLE not in home

    def test_json_ld_types_and_price(self, app, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        base = _app_base_url(app)
        graph = _json_ld_graph(html)
        types = [node.get("@type") for node in graph]
        assert types == [
            "Organization",
            "SoftwareApplication",
            "FAQPage",
            "BreadcrumbList",
        ]
        assert "SearchAction" not in html
        assert "aggregateRating" not in html
        assert html.count('<script type="application/ld+json">') == 1
        assert '"price": "0"' in html
        assert '"priceCurrency": "USD"' in html
        assert '"isAccessibleForFree": true' in html
        assert f'"url": "{base}{PAGE_PATH}"' in html

        crumb = next(node for node in graph if node["@type"] == "BreadcrumbList")
        assert crumb["@id"] == f"{base}{PAGE_PATH}#breadcrumb"
        assert crumb["itemListElement"] == [
            {
                "@type": "ListItem",
                "position": 1,
                "name": "Home",
                "item": f"{base}/",
            },
            {
                "@type": "ListItem",
                "position": 2,
                "name": "kvCORE alternative",
                "item": f"{base}{PAGE_PATH}",
            },
        ]
        visible = _visible_copy(html)
        assert "Home" not in visible
        assert "breadcrumb" not in visible.lower()

    def test_no_robots_noindex(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        assert "noindex" not in html.lower()


class TestKvcoreAlternativeCopy:
    def test_required_human_copy(self):
        assert f"<title>{TITLE}</title>" in PAGE
        assert H1 in PAGE
        assert META in PAGE
        assert "Start Free" in PAGE
        assert "Try AgentFlow Free" in PAGE
        assert "url_for('auth.register')" in PAGE
        assert PAGE.count("url_for('main.free_real_estate_crm')") == 3
        assert PAGE.count("the free real estate CRM page") == 1
        assert "More on what's included is on" in PAGE
        assert "url_for('main.landing')" in PAGE
        assert DISCLAIMER in PAGE
        assert PAGE.count(DISCLAIMER) == 1
        assert BOOMTOWN_LINE in PAGE
        assert PAGE.count("BoomTown") == 12

    def test_h1_is_the_human_line(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        match = re.search(r"<h1[^>]*>(.*?)</h1>", html, flags=re.S)
        assert match is not None
        h1 = re.sub(r"<[^>]+>", "", match.group(1))
        h1 = re.sub(r"\s+", " ", h1).strip()
        assert h1 == H1

    def test_hero_uses_specified_lines(self):
        visible = _visible_copy(PAGE)
        for line in HERO_LINES:
            assert line in visible

    def test_hero_free_plan_links_once_to_free_crm(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        hero = _hero_section(html)
        links = re.findall(
            r'<a href="/free-real-estate-crm"[^>]*>free real estate CRM</a>',
            hero,
        )
        assert len(links) == 1
        assert len(re.findall(
            r'<a href="/free-real-estate-crm"[^>]*>free real estate CRM</a>',
            html,
        )) == 1
        assert HERO_LINES[1] in _visible_copy(hero)
        assert (
            '<a href="{{ url_for(\'main.free_real_estate_crm\') }}" '
            'class="text-brand-800 underline underline-offset-2 hover:text-accent-600">free real estate CRM</a>'
        ) in PAGE
        assert HERO_LINES[3] in hero
        assert "There is no published free plan." in hero
        assert re.search(r"There is no published <a\b", hero) is None
        assert re.search(r"<a\b[^>]*>Free plan</a>", hero) is None

    def test_section_headings_are_present(self):
        for heading in SECTION_HEADINGS:
            assert heading in PAGE

    def test_comparison_table_matches_specified_rows(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        visible = _visible_copy(html)
        for label, other, origen in TABLE_ROWS:
            assert label in visible
            assert other in visible
            assert origen in visible
            assert label in PAGE
            assert other in PAGE
            assert origen in PAGE

    def test_no_invented_boldtrail_price_or_contact_cap(self):
        visible = _visible_copy(PAGE)
        assert "$" not in visible
        assert "quote-only" in visible.lower()
        assert re.search(r"Contacts\s+Not published\s+Up to 10,000 on free", visible) is not None
        lowered = PAGE.lower()
        assert "boldtrail costs" not in lowered
        assert "starts at $" not in lowered
        assert "unlimited contacts" not in lowered

    def test_limits_match_repo(self):
        assert FREE_LIMITS["max_users"] == 1
        assert FREE_LIMITS["max_contacts"] == 10000
        assert FREE_LIMITS["daily_ai_chat_messages"] == 25
        visible = _visible_copy(PAGE)
        assert "1 user" in visible
        assert "one user" in visible.lower()
        assert "10,000 contacts" in visible
        assert "25 B.O.B. messages per day" in visible
        assert "Up to 10,000 on free" in visible

    def test_cta_goes_to_register(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        assert re.search(r'href="/register"[^>]*>\s*Start Free', html) is not None
        assert re.search(r'href="/register"[^>]*>\s*Try AgentFlow Free', html) is not None

    def test_no_em_dashes(self):
        assert "—" not in PAGE

    def test_no_exclamation_in_visible_copy(self):
        assert "!" not in _visible_copy(PAGE)

    def test_bob_section_matches_fub_wording(self):
        for line in BOB_SECTION_LINES:
            assert line in PAGE
            assert line in FUB

    def test_does_not_claim_origen_calling_idx_routing_or_migration(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        visible = _visible_copy(html)
        assert re.search(
            r"IDX / lead gen / recruiting / BackOffice\s+BoldTrail ecosystem\s+Not included",
            visible,
        ) is not None
        lowered = visible.lower()
        assert "origen includes calling" not in lowered
        assert "origen includes texting" not in lowered
        assert "origen calling" not in lowered
        assert "origen includes idx" not in lowered
        assert "lead routing" not in lowered
        assert "twilio" not in lowered
        assert "automated crm migration" not in lowered
        assert "import from kvcore" not in lowered
        assert "import from boldtrail" not in lowered
        assert "you will be moved" not in lowered

    def test_alternative_phrase_is_not_stuffed(self):
        body = _body_copy(PAGE)
        matches = re.findall(r"kvcore alternative", body, flags=re.I)
        assert len(matches) <= 1
        page_without_json_ld = re.sub(
            r'<script type="application/ld\+json">.*?</script>',
            "",
            PAGE,
            flags=re.S,
        )
        assert page_without_json_ld.lower().count("kvcore alternative") <= 3

    def test_boomtown_section_is_factual_and_unlinked(self):
        assert BOOMTOWN_LINE in PAGE
        assert PAGE.count(BOOMTOWN_LINE) == 1
        assert PAGE.count("BoomTown") == 12
        assert "BoomTown vs kvCORE" in PAGE
        assert "/boomtown-alternative" not in PAGE
        assert "url_for('main.boomtown" not in PAGE
        lowered = PAGE.lower()
        assert "moved on" not in lowered
        assert "migration deadline" not in lowered

    def test_cost_section_is_boldtrail_sourced_only(self):
        visible = _visible_copy(PAGE)
        assert "onboarding fee" in visible
        assert "eXp Realty" in visible
        assert "$" not in visible
        assert "boldtrail costs" not in PAGE.lower()
        assert "Sources: boldtrail.com/blog/blog-boldtrail-pricing" in PAGE

    def test_sibling_links(self):
        assert PAGE.count("url_for('main.follow_up_boss_alternative')") == 2
        assert PAGE.count("url_for('main.wise_agent_alternative')") == 2

    def test_footer_disclaimer_is_the_only_added_legal_line(self):
        visible = _visible_copy(PAGE)
        assert DISCLAIMER in visible
        assert visible.count(DISCLAIMER) == 1
        assert "—" not in visible
        assert "/pricing" not in PAGE
        assert "Inside Real Estate" in PAGE
        lowered = visible.lower()
        for phrase in BANNED_SLOP:
            assert phrase not in lowered

    def test_no_invented_legal_entity_name(self):
        lowered = PAGE.lower()
        assert "inside real estate llc" not in lowered
        assert "inside real estate, inc" not in lowered
        assert "holdco" not in lowered
        assert "zillow" not in lowered

    def test_no_banned_slop(self):
        lowered = _visible_copy(PAGE).lower()
        for phrase in BANNED_SLOP:
            assert phrase not in lowered

    def test_faq_matches_json_ld_and_repo_limits(self):
        assert '"@type": "FAQPage"' in PAGE
        assert '"@type": "BreadcrumbList"' in PAGE
        assert '"@id": "{{ app_base_url }}/kvcore-alternative#breadcrumb"' in PAGE
        assert PAGE.count("<summary>") == 7
        assert PAGE.count('"@type": "Question"') == 7
        for question, answer in FAQ_ITEMS:
            assert PAGE.count(question) == 2
            assert f"<summary>{question}</summary>" in PAGE
            assert f'"name": "{question}"' in PAGE
            assert f'"text": "{_json_ld_answer(answer)}"' in PAGE
            for para in _faq_paragraphs(answer):
                assert PAGE.count(para) == 2
                assert f'<p class="faq-answer">{para}</p>' in PAGE
        free_answer = FAQ_ITEMS[2][1]
        assert "one user" in free_answer
        assert "10,000 contacts" in free_answer
        assert "25 B.O.B. messages per day" in free_answer

    def test_no_fake_seo_questions(self):
        for phrase in FAKE_SEO_QUESTIONS:
            assert phrase.lower() not in PAGE.lower()
