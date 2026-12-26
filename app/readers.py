"""Read all posts of a public blog through its feed or public API. No JavaScript needed."""
import json
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from . import practice
from .safe_http import FetchError, fetch, split_url
from .settings import settings
from .textutil import html_to_text

MAX_POSTS = 300
_DATA_IMAGE = re.compile(r"data:image/[^\"'\s>]*+", re.I)


class Unreadable(Exception):
    """The blog exists or not, but cannot be read completely. Message is Dutch."""


class Incomplete(Unreadable):
    """The right platform was found, but reading everything is not possible."""


@dataclass
class Post:
    ext_id: str
    title: str
    html: str
    published: str = ""
    updated: str = ""
    link: str = ""
    kind: str = "bericht"


    def __post_init__(self):
        # Pasted images can be megabytes of base64 inside the HTML. They are never shown or judged.
        self.html = _DATA_IMAGE.sub("", self.html)


@dataclass
class Blog:
    platform: str
    posts: list = field(default_factory=list)


def normalise_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    scheme, host, _, _ = split_url(url)
    return f"{scheme}://{host}" + urlsplit(url).path.rstrip("/")


def _json(reply):
    try:
        return json.loads(reply.body)
    except ValueError:
        return None


def _limited(seconds=60, size=12_000_000):
    """fetch() for one feed: all pages together stay within one time and size limit."""
    until, left = time.monotonic() + seconds, size

    def get(url):
        nonlocal left
        if time.monotonic() > until:
            raise Incomplete("Het blog reageert te langzaam om helemaal te lezen. Upload een PDF.")
        reply = fetch(url)
        left -= len(reply.body)
        if left < 0:
            raise Incomplete("Het blog is te groot om te lezen. Upload een PDF.")
        return reply
    return get


def _blogger_feed(base, name):
    """All entries of one Blogger feed.

    Blogger returns at most 150 entries whatever max-results says, and its own 'next' link then
    skips posts. So advance by the number of entries that really arrived.
    """
    entries, start, total, get = [], 1, None, _limited()
    while total is None or len(entries) < total:
        reply = get(f"{base}/feeds/{name}/default?alt=json&max-results=150&start-index={start}")
        if reply.status in (401, 403):
            raise Unreadable("Het blog is niet openbaar. Vraag het koppel om het blog voor iedereen zichtbaar te maken.")
        if reply.status in (404, 410):
            raise Unreadable("Dit blog bestaat niet. Controleer het adres.")
        data = _json(reply)
        if reply.status != 200 or not isinstance(data, dict) or "feed" not in data:
            raise Unreadable("Het blog is niet openbaar of de blogfeed staat uit. "
                             "Vraag het koppel om dit te wijzigen, of upload een PDF.")
        feed = data["feed"]
        total = int(feed.get("openSearch$totalResults", {}).get("$t", 0))
        batch = feed.get("entry", [])
        if not batch:
            break
        entries += batch
        start += len(batch)
        if len(entries) > MAX_POSTS:
            raise Incomplete(f"Het blog heeft meer dan {MAX_POSTS} berichten. Controleer of dit het juiste blog is.")
    if total and len(entries) < total:
        raise Incomplete("Niet alle berichten konden worden gelezen. Probeer het opnieuw of upload een PDF.")
    return entries


def _blogger_posts(base, name, kind):
    posts = []
    for entry in _blogger_feed(base, name):
        if "content" not in entry and "summary" in entry:
            raise Incomplete("De blogfeed toont alleen samenvattingen. Vraag het koppel om bij Blogger onder "
                             "Instellingen > Sitefeed de blogfeed op Volledig te zetten, of upload een PDF.")
        link = next((l["href"] for l in entry.get("link", []) if l.get("rel") == "alternate"), "")
        posts.append(Post(entry["id"]["$t"], entry.get("title", {}).get("$t", ""), entry.get("content", {}).get("$t", ""),
                          entry.get("published", {}).get("$t", ""), entry.get("updated", {}).get("$t", ""), link, kind))
    return posts


def read_blogger(base) -> Blog:
    return Blog("Blogger", _blogger_posts(base, "posts", "bericht") + _blogger_posts(base, "pages", "pagina"))


def _wordpress(api, name, kind):
    posts, page, total, get = [], 1, None, _limited()
    while total is None or len(posts) < total:
        reply = get(f"{api}/{name}?per_page=100&page={page}&orderby=date&order=asc")
        if reply.status in (401, 403):
            raise Unreadable("Het blog is niet openbaar. Vraag het koppel om de site te publiceren.")
        data = _json(reply)
        if reply.status != 200 or not isinstance(data, list):
            raise Unreadable("Dit blog bestaat niet of is niet openbaar. Controleer het adres.")
        total = int(reply.headers.get("x-wp-total", len(posts) + len(data)))
        for item in data:
            if item.get("content", {}).get("protected"):
                raise Incomplete("Een bericht is beveiligd met een wachtwoord. Vraag het koppel om dat eraf te halen.")
            posts.append(Post(f"{kind}-{item['id']}", html_to_text(item.get("title", {}).get("rendered", "")),
                              item.get("content", {}).get("rendered", ""), _utc(item.get("date_gmt")),
                              _utc(item.get("modified_gmt")), item.get("link", ""), kind))
        if not data:
            break
        page += 1
        if len(posts) > MAX_POSTS:
            raise Incomplete(f"Het blog heeft meer dan {MAX_POSTS} berichten. Controleer of dit het juiste blog is.")
    if total and len(posts) < total:
        raise Incomplete("Niet alle berichten konden worden gelezen. Probeer het opnieuw of upload een PDF.")
    return posts


def _utc(stamp):
    return f"{stamp}Z" if stamp and not stamp.endswith("Z") else stamp or ""


def read_wordpress_com(host) -> Blog:
    api = f"https://public-api.wordpress.com/wp/v2/sites/{quote(host)}"
    return Blog("WordPress.com", _wordpress(api, "posts", "bericht") + _wordpress(api, "pages", "pagina"))


def read_blog(url: str) -> Blog:
    """Raises FetchError or Unreadable when the blog cannot be read completely."""
    scheme, host, _, _ = split_url(url)
    if host.endswith(practice.SUFFIX):
        if not settings.practice:
            raise Unreadable("Dit is een oefenadres. Het werkt alleen in de oefenmodus.")
        return practice.read(host, Blog, Post, FetchError, Unreadable)
    labels = host.split(".")
    if "blogspot" in labels[1:-1] or host.endswith(".blogspot.com"):
        return read_blogger(f"https://{host}")
    if host.endswith(".wordpress.com"):
        return read_wordpress_com(host)
    # Own domain: try the known platforms before giving up.
    base = f"{scheme}://{host}"
    for attempt in (lambda: read_blogger(base), lambda: read_wordpress_com(host),
                    lambda: Blog("WordPress", _wordpress(f"{base}/wp-json/wp/v2", "posts", "bericht")
                                 + _wordpress(f"{base}/wp-json/wp/v2", "pages", "pagina"))):
        try:
            blog = attempt()
        except Incomplete:
            raise
        except Unreadable:
            continue
        if blog.posts:
            return blog
    raise Unreadable("Dit platform kan de app niet lezen. Upload een PDF van het blog.")
