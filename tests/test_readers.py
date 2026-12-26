import json
from urllib.parse import parse_qs, urlsplit

import pytest

from app import readers
from app.readers import Unreadable, normalise_url, read_blog
from app.safe_http import FetchError, Response


def entry(n, **more):
    return {"id": {"$t": f"post-{n}"}, "title": {"$t": f"Bericht {n}"}, "content": {"$t": f"<p>Tekst {n}</p>"}, "published": {"$t": "2026-12-28T10:00:00+01:00"},
            "updated": {"$t": "2026-12-28T10:00:00+01:00"}, "link": [{"rel": "alternate", "href": f"https://x.blogspot.com/{n}"}], **more}


def blogger(monkeypatch, posts, pages=(), page_size=150, status=200):
    def fetch(url, **_):
        parts = urlsplit(url)
        items = posts if "/posts/" in parts.path else list(pages)
        start = int(parse_qs(parts.query)["start-index"][0]) - 1
        body = {"feed": {"openSearch$totalResults": {"$t": str(len(items))}, "entry": items[start:start + page_size]}}
        return Response(status, url, {}, json.dumps(body).encode())
    monkeypatch.setattr(readers, "fetch", fetch)


def test_blogger_reads_every_page_and_separate_pages(monkeypatch):
    blogger(monkeypatch, [entry(n) for n in range(290)], [entry("over")])
    blog = read_blog("https://wh26-j101.blogspot.com")
    assert len(blog.posts) == 291 and len({p.ext_id for p in blog.posts}) == 291
    assert blog.posts[-1].kind == "pagina" and blog.platform == "Blogger"


def test_country_domains_are_blogger_too(monkeypatch):
    blogger(monkeypatch, [entry(1)])
    assert read_blog("https://wh26-j101.blogspot.nl").platform == "Blogger"


@pytest.mark.parametrize("status,text", [(403, "niet openbaar"), (404, "bestaat niet")])
def test_private_or_missing_blog_gives_a_clear_reason(monkeypatch, status, text):
    blogger(monkeypatch, [], status=status)
    with pytest.raises(Unreadable, match=text):
        read_blog("https://wh26-j101.blogspot.com")


def test_excerpts_are_not_silently_scored(monkeypatch):
    short = entry(1, summary={"$t": "Kort"})
    del short["content"]
    blogger(monkeypatch, [short])
    with pytest.raises(Unreadable, match="samenvattingen"):
        read_blog("https://wh26-j101.blogspot.com")


def test_incomplete_feed_is_not_silently_scored(monkeypatch):
    def fetch(url, **_):
        items = [entry(1)] if url.endswith("start-index=1") else []
        return Response(200, url, {}, json.dumps({"feed": {"openSearch$totalResults": {"$t": "5"}, "entry": items}}).encode())
    monkeypatch.setattr(readers, "fetch", fetch)
    with pytest.raises(Unreadable, match="Niet alle berichten"):
        read_blog("https://wh26-j101.blogspot.com")


def test_wordpress(monkeypatch):
    def fetch(url, **_):
        assert url.startswith("https://public-api.wordpress.com/wp/v2/sites/hike.wordpress.com/")
        items = [] if "/pages" in url else [{"id": 1, "title": {"rendered": "A &amp; B"}, "content": {"rendered": "<p>Hoi</p>", "protected": False},
                                            "date_gmt": "2026-12-28T10:00:00", "modified_gmt": "2026-12-28T10:00:00", "link": "https://x"}]
        return Response(200, url, {"x-wp-total": str(len(items))}, json.dumps(items).encode())
    monkeypatch.setattr(readers, "fetch", fetch)
    [post] = read_blog("https://hike.wordpress.com").posts
    assert post.title == "A & B" and post.published == "2026-12-28T10:00:00Z"


def test_addresses_are_cleaned_up():
    assert normalise_url(" WH26-J101.blogspot.com/ ") == "https://wh26-j101.blogspot.com"
    with pytest.raises(FetchError):
        normalise_url("ftp://x.nl")


def test_own_domain_keeps_the_real_reason(monkeypatch):
    blogger(monkeypatch, [entry(n) for n in range(400)])
    with pytest.raises(Unreadable, match="meer dan 300"):
        read_blog("https://eigen-domein.nl")
