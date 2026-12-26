"""Text handling: HTML to text, sanitising for display, masking and quote checks."""
import re
import unicodedata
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


def text_length(text: str) -> int:
    return len(text.replace(IMAGE_MARK, "").strip())


def _attribute(tag, name, val):
    if tag == "img" and name == "src" and val.startswith("http://"):
        return "https://" + val[7:]
    return val


def sanitize(html: str) -> str:
    """Safe HTML for judges: no scripts, styles, frames, forms or event handlers."""
    return nh3.clean(html, tags=_TAGS, attributes={"a": {"href"}, "img": {"src", "alt"}}, url_schemes={"http", "https"},
                     attribute_filter=_attribute, link_rel="noopener noreferrer nofollow",
                     set_tag_attribute_values={"a": {"target": "_blank"},
                                               "img": {"loading": "lazy", "referrerpolicy": "no-referrer"}})


_EMAIL = re.compile(r"[\w.+-]+\s?(?:@|\(at\)|\[at\])\s?[\w-]+(?:\.[\w-]+)+", re.I)
_PHONE = re.compile(r"(?<![\d.,])(?:(?:\+|00)[1-9]\d(?:[\s.\-/]?\(0\))?|0)(?:[\s.\-/]?\d){8,9}(?!\d)")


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


def added_lines(old: str, new: str) -> str:
    """Lines that are in the new text but were not in the old text."""
    seen = {normalise(line) for line in old.split("\n")}
    return "\n".join(line for line in new.split("\n") if normalise(line) not in seen)
