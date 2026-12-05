"""Public /wise-agent-alternative page: route, SEO, sitemap, and copy guards."""
import json
import re
from pathlib import Path

from tier_config.tier_limits import get_tier_defaults


ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "templates" / "wise_agent_alternative.html").read_text()
FUB = (ROOT / "templates" / "follow_up_boss_alternative.html").read_text()
FREE_LIMITS = get_tier_defaults("free")

PAGE_PATH = "/wise-agent-alternative"
# Monthly re-check: re-read wiseagent.com/pricing. If $49 changes, TITLE, META,
# and the pricing section must change together. The FAQ, hero, and table also
# carry this number.
TITLE = "Wise Agent Alternative: Free CRM vs $49 a Month | AgentFlow"
H1 = "Looking for a Wise Agent alternative?"
META = (
    "Wise Agent costs $49 a month after a 14-day trial. "
    "AgentFlow has a free plan with up to 10,000 contacts and no card. "
    "See what each one covers."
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
        "What is B.O.B.?",
        "B.O.B. is the AI assistant inside AgentFlow. You can ask it questions about your CRM or tell it to do CRM work for you.\n\nIf you can do something in AgentFlow, you can ask B.O.B. to do it for you.",
    ),
    (
        "Is AgentFlow really free?",
        "Yes. AgentFlow has a free plan, not just a free trial. You don't need a credit card to start.\n\nThe current free plan includes one user, up to 10,000 contacts and 25 B.O.B. messages per day.",
    ),
    (
        "Can I try AgentFlow without moving everything over?",
        "Yes. You can create a free account and try AgentFlow with a few contacts first. There's no need to commit to a paid plan just to see whether it works for you.",
    ),
    (
        "Is AgentFlow a full replacement for Wise Agent?",
        "That depends. If you need paid team logins, WiseText, WiseSocial or the transaction and marketing tools on their pricing page, AgentFlow doesn't currently try to duplicate all of that.\n\nIf what you need is a straightforward CRM for contacts, tasks, follow-ups and day-to-day client work, AgentFlow may be a much simpler fit.",
    ),
    (
        "How much does Wise Agent cost?",
        "Their pricing page lists CRM at $49 a month, or $499 a year ($42 a month billed annually). There is a 14-day free trial. There is no published free plan.",
    ),
)
FAKE_SEO_QUESTIONS = (
    "origentech",
    "Is this HubSpot",
    "Is this Follow Up Boss or HubSpot",
    "Is this origentech.com or Origin CRM",
    "What can B.O.B. do?",
    "How much is Wise Agent?",
    "Does Wise Agent have a free plan?",
    "What does AgentFlow include?",
    "Can I buy Pro today?",
)
TABLE_ROWS = (
    ("Starting price", "$49/month on CRM", "Free"),
    ("Free plan", "No, 14-day free trial", "Yes"),
    ("Credit card", "Not published", "No"),
    ("Contacts", "Not published", "Up to 10,000 on free"),
    ("Free-plan users", "N/A", "1"),
    ("Calendar", "Team-friendly calendar", "Google Calendar task sync"),
    ("Calling & texting", "WiseText paid add-on", "Not included"),
    ("Shared team logins", "Up to 5 on one login", "1 user"),
)
SECTION_HEADINGS = (
    "AgentFlow vs. Wise Agent",
    "Wise Agent pricing, as of December 2026",
    "The biggest difference is what you actually need",
    "Then there's B.O.B.",
    "When Wise Agent is probably the better fit",
    "When AgentFlow may be the better fit",
    "Other CRMs agents weigh against Wise Agent",
    "Common questions",
)
HERO_LINES = (
    "Wise Agent is a real estate CRM with published pricing and a 14-day trial. It starts at $49 a month on their pricing page. A lot of agents use it. Not every agent wants another monthly bill to manage contacts, tasks and follow-ups.",
    "AgentFlow gives individual real estate agents a simpler place to do that work, with a free real estate CRM you can keep using.",
    "No credit card required.",
    "Free plan · 1 user · Up to 10,000 contacts · 25 B.O.B. messages per day",
)
DISCLAIMER = (
    "Wise Agent is a trademark of its owner. AgentFlow is not affiliated. "
    "Facts from wiseagent.com/pricing as of 2026-12-05."
)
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


class TestWiseAgentAlternativeRoute:
    def test_page_returns_200(self, client):
        resp = client.get(PAGE_PATH)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert H1 in html
        assert 'href="/register"' in html

    def test_logged_in_user_still_gets_200(self, owner_a_client):
        resp = owner_a_client.get(PAGE_PATH)
        assert resp.status_code == 200


class TestWiseAgentAlternativeSeo:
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
        software = next(node for node in graph if node["@type"] == "SoftwareApplication")
        assert software["description"] == META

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
                "name": "Wise Agent alternative",
                "item": f"{base}{PAGE_PATH}",
            },
        ]
        visible = _visible_copy(html)
        assert "Home" not in visible
        assert "breadcrumb" not in visible.lower()

    def test_no_robots_noindex(self, client):
        html = client.get(PAGE_PATH).get_data(as_text=True)
        assert "noindex" not in html.lower()


