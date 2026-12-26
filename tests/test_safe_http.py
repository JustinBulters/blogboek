"""SSRF protection. A local stub stands in for the internet: the address checks run on fake public addresses."""
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import safe_http
from app.safe_http import FetchError, address_allowed, fetch, split_url

PUBLIC = "93.184.215.14"


@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.8.8.8", "0.0.0.0", "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1", "169.254.169.254", "100.64.0.1",
    "192.0.0.1", "192.0.2.1", "198.18.0.1", "198.51.100.1", "203.0.113.1", "224.0.0.1", "240.0.0.1", "255.255.255.255",
    "::", "::1", "fe80::1", "fe80::1%eth0", "fc00::1", "fd12:3456::1", "ff02::1", "fec0::1", "2001:db8::1", "::ffff:127.0.0.1", "::ffff:192.168.0.1",
    "::ffff:a00:1", "::127.0.0.1", "64:ff9b::7f00:1", "64:ff9b::c0a8:1", "64:ff9b:1::1", "2002:7f00:1::", "2002:c0a8:1::1", "2001:0:1:2:3:4:5:6", "onzin", ""])
def test_private_and_reserved_addresses_are_blocked(address):
    assert not address_allowed(address)


@pytest.mark.parametrize("address", [PUBLIC, "142.250.179.161", "2a00:1450:400e:811::2001"])
def test_public_addresses_are_allowed(address):
    assert address_allowed(address)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.nl/", "gopher://example.nl/", "http://example.nl:8080/", "https://example.nl:80/", "http://example.nl:443/",
    "http://user:pass@example.nl/", "http://user@example.nl/", "http:///x", "http://example.nl\\@evil/", "http://example.nl/a b", "http://example.nl/\r\nX: y",
    "javascript:alert(1)", "https://blogboek.example.nl/", "https://BLOGBOEK.example.nl./", "http://example.nl:99999/"])
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(FetchError):
        split_url(url)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://[::1]/", "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/", "http://127.1/", "http://localhost/",
                                 "http://[::ffff:127.0.0.1]/", "http://169.254.169.254/latest/meta-data/"])
def test_literal_internal_addresses_never_connect(url, monkeypatch):
    monkeypatch.setattr(safe_http, "connect", lambda *a: pytest.fail("connected"))
    with pytest.raises(FetchError):
        fetch(url)


class Stub(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        Stub.seen.append((self.headers["Host"], self.path))
        if self.path.startswith("/naar?"):
            self.send_response(302)
            self.send_header("Location", self.path[6:])
            self.end_headers()
        elif self.path == "/groot":
            self.send_response(200)
            self.end_headers()
            try:
                self.wfile.write(b"x" * 300_000)
            except OSError:
                pass
        elif self.path == "/druppel":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    threading.Event().wait(0.1)
            except OSError:
                pass
        else:
            self.send_response(503 if self.path == "/kapot" else 200)
            self.end_headers()
            self.wfile.write(b"hallo")

    def log_message(self, *args):
        pass


@pytest.fixture
def web(monkeypatch):
    """Host names resolve to `names`; allowed connections end up at the local stub."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    names, dialled = {"blog.example": [PUBLIC]}, []
    Stub.seen = []

    def connect(ip, port, timeout):
        dialled.append(ip)
        return socket.create_connection(("127.0.0.1", server.server_port), timeout=timeout)

    monkeypatch.setattr(safe_http, "resolve", lambda host, port: names.get(host) or [host])
    monkeypatch.setattr(safe_http, "connect", connect)
    yield names, dialled
    server.shutdown()


def test_normal_page(web):
    assert fetch("http://blog.example/x").body == b"hallo"
    assert Stub.seen == [("blog.example", "/x")] and web[1] == [PUBLIC]


@pytest.mark.parametrize("target", ["http://127.0.0.1/geheim", "http://[::1]/geheim", "http://[fd00::1]/", "http://intern.example/", "http://zes.example/",
                                    "file:///etc/passwd", "http://blog.example:8080/", "//10.0.0.1/", "http://[::ffff:10.0.0.1]/", "https://blogboek.example.nl/admin"])
def test_redirects_to_internal_targets_are_blocked(web, target):
    names, dialled = web
    names["intern.example"], names["zes.example"] = ["192.168.1.10"], ["fd00::10"]
    with pytest.raises(FetchError):
        fetch(f"http://blog.example/naar?{target}")
    assert dialled == [PUBLIC]


def test_one_private_address_among_public_ones_blocks_the_host(web):
    web[0]["gemengd.example"] = [PUBLIC, "10.0.0.5"]
    with pytest.raises(FetchError, match="afgeschermd"):
        fetch("http://gemengd.example/")
    assert not web[1]


def test_dns_rebinding_cannot_switch_the_address(web, monkeypatch):
    answers = [[PUBLIC], ["127.0.0.1"]]
    monkeypatch.setattr(safe_http, "resolve", lambda host, port: answers.pop(0))
    assert fetch("http://wissel.example/").status == 200
    assert web[1] == [PUBLIC] and len(answers) == 1  # resolved once, connected to what was checked


def test_redirect_loop_size_and_time_limits(web):
    with pytest.raises(FetchError, match="te vaak"):
        fetch("http://blog.example/naar?/naar?/naar?/naar?/naar?/naar?/x")
    with pytest.raises(FetchError, match="te groot"):
        fetch("http://blog.example/groot", max_bytes=100_000)
    with pytest.raises(FetchError, match="langzaam") as slow:
        fetch("http://blog.example/druppel", deadline=1)
    assert slow.value.retry


def test_temporary_errors_are_retried(web):
    with pytest.raises(FetchError) as broken:
        fetch("http://blog.example/kapot")
    assert broken.value.retry and broken.value.status == 503
