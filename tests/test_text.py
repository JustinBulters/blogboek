import pytest

from app.textutil import html_to_text, mask, quote_found, sanitize

BLOG = "We liepen door het bos.\nBij post 2 stond \u2018een grote tent\u2019 \u2013 met thee\u2026 en koekjes!"


@pytest.mark.parametrize("quote", ["We liepen door het bos", "BIJ POST 2 stond 'een grote tent'", "bos. Bij post 2", "tent' - met thee... en",
                                   "We liepen ... grote tent", '"We liepen door het bos."'])
def test_real_quotes_are_found(quote):
    assert quote_found(quote, BLOG)


@pytest.mark.parametrize("quote", ["", "...", "bos", "We renden door het bos", "grote tent ... We liepen", "We liepen door een bos", "a ... e", "   "])
def test_invented_or_empty_quotes_are_rejected(quote):
    assert not quote_found(quote, BLOG)


@pytest.mark.parametrize("html", [
    "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<a href='javascript:alert(1)'>x</a>", "<iframe src='https://x'></iframe>",
    "<svg onload=alert(1)>", "<form action='/logout'><button>x</button></form>", "<p style='position:fixed'>x</p>", "<img src='data:text/html,x'>",
    "<meta http-equiv=refresh content=0>", "<a href='java\nscript:alert(1)'>x</a>", "<math><mtext><style><img src=x onerror=alert(1)>", "<base href='//evil'>"])
def test_blog_html_is_harmless(html):
    clean = sanitize(html).lower()
    for bad in ("<script", "onerror=", "onload", "javascript:", "<iframe", "<form", "<svg", "style=", "data:", "<meta", "<base", "<style"):
        assert bad not in clean.replace("&lt;", "")


def test_text_skips_scripts_and_marks_images():
    assert html_to_text("<p>Hoi&nbsp;daar</p><script>var x=1</script><img src=a><p>Dag</p>") == "Hoi daar\n[afbeelding]\nDag"


@pytest.mark.parametrize("private", ["jan@example.nl", "jan (at) example.nl", "06-12345678", "06 12 34 56 78", "+31 6 12345678", "0031612345678", "010-1234567", "+31 (0)6 12345678"])
def test_contact_details_are_masked(private):
    masked = mask(f"Bel ons: {private} groet")
    assert private not in masked and "groet" in masked


@pytest.mark.parametrize("fine", ["We haalden 7 van de 10 vragen", "koppel 101 liep 12,5 km", "op 28-12-2026 om 14:10", "coördinaat 123456 456789"])
def test_ordinary_numbers_stay(fine):
    assert mask(fine) == fine
