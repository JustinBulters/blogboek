"""Which text counts for which day. The date decides, and a post of day 1 that changed on day 2 is compared with day 1."""
import json
from datetime import timezone

import pytest

from app import ai, days, db, infocheck, jobs, judging, practice, scoring, snapshots
from app.readers import Blog, Post
from conftest import make_pair, payload, work

URL = "https://koppel-101.oefen.invalid"
WORDS = {"a": "Wij liepen langs de beek en zagen een ree staan. ", "b": "Bij het kampvuur aten we soep en zongen we liedjes. ",
         "c": "In de ochtend pakten we de tent weer in en gingen we op pad. ", "extra": "Daarna kwamen we bij de molen, met een lastige puzzel. "}


def post(key, placed, updated="", extra="", title=None, photo=""):
    more = f"<p>{WORDS['extra'] * 5}</p>" if extra else ""
    return Post(key, key if title is None else title, f"<p>{WORDS.get(key, key + ' vertelt iets. ') * 6}</p>{more}{photo}", placed, updated or placed)


A, B = post("a", "2026-12-28T15:00:00+01:00"), post("b", "2026-12-28T21:00:00+01:00")
C = post("c", "2026-12-29T11:00:00+01:00")


@pytest.fixture
def read(monkeypatch):
    """Read a blog for a day at a moment in Dutch time, as the job does."""
    pair = make_pair(blog=False, url=URL)

    def at(moment, day, *posts, url=URL):
        monkeypatch.setattr(db, "now", lambda: days.local(f"2026-12-{moment}").astimezone(timezone.utc).isoformat(timespec="seconds"))
        snapshots.store(pair, day, Blog("Test", list(posts)), url, "test")
        return states(day)
    return at


def states(day):
    return {p["ext_id"]: p["state"] for p in db.rows("SELECT p.* FROM snapshot_posts p JOIN pair_days d ON d.snapshot_id=p.snapshot_id WHERE d.day=? ORDER BY ord", day)}


def shown(day):
    return judging.overview(day)[0]


def flags(day):
    return set(shown(day)["flags"]) & {"dag1_gemist", "dag2_opnieuw", "gemengd", "weg", "datum", "over_dag1"}


def notes(day):
    return " ".join(note["text"] for note in infocheck.notes(shown(day)))


def confirm(day, user):
    judging.claim(101, day, user)
    judging.save(101, day, user, payload(101, day), confirm=True)


# ---------------------------------------------------------------- the date decides

def test_a_post_of_the_evening_belongs_to_day_one(read):
    read("28T16:00", 1, A)
    assert read("29T12:00", 2, A, B, C) == {"a": "same", "b": "same", "c": "new"}
    assert flags(1) == flags(2) == {"dag1_gemist"}
    assert "“b” (geplaatst op 28-12 om 21:00)" in notes(1) and "Lees het blog opnieuw." in notes(1)
    assert "Het telt voor dag 1 en niet voor dag 2" in notes(2)
    assert read("29T12:05", 1, A, B, C) == {"a": "new", "b": "new", "c": "same"}
    assert flags(1) == flags(2) == set() and notes(1) == notes(2) == ""


@pytest.mark.parametrize("placed,day", [
    ("2026-12-20T12:00:00+01:00", 1),          # an introduction from before the event
    ("2026-12-29T01:00:00+01:00", 1),          # after midnight, before the start of day 2
    ("2026-12-29T05:59:59+01:00", 1),
    ("2026-12-29T06:00:00+01:00", 2),
    ("2026-12-28T20:59:00-08:00", 1),          # 05:59 in the Netherlands, on a blog with Californian time
    ("2026-12-28T23:00:00-08:00", 2),          # 08:00 in the Netherlands
    ("2026-12-29T05:00:00Z", 2),               # WordPress gives UTC
])
def test_the_border_is_dutch_time(read, placed, day):
    read("28T16:00", 1, A)
    assert read("29T12:00", 2, A, post("x", placed))["x"] == ("new" if day == 2 else "same")
    assert read("29T12:00", 1, A, post("x", placed))["x"] == ("same" if day == 2 else "new")


def test_reading_for_day_two_on_the_first_day_finds_nothing(read):
    read("28T16:00", 1, A)
    assert set(read("28T22:00", 2, A, B).values()) == {"same"}


