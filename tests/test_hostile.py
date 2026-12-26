"""Regression tests for the security review: one bad blog must never stop the app for everyone."""
import socket
import ssl
import subprocess
import sys
import threading
import time

import pytest

from app import backup, db, jobs, judging, readers, safe_http, snapshots
from app.readers import Blog, Post, Unreadable
from app.safe_http import FetchError, Response
from app.settings import settings
from app.textutil import TOO_LONG, for_display, html_to_text, mask, quote_found, sanitize
from conftest import ORIGIN, TEXT, full_scores, make_blog, make_pair, payload, work


def seconds(call, *args):
    start = time.perf_counter()
    call(*args)
    return time.perf_counter() - start


@pytest.mark.parametrize("text", ["a" * 1_000_000, "a." * 500_000, "a@" * 500_000, "0" * 1_000_000, "0 " * 500_000, "a@b." * 250_000, "06-" * 300_000, "(at)" * 250_000])
def test_masking_is_fast_for_any_text(text):
    assert seconds(mask, text) < 3


NESTED = {"wide": "<p>" + "".join(f"<b id={n}>" for n in range(3000)) + "<p>x" * 3000, "deep": "<div>" * 100_000, "open": "<" * 200_000,
          "attributes": "<a " + "x=1 " * 100_000 + ">", "comment": "<!--" * 100_000, "close": "</b>" * 200_000, "entity": "&" * 3_000_000, "text": "<p>a" * 500_000}


@pytest.mark.parametrize("name", NESTED)
def test_html_stays_small_and_fast(name):
    assert seconds(sanitize, NESTED[name]) < 5 and seconds(html_to_text, NESTED[name]) < 5
    assert len(sanitize(NESTED[name])) < 20 * len(NESTED[name]) + 1000


def test_tidying_keeps_normal_layout():
    html = "<h2>Post 1</h2><ul><li>een<li>twee</ul><p>Dit is <b>dik <i>en</b> schuin</i></p><table><tr><td>x</td></tr></table>"
    clean = sanitize(html)
    assert all(x in clean for x in ("<h2>Post 1</h2>", "<li>een</li>", "<li>twee</li>", "<b>dik", "<td>x</td>")) and "1 &lt; 2" in sanitize("<p>1 &lt; 2</p>")


def test_long_posts_are_cut_with_a_message():
    assert "te lang" in sanitize("<p>" + "woord " * 100_000 + "</p>") and "te lang" not in sanitize("<p>" + "woord " * 20_000 + "</p>")
    shown = for_display(["<p>kort</p>", "&" * 1_400_000, "x" * 200_000, "<p>ook kort</p>"])
    assert shown[0] == ("<p>kort</p>", 0) and shown[2][0] == shown[3][0] == TOO_LONG


def test_a_huge_blog_cannot_block_the_judging_page(browser):
    make_pair(blog=Blog("Test", [Post(str(n), "x", "&" * 300_000, "2026-12-28T12:00:00+01:00") for n in range(30)]))
    anna = browser("anna")
    assert seconds(anna.get, "/beoordelen/101/1") < 15


def test_quote_search_is_fast():
    assert seconds(quote_found, "a ... " * 60, "a b " * 200_000) < 3


@pytest.mark.parametrize("number", ["06 - 12345678", "06 \u2013 12345678", "(06) 12345678", "(010) 123 45 67", "+31 (0)6 - 1234 5678"])
def test_common_phone_notations_are_masked(number):
    assert mask(f"Bel {number} nu") in ("Bel [telefoonnummer] nu", "Bel ([telefoonnummer] nu")


def test_feed_has_one_limit_for_all_pages(monkeypatch):
    body = b'{"feed": {"openSearch$totalResults": {"$t": "300"}, "entry": [{"id": {"$t": "1"}, "content": {"$t": "' + b"x" * 5_000_000 + b'"}}]}}'
    calls = []
    monkeypatch.setattr(readers, "fetch", lambda url: calls.append(url) or Response(200, url, {}, body))
    with pytest.raises(Unreadable, match="te groot"):
        readers.read_blog("https://wh26-j101.blogspot.com")
    assert len(calls) == 3


