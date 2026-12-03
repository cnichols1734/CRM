"""GET/HEAD trailing-slash URLs 301 to the slashless AgentFlow canonical."""

from config import DEFAULT_APP_BASE_URL


CANONICAL = DEFAULT_APP_BASE_URL.rstrip("/")
BLUEPRINT_ROOTS = (
    "/transactions/",
    "/reports/",
    "/resources/",
    "/partners/",
    "/tax-protest/",
)


def test_marketing_trailing_slash_is_301(client):
    resp = client.get("/free-real-estate-crm/")
    assert resp.status_code == 301
    assert resp.headers["Location"] == f"{CANONICAL}/free-real-estate-crm"


def test_marketing_trailing_slash_keeps_query_string(client):
    resp = client.get("/free-real-estate-crm/?utm_source=test")
    assert resp.status_code == 301
    assert (
        resp.headers["Location"]
        == f"{CANONICAL}/free-real-estate-crm?utm_source=test"
    )


def test_login_trailing_slash_keeps_next_query(client):
    resp = client.get("/login/?next=/dashboard")
    assert resp.status_code == 301
    assert resp.headers["Location"] == f"{CANONICAL}/login?next=/dashboard"


def test_register_trailing_slash_is_301(client):
    resp = client.get("/register/")
    assert resp.status_code == 301
    assert resp.headers["Location"] == f"{CANONICAL}/register"


def test_root_stays_200(client):
    resp = client.get("/")
    assert resp.status_code == 200


def test_post_login_slash_stays_404(client):
    resp = client.post("/login/")
    assert resp.status_code != 301
    assert resp.status_code == 404


def test_post_login_without_slash_is_not_301(client):
    resp = client.post("/login")
    assert resp.status_code != 301
    assert resp.status_code == 200


def test_head_marketing_trailing_slash_is_301(client):
    resp = client.head("/free-real-estate-crm/")
    assert resp.status_code == 301
    assert resp.headers["Location"] == f"{CANONICAL}/free-real-estate-crm"


def test_blueprint_roots_do_not_strip_slash(client):
    for path in BLUEPRINT_ROOTS:
        resp = client.get(path)
        assert resp.status_code != 301, path
        assert resp.status_code == 302, path
        location = resp.headers.get("Location", "")
        assert "/login" in location, path
        assert location != f"{CANONICAL}{path.rstrip('/')}", path


def test_transactions_slashless_still_308s_to_slash(client):
    resp = client.get("/transactions")
    assert resp.status_code == 308
    assert resp.headers["Location"].endswith("/transactions/")


def test_unknown_trailing_slash_stays_404(client):
    resp = client.get("/this-page-does-not-exist/")
    assert resp.status_code == 404