def test_a_post_that_gets_a_new_date_does_not_count_twice(read):
    read("28T16:00", 1, A)
    moved = post("a", "2026-12-29T10:00:00+01:00", extra=True)
    assert read("29T12:00", 2, moved) == {"a": "changed"}
    assert "kampvuur" not in db.value("SELECT score_text FROM snapshot_posts WHERE state='changed'") and "ree" not in db.value("SELECT score_text FROM snapshot_posts WHERE state='changed'")


def test_an_empty_post_is_not_worth_a_warning(read):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, Post("leeg", "Concept", "<p> </p>", "2026-12-28T21:00:00+01:00"), C)
    assert flags(1) == flags(2) == set()


# ---------------------------------------------------------------- posts that were changed

def test_text_added_on_day_two_counts_for_day_two(read):
    read("28T16:00", 1, A)
    assert read("29T12:00", 2, post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True)) == {"a": "changed"}
    assert db.value("SELECT score_text FROM snapshot_posts WHERE state='changed'").startswith("Daarna kwamen we bij de molen")
    assert flags(1) == flags(2) == set()


@pytest.mark.parametrize("later", [{"extra": True}, {"photo": "<img src='https://x.nl/nieuw.jpg'>"}])
def test_a_post_extended_in_the_evening_belongs_to_day_one(read, later):
    read("28T16:00", 1, A)
    longer = post("a", A.published, "2026-12-28T21:30:00+01:00", **later)
    assert read("29T12:00", 2, longer, C) == {"a": "same", "c": "new"}
    assert flags(1) == flags(2) == {"dag1_gemist"} and "“a” (aangevuld op 28-12 om 21:30)" in notes(1)
    assert days.photos_added(db.row("SELECT * FROM snapshots WHERE day=2")) == {}
    read("29T12:05", 1, longer, C)
    assert flags(1) == flags(2) == set()


def test_a_small_correction_in_the_evening_gives_no_warning(read):
    longer = post("a", A.published, extra=True)
    read("28T16:00", 1, longer)
    read("29T12:00", 2, post("a", A.published, "2026-12-28T21:30:00+01:00"), C)  # only removed a part
    assert flags(1) == flags(2) == set()


def test_a_missed_post_that_was_also_changed_on_day_two_says_so(read):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("b", B.published, "2026-12-29T10:00:00+01:00", extra=True))
    assert "Op dag 2 is nog gewijzigd: “b”. Daar kan dus ook tekst van dag 2 in staan." in notes(1) and flags(1) == {"dag1_gemist"}


def test_reading_day_one_again_later_does_not_take_text_from_day_two(read):
    read("28T16:00", 1, A)
    changed = post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True)
    assert read("29T12:00", 1, changed, B, C) == {"a": "new", "b": "new", "c": "same"}
    assert not db.value("SELECT COUNT(*) FROM snapshot_posts p JOIN pair_days d ON d.snapshot_id=p.snapshot_id WHERE d.day=1 AND p.text LIKE '%molen%'")
    assert "Voor dag 1 telt de versie van daarvoor" in shown(1)["message"]
    assert read("29T12:05", 2, changed, B, C) == {"a": "changed", "b": "same", "c": "new"}
    assert flags(1) == flags(2) == set()


def test_reading_day_one_again_when_only_day_two_changed(read):
    read("28T16:00", 1, A)
    read("29T12:00", 1, post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True))
    assert db.value("SELECT COUNT(*) FROM snapshots") == 1 and "Voor dag 1 telt de versie van daarvoor" in shown(1)["message"]


def test_a_correction_before_day_two_starts_counts_for_day_one(read):
    read("28T16:00", 1, A)
    read("29T05:30", 1, post("a", A.published, "2026-12-29T05:00:00+01:00", extra=True))
    assert db.value("SELECT COUNT(*) FROM snapshot_posts p JOIN pair_days d ON d.snapshot_id=p.snapshot_id WHERE d.day=1 AND p.text LIKE '%molen%'") == 1


def test_a_version_of_another_blog_is_not_used(read):
    read("28T16:00", 1, A, url="https://verkeerd.oefen.invalid")
    read("29T12:00", 1, post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True))
    assert "molen" in db.value("SELECT text FROM snapshot_posts ORDER BY id DESC LIMIT 1")