def test_pasted_images_are_left_out():
    post = Post("1", "x", f"<p>Hoi</p><img src='data:image/png;base64,{'A' * 3_000_000}'><p>Dag</p>")
    assert len(post.html) < 100 and html_to_text(post.html) == "Hoi\n[afbeelding]\nDag"


@pytest.mark.parametrize("body", [b"[]", b"5", b'{"feed": 5}', b'{"feed": {"entry": 5}}', b'{"feed": {"openSearch$totalResults": {"$t": "x"}}}',
                                  b'{"feed": {"openSearch$totalResults": {"$t": "1"}, "entry": [5]}}', b"[" * 100_000, b"\xff\xfe"])
def test_strange_feeds_end_in_a_clear_status(monkeypatch, body):
    monkeypatch.setattr(readers, "fetch", lambda url: Response(200, url, {}, body))
    pair = make_pair(blog=False, url="https://wh26-j101.blogspot.com")
    jobs.add_snapshot(pair, 1, "test")
    work("snapshot")
    [row] = judging.overview(1)
    assert row["status"] == "onleesbaar" and row["message"]


def test_blog_that_kills_the_app_is_given_up():
    pair = make_pair(blog=False)
    jobs.add_snapshot(pair, 1, "test")
    for _ in range(10):  # each round: the job starts, then the process dies
        if jobs._claim(("snapshot",)) is None:
            break
        jobs.recover()
    assert judging.overview(1)[0]["status"] == "onleesbaar"


@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "gisteren", "", None])
def test_strange_dates_do_not_break_the_page(browser, stamp):
    make_pair(blog=Blog("Test", [Post("1", "x", f"<p>{TEXT}</p>", stamp or "", stamp or "")]))
    assert browser("anna").get("/beoordelen/101/1").status_code == 200


def test_repeating_day_one_is_flagged():
    pair = make_pair()
    snapshots.store(pair, 2, make_blog(Post("nieuw", "Opnieuw", f"<p>{TEXT}</p>", "2026-12-29T12:00:00+01:00")), "u", "test")
    assert "kopie_dag1" in judging.overview(2)[0]["flags"]


def test_day_two_with_the_same_kind_of_photos_is_not_flagged():
    pair = make_pair(blog=make_blog(Post("1", "Dag 1", f"<p>{TEXT}</p>" + "<img src='x.jpg'>" * 30, "2026-12-28T12:00:00+01:00")))
    new = "<p>Vandaag liepen we langs het kanaal naar post 5 en daar kregen we soep.</p>" + "<img src='y.jpg'>" * 30
    snapshots.store(pair, 2, make_blog(Post("2", "Dag 2", new, "2026-12-29T12:00:00+01:00")), "u", "test")
    assert "kopie_dag1" not in judging.overview(2)[0]["flags"]


def test_comparing_with_a_long_day_one_is_fast():
    long = "".join(f"<p>Zin nummer {n} van een heel lang verslag.</p>" for n in range(20_000))
    pair = make_pair(blog=make_blog(Post("1", "Dag 1", long, "2026-12-28T12:00:00+01:00")))
    posts = [Post(f"n{n}", "Dag 2", "<p>Iets nieuws over vandaag.</p>", "2026-12-29T12:00:00+01:00") for n in range(300)]
    assert seconds(snapshots.store, pair, 2, make_blog(*posts), "u", "test") < 5


def test_failed_commit_leaves_nothing_open():
    reader = db.connect()
    db.con().execute("PRAGMA busy_timeout=50")
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM settings").fetchall()
    with pytest.raises(Exception, match="locked"):
        db.set_setting("x", "1")
    assert not db.con().in_transaction
    reader.execute("COMMIT")
    db.set_setting("x", "2")
    assert db.connect().execute("SELECT value FROM settings WHERE key='x'").fetchone()[0] == "2"


def test_restore_works_when_the_current_database_is_broken():
    make_pair()
    archive = backup.create()
    archive.rename(settings.restore_dir / "b.zip")
    db.con().close()
    db.reset_connections()
    settings.db_path.write_bytes(b"kapot" * 1000)
    assert backup.apply_pending()
    db.reset_connections()
    assert db.value("SELECT COUNT(*) FROM pairs") == 1 and (settings.backups_dir / "blogboek-kapot.sqlite").exists()


