"""The light and dark theme, and the pages people see when something is not found."""
import re
from pathlib import Path

import pytest

from conftest import make_pair

STATIC = Path(__file__).parent.parent / "app" / "static"
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
START, DARK, END = CSS.index(":root {"), CSS.index(":root[data-thema=donker] {"), CSS.index("*, ::before")


def colours(text):
    return dict(re.findall(r"--([\w-]+): (#[0-9a-f]{3,6})\b", text))


LIGHT = colours(CSS[START:DARK])
THEMES = {"light": LIGHT, "dark": colours(CSS[DARK:END])}


# ---------------------------------------------------------------- not found

@pytest.mark.parametrize("path,message", [
    ("/bestaat-niet", "Deze pagina bestaat niet"), ("/static/bestaat-niet.css", "Deze pagina bestaat niet"),
    ("/beoordelen/999/1", "Koppel 999 staat niet in de lijst"), ("/pdf/999", "Deze PDF bestaat niet meer"),
    ("/admin/backup/x.zip", "Deze back-up bestaat niet")])
def test_404_shows_the_error_and_a_way_back(browser, path, message):
    reply = browser("admin").get(path)
    assert reply.status_code == 404
    assert "Fout 404" in reply.text and f"<h1>{message}</h1>" in reply.text
    assert '<a class="button primary" href="/">Naar het overzicht</a>' in reply.text


def test_404_without_login(browser):
    reply = browser().get("/bestaat-niet")
    assert reply.status_code == 404 and "Fout 404" in reply.text
    assert '<a class="button primary" href="/">Naar inloggen</a>' in reply.text and "Uitloggen" not in reply.text


def test_404_does_not_repeat_the_address(browser):
    assert "gemeen" not in browser("anna").get("/<b>gemeen</b>").text


def test_404_for_a_script_stays_json(browser):
    make_pair()
    reply = browser("anna").get("/beoordelen/999/1", headers={"accept": "application/json"})
    assert reply.status_code == 404 and reply.json() == {"message": "Koppel 999 staat niet in de lijst."}


def test_other_errors_keep_their_message_and_get_the_button(browser):
    reply = browser("anna").get("/admin")
    assert reply.status_code == 403 and "Fout 403" in reply.text and "<p>Alleen een beheerder mag dit.</p>" in reply.text
    assert "Naar het overzicht" in reply.text and "post-done" not in reply.text  # the drawing is for a 404 only


# ---------------------------------------------------------------- theme

def test_every_page_has_the_button_and_sets_the_theme_before_it_draws(browser):
    anna = browser("anna")
    for reply in (browser().get("/login"), anna.get("/"), anna.get("/uitslag"), anna.get("/bestaat-niet")):
        assert reply.text.count("data-thema-knop") == 1
        assert reply.text.count('<svg class="moon"') == reply.text.count('<svg class="sun"') == 1
        head = reply.text.split("</head>")[0]
        assert '<script src="/static/thema.js"></script>' in head  # no defer, or a dark page flashes white
    assert anna.get("/static/thema.js").status_code == 200


def test_the_button_shows_one_icon_and_has_a_name():
    """The moon in the light theme, the sun in the dark one. An icon says nothing to a screen reader, so the name stays."""
    assert ":root[data-thema=donker] .moon, :root[data-thema=licht] .sun { display: none; }" in CSS
    script = (STATIC / "thema.js").read_text(encoding="utf-8")
    assert '=== "donker" ? "Lichte weergave" : "Donkere weergave"' in script and 'setAttribute("aria-label", name)' in script


def test_dark_changes_every_colour_and_print_stays_light():
    same_in_both = {"gevaar", "gevaar-diep"}  # red with white text on it
    assert set(LIGHT) == set(THEMES["dark"])
    assert {name for name in LIGHT if LIGHT[name] == THEMES["dark"][name]} == same_in_both
    assert CSS[:DARK].rstrip().endswith("@media screen {")


def test_no_fixed_colours_outside_the_themes():
    """A fixed colour looks fine in one theme and is unreadable in the other."""
    fixed = set(re.findall(r"#[0-9a-fA-F]{3,6}\b", re.sub(r"url\([^)]*\)", "", CSS[END:])))
    assert fixed <= {"#fff", "#e0b252", "#c98a1b"}  # white on a filled area, and two accent lines that work on both


def contrast(one, two):
    def light(colour):
        digits = colour[1:] if len(colour) == 7 else "".join(c * 2 for c in colour[1:])
        parts = [int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = (p / 12.92 if p <= .03928 else ((p + .055) / 1.055) ** 2.4 for p in parts)
        return .2126 * r + .7152 * g + .0722 * b
    low, high = sorted((light(one), light(two)))
    return (high + .05) / (low + .05)


@pytest.mark.parametrize("theme", THEMES)
def test_text_is_readable(theme):
    c = {**THEMES[theme], "wit": "#fff"}
    pairs = [(text, back) for text in ("inkt", "zacht", "bos", "water", "heide", "amber", "steen") for back in ("kaart", "papier")]
    pairs += [("inkt", back) for back in ("goed-vlak", "fout-vlak", "let-vlak", "aan", "gekozen", "code", "citaat", "citaat-aan", "markeer")]
    pairs += [("wit", back) for back in ("kop", "vlak", "vlak-diep", "gevaar", "gevaar-diep")]
    pairs += [("zacht", "gekozen"), ("bos", "aan"), ("water", "let-vlak"), ("water", "fout-vlak"), ("fout-inkt", "fout-vlak"),
              ("let-inkt", "let-vlak"), ("heide-inkt", "heide-vlak"), ("oefen-inkt", "oefen")]
    assert [f"{text} on {back}: {contrast(c[text], c[back]):.2f}" for text, back in pairs if contrast(c[text], c[back]) < 4.5] == []