# ---------------------------------------------------------------- longer sequences: nothing may vanish, nothing may count twice

EVENING, MOLEN = "Bij de bakker kregen we warme broodjes van de baas. ", WORDS["extra"][:20]


def evening(updated="2026-12-28T21:30:00+01:00", day_two=False):
    """Post a, extended in the evening, and later perhaps on day 2 as well."""
    return Post("a", "a", A.html + f"<p>{EVENING * 5}</p>" + (f"<p>{WORDS['extra'] * 5}</p>" if day_two else ""), A.published, updated)


def counts(day, words):
    return any(words in p["score_text"] for p in db.rows("SELECT p.score_text FROM snapshot_posts p JOIN pair_days d ON d.snapshot_id=p.snapshot_id WHERE d.day=?", day))


def test_the_advice_works_when_the_pair_edits_again_in_between(read):
    read("28T16:00", 1, A)
    read("29T09:00", 2, evening(), C)
    assert flags(1) == flags(2) == {"dag1_gemist"}
    read("29T12:00", 1, evening("2026-12-29T11:00:00+01:00", day_two=True), C)
    assert counts(1, EVENING.strip()) and not counts(1, MOLEN) and flags(1) == flags(2) == set()
    read("29T12:05", 2, evening("2026-12-29T11:00:00+01:00", day_two=True), C)
    assert counts(2, MOLEN) and not counts(2, EVENING.strip()) and flags(1) == flags(2) == set()


def test_reading_only_day_two_again_keeps_the_evening_with_day_one(read):
    read("28T16:00", 1, A)
    read("29T09:00", 2, evening(), C)
    read("29T11:30", 2, evening("2026-12-29T11:00:00+01:00", day_two=True), C)
    assert counts(2, MOLEN) and not counts(2, EVENING.strip()) and flags(1) == flags(2) == {"dag1_gemist"}
    read("29T12:00", 1, evening("2026-12-29T11:00:00+01:00", day_two=True), C)
    assert counts(1, EVENING.strip()) and not counts(1, MOLEN) and flags(1) == flags(2) == set()


def test_day_one_does_not_get_worse_by_reading_it_again(read):
    read("28T16:00", 1, A)
    read("29T09:00", 1, evening(), C)
    read("29T12:00", 1, evening("2026-12-29T11:00:00+01:00", day_two=True), C)
    assert counts(1, EVENING.strip()) and not counts(1, MOLEN)


def test_a_first_reading_after_day_two_started_is_the_version_to_keep(read):
    read("29T07:00", 1, A)
    longer = post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True)
    read("29T12:00", 1, longer, C)
    read("29T12:05", 2, longer, C)
    assert not counts(1, MOLEN) and counts(2, MOLEN) and flags(1) == flags(2) == set()


def test_an_evening_post_that_grows_on_day_two(read):
    read("28T16:00", 1, A)
    read("29T09:00", 2, A, B)
    longer = post("b", B.published, "2026-12-29T10:00:00+01:00", extra=True)
    assert read("29T12:00", 2, A, longer) == {"a": "same", "b": "changed"}
    assert counts(2, MOLEN) and not counts(2, "kampvuur") and flags(1) == {"dag1_gemist"} and "nog gewijzigd" not in notes(1)
    read("29T12:05", 1, A, longer)
    assert counts(1, "kampvuur") and not counts(1, MOLEN) and flags(1) == flags(2) == set()


def test_an_evening_post_that_is_published_again_with_a_new_date(read):
    read("28T16:00", 1, A)
    read("29T09:00", 2, A, B)
    again = post("b", "2026-12-29T10:00:00+01:00")
    assert read("29T12:00", 2, A, again) == {"a": "same", "b": "same"} and flags(1) == {"dag1_gemist"}
    read("29T12:05", 1, A, again)
    assert counts(1, "kampvuur") and flags(1) == flags(2) == set()