def test_confirming_during_a_read_stays_confirmed(people, monkeypatch):
    pair = make_pair()
    judging.claim(101, 1, people["anna"])
    jobs.add_snapshot(pair, 1, "test")

    def slow_blog(url):
        judging.save(101, 1, people["anna"], payload(scores=full_scores()), True)
        raise Unreadable("Het blog is niet openbaar.")
    monkeypatch.setattr(jobs, "read_blog", slow_blog)
    work("snapshot")
    [row] = judging.overview(1)
    assert row["status"] == "bevestigd" and "onleesbaar" not in row["flags"]


def test_very_long_titles_do_not_become_an_expensive_prompt():
    db.set_setting("ai_aan", "1")
    pair = make_pair(blog=Blog("Test", [Post(str(n), "t" * 10_000, f"<p>{TEXT}</p>") for n in range(50)]))
    assert jobs.add_ai(pair, 1) == 0


@pytest.mark.parametrize("number", ["\u00b2", "9" * 5000, "-1", "1e3", ""])
def test_odd_pair_numbers(browser, number):
    admin = browser("admin")
    assert admin.submit("/koppel", number=number, dag="1").status_code == 303
    file = f"koppelnummer,categorie,url\n{number},junioren,x\n101,junioren,koppel-101.oefen.invalid\n"
    assert "1 nieuw" in admin.submit("/admin/import", files={"file": ("k.csv", file.encode())}).text or db.value("SELECT COUNT(*) FROM pairs") == 1


def test_chunked_uploads_are_refused(browser):
    reply = browser().post("/login", content=b"x=1", headers={**ORIGIN, "content-length": "3", "transfer-encoding": "chunked"})
    assert reply.status_code == 411


@pytest.fixture
def server(monkeypatch, tmp_path):
    """Raw TCP server; `behave(connection)` decides what a blog host does."""
    listener = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(safe_http, "resolve", lambda host, port: ["93.184.215.14"])
    monkeypatch.setattr(safe_http, "connect", lambda ip, port, timeout: socket.create_connection(listener.getsockname(), timeout=timeout))

    def start(behave):
        def loop():
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=behave, args=(connection,), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()
    yield start
    listener.close()


def test_silent_tls_server_cannot_hold_a_worker(server):
    server(lambda c: time.sleep(30))
    start = time.monotonic()
    with pytest.raises(FetchError, match="langzaam|mislukt"):
        safe_http.fetch("https://blog.example/", deadline=1)
    assert time.monotonic() - start < 3


def test_slow_reply_after_a_late_handshake_stops_at_the_deadline(server, monkeypatch, tmp_path):
    key, cert = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2", "-subj", "/CN=blog.example",
                    "-addext", "subjectAltName=DNS:blog.example"], check=True, capture_output=True)
    trusting, default = ssl.create_default_context(cafile=cert), ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    default.load_cert_chain(cert, key)
    monkeypatch.setattr(safe_http.ssl, "create_default_context", lambda: trusting)

    def behave(connection):
        time.sleep(0.8)
        try:
            tls = default.wrap_socket(connection, server_side=True)
            tls.recv(4096)
            tls.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            for _ in range(100):
                tls.sendall(b"x")
                time.sleep(0.2)
        except OSError:
            pass
    server(behave)
    start = time.monotonic()
    with pytest.raises(FetchError):
        safe_http.fetch("https://blog.example/", deadline=1.5)
    assert time.monotonic() - start < 3


def test_cut_off_answers_are_retried(server):
    def behave(connection):
        connection.recv(4096)
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\nhalf")
        connection.close()
    server(behave)
    with pytest.raises(FetchError) as cut:
        safe_http.fetch("http://blog.example/")
    assert cut.value.retry


def test_pdf_with_endless_text_is_cut(monkeypatch, capsysbinary):
    import pypdf
    from app import pdftext

    class Reader:
        def __init__(self, path):
            self.pages = [type("Page", (), {"extract_text": lambda self: "x" * 400_000})()] * 200
    monkeypatch.setattr(pypdf, "PdfReader", Reader)
    monkeypatch.setitem(sys.modules, "resource", None)
    pdftext.main("x")
    assert len(capsysbinary.readouterr().out) < 1_100_000
