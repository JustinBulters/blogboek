"""Text handling: HTML to text, sanitising for display, masking and quote checks."""
import re
import unicodedata
from html import escape
from html.parser import HTMLParser

import nh3

_BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "blockquote",
          "section", "article", "figure", "figcaption", "hr", "pre", "dd", "dt"}
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "title"}
_TAGS = {"p", "div", "br", "span", "b", "strong", "i", "em", "u", "s", "a", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5",
         "h6", "blockquote", "table", "thead", "tbody", "tr", "td", "th", "img", "figure", "figcaption", "hr", "pre", "code",
         "sub", "sup", "dl", "dt", "dd"}
IMAGE_MARK = "[afbeelding]"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip, self.media = [], 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag == "img":
            self.parts.append(f" {IMAGE_MARK} ")
        elif tag in ("iframe", "video", "object", "embed"):
            self.media += 1
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag not in _SKIP:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def count_media(html: str) -> int:
    parser = _Text()
    parser.feed(html)
    return parser.media


def for_display(pages: list[str], budget=1_500_000) -> list[tuple[str, int]]:
    """Safe HTML and number of videos per post. One budget for all posts, so no blog can block the judging page."""
    result = []
    for html in pages:
        budget -= len(html)
        result.append((sanitize(html), count_media(html)) if budget >= 0 else (TOO_LONG, 0))
    return result


class _Photos(HTMLParser):
    def __init__(self, room):
        super().__init__(convert_charrefs=True)
        self.found, self.room = {}, room

    def handle_starttag(self, tag, attrs):
        if tag == "img" and len(self.found) < self.room:
            given = dict(attrs)
            if given.get("src"):
                self.found.setdefault(given["src"], given.get("alt") or "")


def photos(shown: str, room: int) -> list[dict]:
    """At most `room` different photos in HTML that already went through sanitize()."""
    if room <= 0 or "<img" not in shown:
        return []
    parser = _Photos(room)
    parser.feed(shown)
    return [{"src": src, "alt": alt} for src, alt in parser.found.items()]


def photo_addresses(html: str) -> set[str]:
    """Addresses of all photos, written the way sanitize() writes them."""
    return {_attribute("img", "src", photo["src"]) for photo in photos(html, 10_000)}


def text_length(text: str) -> int:
    return len(text.replace(IMAGE_MARK, "").strip())


def _attribute(tag, name, val):
    if tag == "img" and name == "src" and val.startswith("http://"):
        return "https://" + val[7:]
    return val


MAX_SHOWN = 200_000
TOO_LONG = "<p><b>Dit bericht is te lang om helemaal te tonen. Open het blog zelf voor de rest.</b></p>"


class _Tidy(HTMLParser):
    """Linear pass before nh3: only allowed tags, always closed, at most 50 deep, almost no attributes, limited length.

    Without it, 29 kB of unclosed <b> and <p> tags grows to 28 MB in nh3, and deep nesting takes minutes.
    nh3 also needs quadratic time for a long run of & signs.
    """
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.open, self.skip, self.room = [], [], "", MAX_SHOWN

    def _add(self, text):
        fits = self.room >= 0
        if fits:
            self.out.append(text)
            self.room -= len(text)
        return fits

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = tag
        if self.skip or tag not in _TAGS:
            return
        if tag in ("p", "li") and self.open[-1:] == [tag]:
            self.handle_endtag(tag)
        single = tag in ("br", "hr", "img")
        if not single and len(self.open) >= 50:
            return
        added = self._add(f"<{tag}" + "".join(f' {k}="{escape(v or "")}"' for k, v in attrs if k in ("href", "src", "alt") and len(v or "") <= 4000) + ">")
        if added and not single:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        elif tag in self.open:
            while (last := self.open.pop()) != tag:
                self.out.append(f"</{last}>")
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            fits = data[:max(0, self.room)]
            self._add(escape(fits, quote=False))
            if len(fits) < len(data):
                self.room = -1


def sanitize(html: str) -> str:
    """Safe HTML for judges: no scripts, styles, frames, forms or event handlers."""
    tidy = _Tidy()
    tidy.feed(html)
    tidy.close()
    html = "".join(tidy.out) + "".join(f"</{tag}>" for tag in reversed(tidy.open))
    html += TOO_LONG if tidy.room < 0 else ""
    return nh3.clean(html, tags=_TAGS, attributes={"a": {"href"}, "img": {"src", "alt"}}, url_schemes={"http", "https"},
                     attribute_filter=_attribute, link_rel="noopener noreferrer nofollow",
                     set_tag_attribute_values={"a": {"target": "_blank"},
                                               "img": {"loading": "lazy", "referrerpolicy": "no-referrer"}})


_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]++\s?(?:@|\(at\)|\[at\])\s?[\w-]++(?:\.[\w-]++)++", re.I)
_PHONE = re.compile(r"(?<![\d.,])\(?(?:(?:\+|00)[1-9]\d(?:[\s.\-/]?\(0\))?|0)(?:[\s.\-/()\u2010-\u2015]{0,3}\d){8,9}(?!\d)")


def mask(text: str) -> str:
    return _PHONE.sub("[telefoonnummer]", _EMAIL.sub("[e-mailadres]", text))


_TRANSLATE = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "`": "'", "\u00b4": "'",
                            "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u00ab": '"', "\u00bb": '"',
                            "\u2013": "-", "\u2014": "-", "\u2011": "-", "\u2026": "..."})


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text.translate(_TRANSLATE)).translate(_TRANSLATE).casefold()
    return re.sub(r"\s+", " ", text).strip()


def quote_found(quote: str, text: str) -> bool:
    """True if the quote literally occurs in the text, ignoring case, spacing and quote style.

    A quote shortened with '...' counts when its parts occur in the same order.
    """
    haystack, position = normalise(text), 0
    parts = [p.strip(" \"'") for p in normalise(quote).split("...")]
    parts = [p for p in parts if p]
    if not parts or max(len(p) for p in parts) < 4 or any(len(p) < 2 for p in parts):
        return False
    for part in parts:
        found = haystack.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    return True


def line_set(text: str) -> set[str]:
    return {normalise(line) for line in text.split("\n")}


def added_lines(seen: set[str], new: str) -> str:
    """Lines that are in the new text but not in `seen` (from line_set)."""
    return "\n".join(line for line in new.split("\n") if normalise(line) not in seen)


def sentence_set(text: str) -> set[str]:
    return {normalise(part) for part in re.split(r"[\n.!?]+", text.replace(IMAGE_MARK, "\n"))} - {""}


def is_repeat(seen: set[str], new: str) -> bool:
    """True when more than half of a text of some length, sentence by sentence, is in `seen` (from sentence_set)."""
    parts = [normalise(part) for part in re.split(r"[\n.!?]+", new.replace(IMAGE_MARK, "\n"))]
    repeated = sum(len(part) for part in parts if part in seen)
    return repeated > 100 and repeated * 2 > sum(map(len, parts))