@pytest.mark.parametrize("first", [True, False])
def test_text_of_two_days_that_cannot_be_split_keeps_its_warning(read, first):
    longer = post("b", B.published, "2026-12-29T10:00:00+01:00", extra=True)
    if first:
        read("28T16:00", 1, A)
        read("29T11:00", 2, A, longer, C)
        assert flags(1) == {"dag1_gemist"} and "tekst van dag 2 in staan" in notes(1)
    read("29T12:00", 1, A, longer, C)
    read("29T12:05", 2, A, longer, C)
    assert counts(1, "kampvuur") and counts(1, MOLEN) and not counts(2, MOLEN)
    assert flags(1) == flags(2) == {"gemengd"} and "Van dag 1, maar op dag 2 nog gewijzigd: “b” (29-12 om 10:00)" in notes(1)
    assert "Ga naar dag 1" not in notes(1) and infocheck.notes(shown(2))[0]["other"]


def test_day_two_asks_for_a_new_reading_when_day_one_changes_the_split(read, people):
    longer = post("a", A.published, "2026-12-29T09:00:00+01:00", extra=True)
    snapshots.store(shown(1)["id"], 1, Blog("PDF", [Post("pdf-1", "PDF", A.html)]), "", "test", "pdf")
    read("29T10:00", 2, longer, B, C)
    assert flags(2) == set()
    confirm(2, people["anna"])
    read("29T12:00", 1, longer, B, C)
    assert "dag2_opnieuw" in flags(2) and "dag2_opnieuw" not in flags(1) and "Heropen de beoordeling en lees het blog dan opnieuw." in notes(2)
    [p] = infocheck.add(judging.overview(2), 2)
    assert p["info"]["result"] == "kijken" and "dag 2 opnieuw lezen" in p["info"]["todo"]
    judging.reopen(101, 2, {**people["anna"], "role": "admin"}, "dag 1 is gewijzigd")
    read("29T12:10", 2, longer, B, C)
    assert "dag2_opnieuw" not in flags(2)


@pytest.mark.parametrize("between", [True, False])
def test_a_post_that_is_gone_when_day_one_is_read_again(read, between):
    db.set_setting("ai_aan", "1")  # without the AI there is no Infocheck before a judge starts
    read("28T16:00", 1, A, B)
    if between:
        read("29T12:00", 2, A, C)
        assert flags(1) == flags(2) == set()
    read("29T12:05", 1, A, C)
    assert flags(1) == {"weg"} and "voor dag 1 niet meer: “b”. De app telt het niet mee." in notes(1)
    [p] = infocheck.add(judging.overview(1), 1)
    assert "bericht van dag 1 is weg" in p["info"]["todo"]
    if between:
        assert "weg" not in flags(2) and "“b”" not in notes(2)
    read("29T12:10", 1, A, B, C)
    assert "weg" not in flags(1) and counts(1, "kampvuur")


def test_a_post_of_day_one_that_is_scheduled_for_day_two(read):
    """Changed before the start of day 2, but it only comes on the blog after it."""
    read("28T16:00", 1, A)
    planned = post("a", "2026-12-29T08:30:00+01:00", "2026-12-29T03:00:00+01:00", extra=True, photo="<img src='https://x.nl/nieuw.jpg'>")
    assert read("29T12:00", 2, planned, C) == {"a": "changed", "c": "new"} and counts(2, MOLEN)
    assert days.photos_added(db.row("SELECT * FROM snapshots WHERE day=2")) == {"a": {"https://x.nl/nieuw.jpg"}}
    read("29T12:05", 1, planned, C)
    assert counts(1, "ree staan") and not counts(1, MOLEN) and flags(1) == flags(2) == set()


def start_of_day_two(moment):
    text = db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1")
    old = next(line for line in text.splitlines() if line.startswith("dag2_vanaf"))
    scoring.save_version(text.replace(old, f'dag2_vanaf: "{moment}"'), scoring.active().prompt, "admin", "")


def test_a_later_start_of_day_two_when_day_one_is_confirmed(read, people):
    early = post("b", "2026-12-29T07:00:00+01:00")
    read("29T07:30", 1, A, early)
    confirm(1, people["anna"])
    start_of_day_two("2026-12-29T08:00")
    assert read("29T12:00", 2, A, early, C)["b"] == "same"
    assert flags(1) == flags(2) == {"dag1_gemist"}


def test_many_posts_give_one_short_explanation(read):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, *(post(f"p{n}", f"2026-12-28T21:0{n}:00+01:00") for n in range(8)), C)
    [note] = infocheck.notes(shown(1))
    assert "“p4” (geplaatst op 28-12 om 21:04) en nog 3. Nog niemand" in note["text"] and "p5" not in note["text"]


