"""Access rights, CSRF, login limits and the main flow through the browser."""
import re

import pytest

from app import db, jobs, scoring, security
from app.web import router
from app.settings import settings
from conftest import ORIGIN, PASSWORD, make_pair, payload, work
from test_snapshots import make_pdf

OPEN = {"/healthz", "/login", "/setup"}
ROUTES = [(m, r.path) for r in router.routes for m in getattr(r, "methods", None) or () if m in ("GET", "POST")]


def concrete(path):
    return re.sub(r"\{(\w+)\}", lambda m: {"number": "101", "day": "1", "name": "x.zip"}.get(m[1], "1"), path)


def test_routes_are_found():
    assert len(ROUTES) > 30 and ("POST", "/admin/verwijderen") in ROUTES


@pytest.mark.parametrize("method,path", [r for r in ROUTES if r[1] not in OPEN])
def test_everything_needs_a_login(browser, method, path):
    make_pair()
    reply = browser().request(method, concrete(path), headers=ORIGIN)
    assert reply.status_code == 303 and reply.headers["location"] == "/login"


@pytest.mark.parametrize("method,path", [r for r in ROUTES if r[1].startswith("/admin")])
def test_judges_cannot_use_admin(browser, method, path):
    judge = browser("anna")
    reply = judge.request(method, concrete(path), headers=ORIGIN, data={"csrf": judge.csrf} if method == "POST" else None)
    assert reply.status_code == 403 and "Alleen een beheerder" in reply.text


@pytest.mark.parametrize("path", [p for m, p in ROUTES if m == "POST" and p not in OPEN])
def test_every_change_needs_a_csrf_token_and_our_own_origin(browser, path):
    make_pair()
    admin = browser("admin")
    assert admin.post(concrete(path), data={"csrf": "fout"}, headers=ORIGIN).status_code == 403
    for headers in ({}, {"origin": "https://evil.example"}, {"origin": "null"}, {**ORIGIN, "sec-fetch-site": "cross-site"}, {**ORIGIN, "sec-fetch-site": "same-site"}):
        assert admin.post(concrete(path), data={"csrf": admin.csrf}, headers=headers).status_code == 403


