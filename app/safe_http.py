"""HTTP GET for participant-supplied URLs, hardened against server-side request forgery.

The host name is resolved once, every address is checked, and the socket is opened to exactly
that checked address. The name is never resolved again, so DNS rebinding cannot switch it.
Each redirect goes through the same checks.
"""
import http.client
import ipaddress
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from .settings import settings

MAX_REDIRECTS = 4
DEADLINE = 20.0
USER_AGENT = "Mozilla/5.0 (compatible; blog-snapshot/1.0)"
_EXTRA_BLOCKED = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15", "fec0::/10",
                                                        "64:ff9b::/96", "64:ff9b:1::/48")]


class FetchError(Exception):
    """Dutch message for the user; `retry` tells the queue whether trying again makes sense."""

    def __init__(self, message, retry=False, status=0):
        super().__init__(message)
        self.message, self.retry, self.status = message, retry, status


@dataclass
class Response:
    status: int
    url: str
    headers: dict
    body: bytes


def address_allowed(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6:
        embedded = [ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())]
        if int(ip) >> 32 == 0:  # deprecated IPv4-compatible addresses, includes :: and ::1
            return False
        if any(e is not None and not address_allowed(str(e)) for e in embedded):
            return False
        if ip.ipv4_mapped is not None:
            return True
    if any(ip.version == n.version and ip in n for n in _EXTRA_BLOCKED):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local
                                 or ip.is_reserved or ip.is_unspecified)


def resolve(host: str, port: int) -> list[str]:
    try:
        # IPv4 only: with IPv6, devices in the home network can have public addresses that no check can recognise.
        found = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise FetchError("Dit webadres bestaat niet. Controleer de spelling.") from None
    return list(dict.fromkeys(item[4][0] for item in found))


def connect(ip: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((ip, port), timeout=timeout)


def split_url(url: str):
    """Validate a URL and return (scheme, host, port, path)."""
    if any(ord(c) < 33 or ord(c) == 127 for c in url) or "\\" in url:
        raise FetchError("Het webadres bevat ongeldige tekens.")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FetchError("Het webadres is ongeldig.") from None
    if parts.scheme not in ("http", "https"):
        raise FetchError("Alleen adressen met http of https zijn toegestaan.")
    if parts.username is not None or parts.password is not None:
        raise FetchError("Een webadres met inloggegevens is niet toegestaan.")
    standard = 443 if parts.scheme == "https" else 80
    if port not in (None, standard):
        raise FetchError("Alleen standaardpoorten zijn toegestaan.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise FetchError("Het webadres is ongeldig.")
    if ":" not in host:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise FetchError("Het webadres is ongeldig.") from None
    if settings.public_host and host == settings.public_host:
        raise FetchError("Dit adres is van deze app zelf.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, host, standard, path.encode("ascii", "ignore").decode() if not path.isascii() else path


def _open(host, port, timeout):
    addresses = resolve(host, port)
    if not addresses or not all(address_allowed(a) for a in addresses):
        raise FetchError("Dit adres wijst naar een afgeschermd netwerk en is geblokkeerd.")
    error = None
    for ip in addresses[:4]:
        try:
            return connect(ip, port, timeout)
        except OSError as exc:
            error = exc
    raise FetchError("De website is niet bereikbaar.", retry=True) from error


def _get_once(url, max_bytes, stop_at):
    scheme, host, port, path = split_url(url)
    remaining = stop_at - time.monotonic()
    if remaining <= 0:
        raise FetchError("De website reageert te langzaam.", retry=True)
    sock = _open(host, port, min(8.0, remaining))
    timed_out = threading.Event()

    def abort():
        timed_out.set()
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    # One timer limits the whole exchange, so a server that drips bytes cannot hold a worker.
    timer = threading.Timer(max(0.1, stop_at - time.monotonic()), abort)
    timer.daemon = True
    timer.start()
    try:
        if scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host, do_handshake_on_connect=False)
            sock.do_handshake()
            if timed_out.is_set():
                raise OSError("deadline")
        conn = http.client.HTTPConnection(host, port)
        conn.sock = sock
        conn.request("GET", path, headers={"Host": f"[{host}]" if ":" in host else host, "User-Agent": USER_AGENT,
                                           "Accept": "*/*", "Accept-Encoding": "identity", "Connection": "close"})
        reply = conn.getresponse()
        chunks, size = [], 0
        while chunk := reply.read(65536):
            size += len(chunk)
            if size > max_bytes:
                raise FetchError("De pagina is te groot om te lezen.")
            chunks.append(chunk)
        if timed_out.is_set():
            raise FetchError("De website reageert te langzaam.", retry=True)
        if reply.length:
            raise FetchError("De verbinding met de website is mislukt.", retry=True)
        headers = {k.lower(): v for k, v in reply.getheaders()}
        return Response(reply.status, url, headers, b"".join(chunks))
    except ssl.SSLCertVerificationError as exc:
        raise FetchError("Het beveiligingscertificaat van de website klopt niet.") from exc
    except (OSError, http.client.HTTPException) as exc:
        message = "De website reageert te langzaam." if timed_out.is_set() else "De verbinding met de website is mislukt."
        raise FetchError(message, retry=True) from exc
    finally:
        timer.cancel()
        sock.close()


def fetch(url: str, max_bytes=12_000_000, deadline=DEADLINE) -> Response:
    stop_at = time.monotonic() + deadline
    for _ in range(MAX_REDIRECTS + 1):
        reply = _get_once(url, max_bytes, stop_at)
        if reply.status in (301, 302, 303, 307, 308) and reply.headers.get("location"):
            url = urljoin(url, reply.headers["location"].strip()).split("#")[0]
            continue
        if reply.status == 429 or reply.status >= 500:
            raise FetchError(f"De website geeft tijdelijk een fout ({reply.status}).", retry=True, status=reply.status)
        return reply
    raise FetchError("De website verwijst te vaak door.")