def test_a_new_start_of_day_two_counts_when_the_blog_is_read_again(read):
    start_of_day_two("2025-12-29T06:00")
    assert read("28T16:00", 1, A) == {"a": "same"}
    start_of_day_two("2026-12-29T06:00")
    assert read("28T16:05", 1, A) == {"a": "new"}
    assert db.value("SELECT COUNT(*) FROM snapshots") == 2
    read("28T16:10", 1, A)
    assert db.value("SELECT COUNT(*) FROM snapshots") == 2


def test_an_evening_post_with_only_a_video(read):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, Post("v", "Filmpje", "<iframe src='https://www.youtube.com/embed/x'></iframe>", B.published, B.published), C)
    assert flags(1) == {"dag1_gemist"} and "“Filmpje”" in notes(1)


def test_http_and_https_are_the_same_blog(read):
    read("28T16:00", 1, A, url="http://koppel-101.oefen.invalid/")
    read("29T12:00", 1, post("a", A.published, "2026-12-29T11:00:00+01:00", extra=True), C)
    assert not counts(1, MOLEN)


# ---------------------------------------------------------------- dates that cannot be right

def test_a_date_from_before_a_reading_that_did_not_have_the_post(read):
    read("28T16:00", 1, A)
    back = post("x", "2026-12-28T15:20:00+01:00")
    assert read("29T12:00", 2, A, back, C) == {"a": "same", "x": "same", "c": "new"}
    assert flags(1) == flags(2) == {"datum", "dag1_gemist"}
    for day, advice in ((1, "Lees het blog opnieuw."), (2, "Lees het blog van dag 1 opnieuw.")):
        assert "De datum klopt misschien niet: “x” (28-12 om 15:20)." in notes(day) and f"nog niemand heeft het daar beoordeeld. Hoort het bij dag 1? {advice}" in notes(day)
    read("29T12:05", 1, A, back, C)  # it counts for day 1 now, and the warning stays
    assert flags(1) == flags(2) == {"datum"} and "De app telt het voor dag 1." in notes(1)


@pytest.mark.parametrize("placed", ["2026-12-28T15:50:00+01:00", "2026-12-28T16:10:00+01:00"])
def test_a_feed_that_is_a_little_late_is_no_reason_for_doubt(read, placed):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("x", placed), C)
    assert flags(1) == {"dag1_gemist"}


def test_a_date_from_before_a_reading_on_day_two(read):
    read("28T16:00", 1, A)
    read("29T10:00", 2, A, C)
    read("29T14:00", 2, A, post("x", "2026-12-28T23:00:00+01:00"), C)
    assert flags(1) == flags(2) == {"datum", "dag1_gemist"} and "Nadat het blog" not in notes(1)


@pytest.mark.parametrize("later", ["2026-12-29T12:30:00+01:00", ""])
def test_a_doubtful_date_that_is_changed_again(read, browser, later):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("x", "2026-12-28T15:20:00+01:00"), C)
    read("29T13:00", 2, A, post("x", later, "2026-12-29T12:30:00+01:00"), C)
    assert "datum" not in flags(2) and browser("anna").get("/beoordelen/101/2").status_code == 200


def test_a_doubtful_date_never_hides_that_nobody_judged_the_post(read, people):
    read("28T16:00", 1, A)
    confirm(1, people["anna"])
    read("29T12:00", 2, A, post("x", "2026-12-28T15:20:00+01:00"), C)
    [p] = infocheck.add(judging.overview(1), 1)
    assert p["info"]["result"] == "kijken" and "Heropen de beoordeling en lees het blog dan opnieuw." in notes(1)


def test_no_doubt_about_a_post_that_was_there_before_day_two(read):
    read("28T14:00", 1, A)
    read("28T16:00", 1, A)
    back = post("x", "2026-12-28T13:00:00+01:00")
    read("28T18:00", 1, A, back)
    read("29T12:00", 2, A, back, C)
    assert flags(1) == flags(2) == set()


def test_a_wrong_address_at_first_gives_no_doubt_about_dates(read):
    read("28T16:00", 1, A, url="https://verkeerd.oefen.invalid")
    read("29T12:00", 2, post("x", "2026-12-28T15:00:00+01:00"), C)
    assert flags(1) == {"dag1_gemist"}