def test_security_headers_and_cookie(browser):
    client = browser()
    reply = client.login("anna")
    cookie = reply.headers["set-cookie"]
    assert cookie.startswith("__Host-blogboek=") and all(x in cookie for x in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    page = client.get("/")
    assert "script-src 'self'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
    assert "<script>" not in page.text and " style=" not in page.text and "onclick" not in page.text


def test_login_is_throttled_per_visitor_not_per_account(browser):
    client = browser()
    assert all(client.login("anna", "fout").status_code == 401 for _ in range(5))
    assert "Te veel" in client.login("anna").text
    other = client.post("/login", data={"username": "anna", "password": PASSWORD}, headers=ORIGIN | {"x-forwarded-for": "9.9.9.9"})
    assert other.status_code == 401  # the test client is not a trusted proxy, so the header is ignored


def test_unknown_and_known_names_get_the_same_answer(browser):
    text = [browser().login(name, "fout").text.replace(name, "") for name in ("anna", "bestaatniet")]
    assert text[0] == text[1]


@pytest.mark.parametrize("peer,header,expected", [
    ("172.17.0.1", "1.2.3.4", "1.2.3.4"), ("172.17.0.1", "6.6.6.6, 1.2.3.4", "1.2.3.4"), ("8.8.8.8", "1.2.3.4", "8.8.8.8"), ("172.17.0.1", "onzin", "172.17.0.1"),
    ("172.17.0.1", "", "172.17.0.1")])
def test_visitor_address(peer, header, expected):
    assert security.client_address(peer, header) == expected


def test_setup_works_once(browser):
    db.con().execute("DELETE FROM users")
    client, data = browser(), {"name": "Eerste", "username": "eerste", "password": PASSWORD}
    assert client.post("/setup", data={**data, "code": "fout"}, headers=ORIGIN).status_code == 400
    assert client.post("/setup", data={**data, "code": "installatie"}, headers=ORIGIN).headers["location"] == "/admin"
    assert client.get("/setup").headers["location"] == "/login"
    assert client.post("/setup", data={**data, "username": "tweede", "code": "installatie"}, headers=ORIGIN).status_code == 400


def test_new_users_must_choose_a_password(browser):
    admin = browser("admin")
    page = admin.submit("/admin/gebruikers", name="Chris", username="chris", role="judge").text
    password = re.findall(r"<code>([^<]+)</code>", page)[1]
    chris = browser()
    chris.login("chris", password)
    assert chris.get("/").headers["location"] == "/wachtwoord"
    assert chris.submit("/wachtwoord", current=password, password="kort").status_code == 400
    assert chris.submit("/wachtwoord", current=password, password=PASSWORD).headers["location"] == "/"


def test_blocking_ends_sessions_and_one_admin_must_remain(browser, people):
    admin, anna = browser("admin"), browser("anna")
    admin.csrf = db.value("SELECT csrf FROM sessions WHERE user_id=?", people["admin"]["id"])
    admin.submit(f"/admin/gebruikers/{people['anna']['id']}", role="judge", active="0")
    assert anna.get("/").headers["location"] == "/login"
    with pytest.raises(security.AuthError, match="minstens één"):
        security.change_user(people["admin"]["id"], "judge", True, "admin")


def test_logout_ends_the_session(browser):
    client = browser("anna")
    token = client.cookies.get("__Host-blogboek")
    client.submit("/logout")
    assert security.session_user(token) is None


def test_import_twice_and_bad_lines(browser):
    admin = browser("admin")
    file = "koppelnummer;categorie;url\r\n101;junioren;https://koppel-101.oefen.invalid\r\n201;;https://koppel-201.oefen.invalid\r\n;;\r\nabc;junioren;x\r\n102;junioren;ftp://x\r\n"
    page = admin.submit("/admin/import", files={"file": ("k.csv", file.encode("utf-8-sig"))}).text
    assert "2 nieuw" in page and "Regel 5" in page and "Regel 6" in page
    page = admin.submit("/admin/import", files={"file": ("k.csv", file.encode("utf-8-sig"))}).text
    assert "0 nieuw, 0 gewijzigd, 2 ongewijzigd" in page
    assert db.row("SELECT category FROM pairs WHERE number=201")["category"] == "senioren"
    work("check")
    assert {r["check_status"] for r in db.rows("SELECT * FROM pairs")} == {"ok"}


def test_quick_entry_uses_the_fixed_address(browser):
    anna = browser("anna")
    anna.submit("/koppel", number="103", url="", dag="1")
    assert db.value("SELECT url FROM pairs WHERE number=103") == "https://wh26-j103.blogspot.com"
    anna.submit("/koppel", number="101", url="koppel-101.oefen.invalid", dag="1")
    db.con().execute("DELETE FROM jobs WHERE payload LIKE '%\"pair_id\":1%'")
    work("snapshot")
    assert "Te beoordelen" in anna.get("/").text


def test_judging_through_the_browser(browser):
    make_pair()
    anna = browser("anna")
    assert anna.submit("/volgende/1").headers["location"] == "/beoordelen/101/1"
    page = anna.get("/beoordelen/101/1").text
    assert "Wij zijn koppel 101" in page and "Post 4" in page
    refused = anna.judge("/beoordelen/101/1", payload(confirm=True, scores={}))
    assert refused.status_code == 422 and "opmaak" in refused.json()["fields"]
    assert anna.judge("/beoordelen/101/1", payload(confirm=True)).json() == {"url": "/?dag=1"}
    assert "Bevestigd door anna" in anna.get("/beoordelen/101/1").text
    assert "27" in anna.get("/uitslag").text
    assert anna.get("/uitslag.csv").headers["content-type"].startswith("text/csv")


@pytest.mark.parametrize("body", [b"[]", b"niks", b'{"scores": []}', b'{"version": 1, "snapshot": 1, "scores": {"opmaak": {"value": NaN}}}', b'{"version":1,"snapshot":1,"scores":{"opmaak":5}}'])
def test_strange_input_gives_a_message_not_a_crash(browser, body):
    make_pair()
    anna = browser("anna")
    anna.submit("/claim/101/1")
    reply = anna.post("/beoordelen/101/1", content=body, headers={**ORIGIN, "x-csrf": anna.csrf, "accept": "application/json"})
    assert reply.status_code in (400, 409, 422) and reply.json()["message"]


def test_blog_scripts_never_reach_the_judge(browser):
    from conftest import make_blog
    make_pair(blog=make_blog(text="</p><script>alert(1)</script><img src=x onerror=alert(2)><p>gewoon <b>dik</b>"))
    page = browser("anna").get("/beoordelen/101/1").text
    assert "alert(" not in page and "<b>dik</b>" in page


def test_pdf_upload_and_view(browser):
    make_pair(blog=False)
    anna = browser("anna")
    anna.submit("/pdf/101/1", files={"file": ("blog.pdf", make_pdf("Wij zijn koppel 101"))})
    page = anna.get("/beoordelen/101/1").text
    link = re.search(r'href="(/pdf/\d+)"', page)[1]
    assert anna.get(link).content.startswith(b"%PDF-") and "De PDF is toegevoegd" in page
    assert browser().get(link).status_code == 303


def test_large_and_unsized_bodies_are_refused(browser):
    anna = browser("anna")
    assert anna.post("/koppel", content=b"x" * 600_000, headers=ORIGIN).status_code == 413
    assert anna.post("/koppel", content=iter([b"x"]), headers=ORIGIN).status_code == 411


def test_model_editor_shows_errors_and_keeps_text(browser):
    admin = browser("admin")
    page = admin.submit("/admin/model", model_yaml="naam: [kapot", prompt="Mijn prompt")
    assert page.status_code == 400 and "Niet bewaard" in page.text and "Mijn prompt" in page.text


def test_ai_switch_needs_a_key(request, monkeypatch):
    monkeypatch.setattr(settings, "practice", False)
    db.reset_connections()
    db.init()
    scoring.seed()
    admin = request.getfixturevalue("browser")("admin")
    admin.submit("/admin/ai", aan="1")
    assert "ANTHROPIC_API_KEY_SONNET" in admin.get("/admin").text and db.get_setting("ai_aan", "0") == "0"


def test_filters(browser):
    make_pair(101)
    make_pair(207, blog=False)
    jobs.add_snapshot(2, 1, "test")
    work()
    anna = browser("anna")
    unreadable = anna.get("/overzicht/tabel?dag=1&filter=onleesbaar").text
    assert "/beoordelen/207/1" in unreadable and "/beoordelen/101/1" not in unreadable
    assert "/beoordelen/207/1" not in anna.get("/overzicht/tabel?dag=1&categorie=junioren").text


def test_unknown_pages_and_days(browser):
    make_pair()
    anna = browser("anna")
    assert anna.get("/bestaat-niet").status_code == 404
    assert anna.get("/beoordelen/999/1").status_code == 404 and anna.submit("/claim/999/1").status_code in (303, 404)
    assert anna.get("/beoordelen/101/3").status_code == 403
    assert anna.get("/openapi.json").status_code == 404