class TestWiseAgentAlternativeCopy:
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

    def test_no_invented_wise_agent_contact_cap_or_ai_row(self):
        visible = _visible_copy(PAGE)
        assert re.search(r"Wise Agent[^.]*unlimited contacts", visible, flags=re.I) is None
        assert "unlimited contacts" not in PAGE.lower()
        assert ">AI<" not in PAGE
        assert "<th" in PAGE
        assert re.search(r">\s*AI\s*<", PAGE) is None
        assert "FUB AI" not in PAGE
        assert "Wise Agent AI" not in PAGE
        assert "Wise Agent contact cap" not in PAGE
        assert re.search(r"Contacts\s+Not published\s+Up to 10,000 on free", visible) is not None

    def test_does_not_guess_wise_agent_credit_card(self):
        visible = _visible_copy(PAGE)
        assert re.search(r"Credit card\s+Not published\s+No", visible) is not None
        lowered = PAGE.lower()
        assert "trial requires a card" not in lowered
        assert "trial requires a credit card" not in lowered
        assert "need a credit card for the trial" not in lowered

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
            r"Calling & texting\s+WiseText paid add-on\s+Not included",
            visible,
        ) is not None
        lowered = visible.lower()
        assert "origen includes calling" not in lowered
        assert "origen includes texting" not in lowered
        assert "origen calling" not in lowered
        assert "lead routing" not in lowered
        assert "idx" not in lowered
        assert "twilio" not in lowered
        assert "automated crm migration" not in lowered
        assert "import from wise agent" not in lowered

    def test_alternative_phrase_is_not_stuffed(self):
        body = _body_copy(PAGE)
        matches = re.findall(r"wise agent alternative", body, flags=re.I)
        assert len(matches) <= 1
        page_without_json_ld = re.sub(
            r'<script type="application/ld\+json">.*?</script>',
            "",
            PAGE,
            flags=re.S,
        )
        assert page_without_json_ld.lower().count("wise agent alternative") <= 3

    def test_footer_disclaimer_is_the_only_added_legal_line(self):
        visible = _visible_copy(PAGE)
        assert DISCLAIMER in visible
        assert visible.count(DISCLAIMER) == 1
        assert "BoomTown" not in PAGE
        assert "—" not in visible
        assert 'href="/pricing"' not in PAGE
        assert "url_for('main.pricing')" not in PAGE
        lowered = visible.lower()
        for phrase in BANNED_SLOP:
            assert phrase not in lowered

    def test_no_invented_legal_entity_name(self):
        lowered = PAGE.lower()
        assert "wise agent llc" not in lowered
        assert "wise agent, inc" not in lowered
        assert "wiseagent inc" not in lowered
        assert "holdco" not in lowered

    def test_no_banned_slop(self):
        lowered = _visible_copy(PAGE).lower()
        for phrase in BANNED_SLOP:
            assert phrase not in lowered

    def test_faq_matches_json_ld_and_repo_limits(self):
        assert '"@type": "FAQPage"' in PAGE
        assert '"@type": "BreadcrumbList"' in PAGE
        assert '"@id": "{{ app_base_url }}/wise-agent-alternative#breadcrumb"' in PAGE
        assert PAGE.count("<summary>") == 5
        assert PAGE.count('"@type": "Question"') == 5
        for question, answer in FAQ_ITEMS:
            assert PAGE.count(question) == 2
            assert f"<summary>{question}</summary>" in PAGE
            assert f'"name": "{question}"' in PAGE
            assert f'"text": "{_json_ld_answer(answer)}"' in PAGE
            for para in _faq_paragraphs(answer):
                assert PAGE.count(para) == 2
                assert f'<p class="faq-answer">{para}</p>' in PAGE
        free_answer = FAQ_ITEMS[1][1]
        assert "one user" in free_answer
        assert "10,000 contacts" in free_answer
        assert "25 B.O.B. messages per day" in free_answer

    def test_no_fake_seo_questions(self):
        for phrase in FAKE_SEO_QUESTIONS:
            assert phrase.lower() not in PAGE.lower()

    def test_no_extra_wise_agent_prices_in_table(self):
        match = re.search(r"<table\b[^>]*>.*?</table>", PAGE, flags=re.S)
        assert match is not None
        table = match.group(0)
        assert "$11" not in table
        assert "$20" not in table
        assert "$80" not in table
        assert "$69" not in table
        assert "$59" not in table
        assert "$49/month on CRM" in table
        assert "$499" in PAGE
        assert "$42" in PAGE

    def test_pricing_section_matches_wiseagent_pricing_page(self):
        visible = _visible_copy(PAGE)
        assert "Wise Agent pricing, as of December 2026" in PAGE
        assert "$49 a month" in visible
        assert "$42 a month billed annually" in visible
        assert "$499 a year" in visible
        assert "$11 a month add-on" in visible
        assert "$20 a month" in visible
        assert "$69 a month" in visible
        assert "Source: wiseagent.com/pricing, checked December 5, 2026." in visible

    def test_sibling_links(self):
        assert PAGE.count("url_for('main.follow_up_boss_alternative')") == 2
        assert PAGE.count("url_for('main.kvcore_alternative')") == 2