# ---------------------------------------------------------------- pdf: no dates, only the comparison

def test_a_pdf_for_day_one_is_compared_as_before(read, monkeypatch):
    pair = db.value("SELECT id FROM pairs")
    snapshots.store(pair, 1, Blog("PDF", [Post("pdf-1", "PDF", A.html)]), "", "test", "pdf")
    assert read("29T12:00", 2, A, B, C) == {"a": "same", "b": "new", "c": "new"}
    assert flags(1) == flags(2) == set()


# ---------------------------------------------------------------- what the judge sees

def test_a_confirmed_day_one_stays_as_it_is_and_asks_for_a_look(read, people, browser):
    read("28T16:00", 1, A)
    confirm(1, people["anna"])
    before = (shown(1)["points"], shown(1)["snapshot_id"])
    read("29T12:00", 2, A, B, C)
    assert not jobs.add_snapshot(shown(1)["id"], 1, "test")
    assert (shown(1)["points"], shown(1)["snapshot_id"], shown(1)["status"]) == (*before, "bevestigd")
    [p] = infocheck.add(judging.overview(1), 1)
    assert p["info"]["result"] == "kijken" and "later bericht van dag 1" in p["info"]["todo"]
    anna = browser("anna")
    page = anna.get("/beoordelen/101/1").text
    assert "Heropen de beoordeling en lees het blog dan opnieuw." in page and "Ga naar dag 1" not in page
    page = anna.get("/beoordelen/101/2").text
    assert '<a href="/beoordelen/101/1">Ga naar dag 1</a>' in page and "dag 1, nog niet beoordeeld" in page
    assert "Later bericht van dag 1" in anna.get("/?dag=1").text
    anna.submit("/heropenen/101/1", reason="later bericht")
    read("29T12:10", 1, A, B, C)
    confirm(1, people["anna"])
    assert flags(1) == flags(2) == set() and shown(1)["status"] == "bevestigd"


def test_a_title_from_a_blog_stays_text(read, browser):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("b", B.published, title="<script>alert(1)</script>"), post("x", "2026-12-28T15:00:00+01:00", title="<img src=x>"), post("y", B.published, title=" "))
    page = browser("anna").get("/beoordelen/101/2").text
    assert "<script>alert" not in page and "<img src=x>" not in page and "een bericht zonder titel (geplaatst op 28-12" in page


# ---------------------------------------------------------------- the AI

@pytest.fixture
def steady(monkeypatch):
    db.set_setting("ai_aan", "1")
    monkeypatch.setattr(practice, "_rng", lambda *parts: type("Steady", (), {"random": lambda s: 0.5, "uniform": lambda s, a, b: a, "choice": lambda s, o: o[0]})())


def test_the_ai_gets_dutch_times(read):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("c", "2026-12-28T23:00:00.001-08:00"), Post("z", "z", f"<p>{WORDS['b'] * 5}</p>"))
    _, user, _, _ = ai.build(db.row("SELECT * FROM snapshots WHERE day=2"), scoring.active(), "junioren")
    assert "geplaatst 2026-12-29 08:00]" in user and "geplaatst onbekend]" in user and "2026-12-28" not in user


def test_a_story_about_day_one_that_is_placed_on_day_two(read, steady, people, browser):
    read("28T16:00", 1, A)
    late = Post("l", "Nog van gisteren", f"<p>Op de eerste dag liepen we eerst verkeerd.</p><p>{WORDS['b'] * 5}</p>", "2026-12-29T10:00:00+01:00", "2026-12-29T10:00:00+01:00")
    assert read("29T12:00", 2, A, late, C)["l"] == "new"
    jobs.add_ai(shown(2)["id"], 2)
    work("ai")
    assert flags(2) == {"over_dag1"} and flags(1) == set()
    [note] = infocheck.notes(shown(2))
    assert "“Nog van gisteren” over dag 1" in note["text"] and note["quote"].startswith("Op de eerste dag")
    [p] = infocheck.add(judging.overview(2), 2)
    assert "gaat over dag 1" in p["info"]["todo"].lower()
    assert "Volgens de AI gaat" in browser("anna").get("/beoordelen/101/2").text


@pytest.mark.parametrize("quote,title", [("Wij liepen langs de beek", "a"), ("Dit staat nergens in het blog", None)])
def test_the_server_finds_the_post_that_the_ai_means(quote, title):
    model = scoring.active()
    schema = model.answer_schema(2, "junioren")
    text, _, _ = practice.answer("", "Titel: a\nWij liepen langs de beek en zagen een ree staan.\n</blog", schema, 1)
    data = {**json.loads(text), "over_dag1": {"found": True, "quote": quote}}
    evidence = [{"text": "", "images": 1, "media": 0, "changed": True}, {"title": "a", "text": f"a\n{WORDS['a']}", "images": 0, "media": 0, "changed": False}]
    result, found, _ = ai.judge_answer(json.dumps(data), schema, evidence, model, 2, "junioren")
    assert "over_dag1" in found and result["_dag1"] == {"quote": quote, "title": title, "changed": False}


def told(*found, source="web"):
    """The notes for these answers of the AI."""
    runs = [{"result": json.dumps({"_dag1": {"quote": "Gisteren", "title": title, "changed": changed}})} for title, changed in found]
    return [note["text"] for note in infocheck.notes({"day": 2, "issues": days.NOTHING, "confirmed_at": None, "source": source, "runs": runs})]


def test_the_note_about_day_one_names_what_it_is():
    assert ["PDF" in text and "geplaatst" not in text for text in told(("PDF van het blog", False), source="pdf")] == [True]
    assert "de nieuwe tekst in “a” over dag 1, maar die is pas na de start van dag 2 toegevoegd" in told(("a", True))[0]
    assert "een deel van de nieuwe tekst over dag 1" in told((None, False))[0]
    assert infocheck.notes({"day": 2, "issues": days.NOTHING, "confirmed_at": None, "source": "web", "runs": [{"result": '{"_dag1": {"quote": "", "title": "a"}}'}]})
    assert len(told(("a", False), ("b", False))) == 2 and len(told(("a", False), ("a", False))) == 1


def test_day_one_does_not_ask_the_ai_about_day_one():
    model = scoring.active()
    assert "over_dag1" not in model.answer_schema(1, "junioren")["properties"] and "over_dag1" in model.answer_schema(2, "junioren")["required"]


# ---------------------------------------------------------------- the overview opens with today

@pytest.mark.parametrize("now,choice,day", [
    ("2026-12-27T12:00:00+00:00", "auto", 1), ("2026-12-29T04:59:59+00:00", "auto", 1), ("2026-12-29T05:00:00+00:00", "auto", 2),
    ("2026-12-29T12:00:00+00:00", "1", 1), ("2026-12-27T12:00:00+00:00", "2", 2),
])
def test_the_overview_opens_with_the_day_of_today(monkeypatch, browser, now, choice, day):
    admin = browser("admin")
    admin.submit("/admin/instellingen", overzicht_dag=choice, klok_1="", klok_2="")
    monkeypatch.setattr(db, "now", lambda: now)
    assert f"Lees blog van dag {day}" in admin.get("/").text and "Lees blog van dag 1" in admin.get("/?dag=1").text
    page = admin.get("/admin").text
    assert ('<option value="2" selected>altijd dag 2' in page) == (choice == "2") and "Dag 2 begint op 29-12 om 06:00" in page


def test_an_old_choice_does_not_block_the_automatic_day(monkeypatch, browser):
    db.set_setting("actieve_dag", "1")  # what the settings page saved before, also when nobody chose anything
    monkeypatch.setattr(db, "now", lambda: "2026-12-29T09:00:00+00:00")
    assert "Lees blog van dag 2" in browser("anna").get("/").text


def test_the_overview_does_not_read_large_texts_for_nothing(read, monkeypatch):
    read("28T16:00", 1, A)
    read("29T12:00", 2, A, post("a2", "2026-12-29T09:00:00+01:00"), C)
    monkeypatch.setattr(days, "_has_more", lambda *_: pytest.fail("nothing changed, so there is nothing to compare"))
    assert list(days.issues().values()) == [days.NOTHING]
    monkeypatch.setattr(days, "history", lambda *_: pytest.fail("no new snapshot, so the answer is still known"))
    assert list(days.issues().values()) == [days.NOTHING]
