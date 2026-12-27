"""The Infocheck: what is in the blog, what is missing, and when a person has to look."""
import json

import pytest

from app import ai, db, infocheck, jobs, judging, scoring, snapshots
from app.readers import Blog, Post
from app.textutil import IMAGE_MARK
from conftest import enter_posts, full_scores, make_pair, payload, work

ROUTE = "".join(f"<p>De route naar post {n} ging door het bos.</p><p>Bij post {n} stond een tent.</p><p>Op post {n} moesten we een quiz doen.</p>" for n in range(1, 5))
INTRO = "<p>Hoi, wij zijn koppel 101. Wij zitten bij scouting De Oefenaars en zijn daar leiding bij de welpen.</p>"
SKETCH = "<p>Schets Kerktoren hebben we onderweg getekend.</p><img src='https://example.com/kerk.jpg'>"
TASK = "<p>Opdracht Morse: hier staat onze uitwerking.</p>"


REAL_POSTS = scoring.ScoringModel.posts


def post(key, title, html, stamp="2026-12-28T18:00:00+01:00", updated=""):
    return Post(key, title, html, stamp, updated or stamp)


def complete(**changes):
    """A blog with everything. A change to None leaves a post out."""
    posts = {"intro": post("a", "Even voorstellen", INTRO), "dag": post("b", "Dag 1", ROUTE),
             "schets": post("c", "Schets", SKETCH), "opdracht": post("d", "Opdracht Morse", TASK)}
    return Blog("Test", [p for p in {**posts, **changes}.values() if p])


def fill_in(schetsen="[Kerktoren]", opdrachten="[Morse]"):
    text = db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1")
    for names in (schetsen, opdrachten):
        text = text.replace("standaard: {1: 0, 2: 0}", f"standaard: {{1: {names}, 2: {names}}}", 1)
    scoring.save_version(text, scoring.active().prompt, "admin", "")


@pytest.fixture(autouse=True)
def exact(monkeypatch):
    """The fake AI makes no mistakes here, unless a test changes its answer."""
    from app import practice

    class Steady:
        def random(self):
            return 0.5

        def uniform(self, low, high):
            return low

        def choice(self, options):
            return options[0]
    real = practice._rng
    monkeypatch.setattr(scoring.ScoringModel, "posts", lambda self, day, category: [f"Post {n}" for n in range(1, 5)])
    monkeypatch.setattr(practice, "_rng", lambda *parts: Steady() if parts[-1] in ai.RUNS else real(*parts))
    db.set_setting("ai_aan", "1")


def read(blog=None, day=1, number=101):
    make_pair(number, day, blog or complete())
    jobs.add_ai(db.value("SELECT id FROM pairs WHERE number=?", number), day)
    work("ai")
    return result(day, number)


def result(day=1, number=101):
    [p] = infocheck.add([p for p in judging.overview(day) if p["number"] == number], day)
    return p["info"]


def change(run_no, edit):
    """Change what one of both AI runs saw."""
    run = db.row("SELECT * FROM ai_runs WHERE run_no=?", run_no)
    data = json.loads(run["result"])
    edit(data)
    db.con().execute("UPDATE ai_runs SET result=? WHERE id=?", (json.dumps(data), run["id"]))
    return result()


def row(info, name):
    return next(r for r in info["rows"] if r["name"].startswith(name))


def test_complete_blog_needs_no_reading():
    fill_in()
    info = read()
    assert (info["result"], info["label"], info["missing"]) == ("compleet", "Compleet", [])
    assert row(info, "Wie zijn ze")["quote"].startswith("Hoi, wij zijn koppel 101")
    assert row(info, "Post 1, 2, 3 en 4")["detail"] == "Route, post en activiteit gevonden."
    assert row(info, "Opdrachten")["value"] == "1 van 1"
    assert row(info, "Schetsen")["value"] == "Foto's bekijken" and "1 foto bij de schetsen, 1 verwacht" in row(info, "Schetsen")["detail"]
    assert info["todo"] == "Bekijk de foto's en geef punten voor opmaak en creativiteit, schetsen en opdrachten."


def test_missing_parts_are_named_for_the_pair():
    fill_in()
    info = read(complete(intro=post("a", "Hoi", "<p>Hoi, wij zijn koppel 101.</p>"), opdracht=None,
                         dag=post("b", "Dag 1", ROUTE.replace("De route naar post 3 ging door het bos.", ""))))
    assert info["result"] == "mist" and info["label"] == "Mist 4 dingen"
    assert info["text"] == ("Koppel 101, dag 1. Nog niet gevonden: van welke scoutinggroep jullie zijn, wat jullie bij scouting doen, "
                            "de route naar post 3 en opdracht Morse.")


def test_a_post_without_any_report():
    fill_in()
    info = read(complete(dag=post("b", "Dag 1", ROUTE.split("<p>De route naar post 4")[0])))
    assert info["missing"] == ["het verslag van post 4"]


def test_lists_that_are_not_filled_in_are_never_complete():
    info = read()
    assert info["result"] == "kijken" and "nog niet ingevuld" in row(info, "Schetsen")["detail"] and "nog niet ingevuld" in info["rows"][-3]["detail"]
    assert infocheck.not_listed(1) == ["schetsen", "opdrachten"]


def test_a_day_without_sketches_and_assignments():
    fill_in("geen", "geen")
    info = read(complete(schets=None, opdracht=None))
    assert info["result"] == "compleet" and not infocheck.not_listed(1)
    assert not [r for r in info["rows"] if r["name"].startswith(("Schets", "Opdracht"))]


def test_different_readings_doubt_and_unknown_quotes_need_a_person():
    fill_in()
    assert read()["result"] == "compleet"
    before = db.value("SELECT result FROM ai_runs WHERE run_no=2")
    for edit in (lambda d: d["introductie"]["checks"].update(rol=False), lambda d: d["introductie"]["missing_quotes"].append("wie"),
                 lambda d: d["verslag"].update(doubt=True, reason="Post 2 is onduidelijk."), lambda d: d["chronologisch"]["checks"].update(level=1),
                 lambda d: d["_info"]["items"]["opdracht_1"].update(present=False), lambda d: d["_info"]["items"]["opdracht_1"].update(own_post=False),
                 lambda d: d["_info"]["items"]["opdracht_1"].update(post=None), lambda d: d["_info"]["items"]["schets_1"].update(present=False)):
        info = change(2, edit)
        assert info["result"] == "kijken" and info["text"] == "", edit
        db.con().execute("UPDATE ai_runs SET result=? WHERE run_no=2", (before,))
    db.con().execute("UPDATE ai_runs SET status='failed' WHERE run_no=2")
    assert "maar één AI-lezing" in row(result(), "AI")["detail"] and result()["result"] == "kijken"


def test_missing_with_doubt_is_not_reported_as_missing():
    fill_in()
    read(complete(intro=post("a", "Hoi", "<p>Hoi, wij zijn koppel 101. Wij zitten bij scouting De Oefenaars.</p>")))
    assert result()["missing"] == ["wat jullie bij scouting doen"]
    info = change(1, lambda d: d["introductie"].update(doubt=True, reason="Misschien staat het op de foto."))
    assert info["result"] == "kijken" and info["missing"] == [] and "op de foto" in row(info, "Voorstellen")["detail"]


def test_an_assignment_needs_its_own_post():
    fill_in(opdrachten="[Morse, Puzzel]")
    both = "<p>Opdracht Morse: onze uitwerking is 12.</p><p>Opdracht Puzzel: onze uitwerking is 13.</p>"
    info = read(complete(opdracht=post("d", "Opdrachten", both)))
    assert info["missing"] == ["opdracht Morse in een eigen bericht", "opdracht Puzzel in een eigen bericht"]
    # The AI says that both have their own post, but the server sees both quotes in the same post.
    for run_no in ai.RUNS:
        info = change(run_no, lambda d: [d["_info"]["items"][i].update(own_post=True) for i in ("opdracht_1", "opdracht_2")])
    assert info["result"] == "kijken" and "Opdracht Morse en Opdracht Puzzel" in row(info, "Opdrachten")["detail"]


def test_sketches_without_photos():
    fill_in()
    info = read(complete(schets=post("c", "Schets", "<p>Schets Kerktoren hebben we onderweg getekend.</p>")))
    assert info["missing"] == ["schets Kerktoren"] and "geen enkele foto" in row(info, "Schetsen")["detail"]


def test_photos_elsewhere_or_too_few_need_a_look():
    fill_in("[Kerktoren, Molen]")
    info = read()
    assert info["result"] == "kijken" and "Schets Molen" in row(info, "Schetsen")["detail"] and info["missing"] == []


def test_ticks_and_points_of_the_judge_win(people):
    fill_in()
    read(complete(opdracht=None))
    judging.claim(101, 1, people["anna"])
    scores = full_scores(introductie={"value": 3, "checks": {"wie": True, "groep": True, "rol": False}}, opdracht_1={"value": 4}, schets_1={"value": 0})
    judging.save(101, 1, people["anna"], payload(scores={k: {**v, "reason": "Zelf gezien"} for k, v in scores.items()}), True)
    info = result()
    assert info["missing"] == ["wat jullie bij scouting doen", "schets Kerktoren"] and info["result"] == "mist"
    assert row(info, "Opdrachten")["value"] == "1 van 1"


def save(user, confirm=False, day=1, reason="Zelf gezien", **scores):
    given = {k: {**v, "reason": reason} for k, v in full_scores(day, **scores).items()}
    judging.save(101, day, user, payload(day=day, scores=given), confirm)
    return result(day)


def draft(user, **scores):
    """'Bewaar' the way app.js does it: everything on the page, and which ticks were changed by hand."""
    [p] = [p for p in judging.overview(1) if p["number"] == 101]
    sent = {}
    for key, found in p["proposal"].items():
        shown = p["saved"].get(key)
        found = {"value": shown["value"], "checks": judging.ticks(shown)} if shown else found or {"value": None, "checks": {}}
        given = {"value": found["value"], "checks": found["checks"], "reason": "", **scores.pop(key, {})}
        sent[key] = {**given, "changed": [i for i, on in given["checks"].items() if on != found["checks"].get(i, False)]}
    judging.save(101, 1, user, payload(scores={**sent, **scores}), False)
    return result()


@pytest.fixture
def anna(people):
    """Call with a blog: reads it and claims the pair."""
    def start(blog=None):
        read(blog)
        judging.claim(101, 1, people["anna"])
        return people["anna"]
    return start


def test_confirmed_means_nobody_has_to_look_again(anna):
    fill_in()
    user = anna()
    change(1, lambda d: d["introductie"].update(doubt=True, reason="Onduidelijk."))
    assert result()["result"] == "kijken"
    info = save(user, True)
    assert (info["result"], info["todo"], row(info, "Schetsen")["value"]) == ("compleet", "", "1 van 1")


def test_confirming_does_not_hide_lists_that_nobody_filled_in(anna):
    user = anna()
    info = save(user, True)
    assert info["result"] == "kijken" and "Schetsen" in [r["name"] for r in info["rows"] if r["value"] == "Zelf kijken"]
    fill_in()
    info = result()
    assert info["result"] == "kijken" and row(info, "Schetsen")["value"] == "Zelf kijken" and row(info, "Opdrachten in")["value"] == "Zelf kijken"


# ---- found in the independent review

def info_doubt(d):
    d["_info"].update(doubt=True, reason="Ik weet het niet zeker.")


def test_doubt_about_sketches_or_assignments_is_shown():
    fill_in()
    read()
    info = change(1, info_doubt)
    assert info["result"] == "kijken" and all("weet het niet zeker" in row(info, name)["detail"] for name in ("Schetsen", "Opdrachten in"))
    change(1, lambda d: d["_info"]["items"]["opdracht_1"].update(own_post=False))
    info = change(2, lambda d: d["_info"]["items"]["opdracht_1"].update(own_post=False))
    assert info["result"] == "kijken" and info["missing"] == []


def test_saving_a_draft_does_not_turn_proposals_into_decisions(anna):
    fill_in()
    user = anna()
    change(1, lambda d: d["introductie"].update(doubt=True))
    change(1, lambda d: d["introductie"]["missing_quotes"].append("wie"))
    assert draft(user)["result"] == "kijken"
    change(2, lambda d: d["introductie"]["checks"].update(rol=False))
    info = draft(user)
    assert info["result"] == "kijken" and info["missing"] == []
    # A real decision does count before confirming.
    info = draft(user, introductie={"value": 4, "checks": {"wie": True, "groep": False, "rol": True}, "reason": "Groep staat er niet"})
    assert info["missing"] == ["van welke scoutinggroep jullie zijn"]


def test_old_decisions_do_not_count_for_a_new_version_of_the_blog(anna):
    fill_in()
    user = anna(complete(opdracht=None))
    assert draft(user, opdracht_1={"value": 0})["missing"] == ["opdracht Morse"]
    snapshots.store(1, 1, complete(), "https://koppel.oefen.invalid", "test")
    jobs.add_ai(1, 1)
    work("ai")
    assert result()["result"] == "compleet"


def test_old_decisions_do_not_count_after_the_lists_change(anna):
    fill_in()
    user = anna()
    assert draft(user, schets_1={"value": 8}, opdracht_1={"value": 8})["result"] == "compleet"
    text = db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1").replace("[Kerktoren]", "[Watermolen]").replace("[Morse]", "[Puzzel]")
    scoring.save_version(text, scoring.active().prompt, "admin", "")
    jobs.add_ai(1, 1)
    work("ai")
    info = result()
    assert info["result"] == "kijken" and info["missing"] == ["opdracht Puzzel"] and "Watermolen" in row(info, "Schetsen")["detail"]


def test_one_sketch_without_points_counts_at_once(anna):
    fill_in("[Kerktoren, Molen]")
    user = anna(complete(schets=post("c", "Schets", SKETCH + "<p>Schets Molen hebben we onderweg getekend.</p><img src='https://example.com/molen.jpg'>")))
    assert result()["result"] == "compleet"
    info = draft(user, schets_1={"value": 0})
    assert info["result"] == "mist" and info["missing"] == ["schets Kerktoren"]


def test_a_low_level_for_assignments_contradicts_a_complete_list(anna):
    fill_in()
    user = anna()
    for run_no in ai.RUNS:
        info = change(run_no, lambda d: d["opdrachten_in_blog"]["checks"].update(level=1))
    assert info["result"] == "kijken" and "de AI koos: een enkele opdracht wordt genoemd" in row(info, "Opdrachten opgenomen")["detail"]
    info = save(user, True, opdrachten_in_blog={"value": 0, "checks": {"level": 0}})
    assert info["missing"] == ["de uitwerking van de opdrachten"]


def as_pdf(monkeypatch):
    """The rows of the pair as if its blog was uploaded as a PDF."""
    real = judging.overview
    monkeypatch.setattr(judging, "overview", lambda day: [{**p, "source": "pdf"} for p in real(day)])
    return result()


def test_pdf_without_sketches_or_with_all_assignments_together(monkeypatch):
    fill_in()
    read(Blog("PDF", [post("pdf", "PDF van het blog", INTRO + ROUTE + TASK)]))
    info = as_pdf(monkeypatch)
    assert info["result"] == "kijken" and info["missing"] == []
    assert "Schets Kerktoren" in row(info, "Schetsen")["detail"] and "Opdracht Morse" in row(info, "Opdrachten in")["detail"]


def test_day_two_in_an_older_post():
    fill_in("[Kerktoren]", "[Morse]")
    photo = "<p>Een foto.</p><p><img src='https://example.com/oud.jpg'></p>"
    old = [post("a", "Even voorstellen", INTRO), post("b", "Dag 1", ROUTE + photo)]
    read(Blog("Test", old))
    new = post("b", "Dag 1", ROUTE + photo + TASK + "<p>Schets Kerktoren hebben we onderweg getekend.</p><p><img src='https://example.com/kerk.jpg'></p>",
               updated="2026-12-29T14:00:00+01:00")
    info = read(Blog("Test", [old[0], new, post("e", "Dag 2", ROUTE.replace("bos", "dorp"), "2026-12-29T14:00:00+01:00")]), day=2)
    assert "schets Kerktoren" not in info["missing"] and row(info, "Schetsen")["value"] == "Foto's bekijken"
    db.con().execute("UPDATE ai_runs SET result=replace(result, '\"own_post\":false', '\"own_post\":true')")
    info = result(2)
    assert info["result"] == "kijken" and "Opdracht Morse" in row(info, "Opdrachten in")["detail"]


def test_points_do_not_answer_whether_an_assignment_has_its_own_post(anna):
    fill_in()
    user = anna(complete(opdracht=None, dag=post("b", "Dag 1", ROUTE + TASK)))
    assert draft(user, opdracht_1={"value": 6})["missing"] == ["opdracht Morse in een eigen bericht"]
    assert save(user, True)["result"] == "compleet"


def test_a_criterion_that_people_judge_is_never_skipped(anna):
    fill_in()
    text = db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1")
    start = text.index("  - id: verslag")
    scoring.save_version(text[:start] + text[start:].replace("beoordelaar: ai", "beoordelaar: mens", 1), scoring.active().prompt, "admin", "")
    user = anna(complete(dag=post("b", "Dag 1", "<p>Het was leuk en we hebben veel gelachen samen.</p>")))
    assert result()["result"] == "kijken" and "Post 1" in [r["name"] for r in result()["rows"]]
    none = {i: False for i in scoring.active().check_ids(scoring.active().criteria(1)[1], range(4))}
    assert "het verslag van post 1" in save(user, True, verslag={"value": 0, "checks": none})["missing"]


def test_empty_blog_at_a_shared_address_needs_a_look():
    for number in (101, 102):
        make_pair(number, blog=Blog("Test", []), url="https://zelfde.oefen.invalid")
    info = result()
    assert info["result"] == "kijken" and "Adres wijkt af" in [r["name"] for r in info["rows"]]


# ---- found in the second review

def rerun(edit):
    """Start the AI again, and let both new readings answer something else."""
    db.con().execute("UPDATE ai_runs SET status='queued', result=NULL")
    db.con().execute("DELETE FROM jobs")
    db.con().execute("DELETE FROM ai_runs")
    jobs.add_ai(1, 1)
    work("ai")
    for run_no in ai.RUNS:
        change(run_no, edit)
    return result()


def without(key, tick):
    def edit(d):
        d[key]["checks"][tick] = False
    return edit


def test_an_untouched_draft_never_becomes_a_decision(anna):
    fill_in()
    user = anna()
    assert draft(user)["result"] == "compleet"
    info = rerun(without("introductie", "wie"))
    assert info["result"] == "kijken" and info["missing"] == [] and row(info, "Wie zijn ze")["value"] == "Zelf kijken"
    assert save(user, True)["result"] == "compleet"


def test_a_gap_in_an_untouched_draft_never_becomes_a_decision(anna):
    fill_in()
    user = anna()
    for run_no in ai.RUNS:
        change(run_no, without("introductie", "wie"))
    assert draft(user)["missing"] == ["wie jullie zijn"]
    info = rerun(lambda d: None)
    assert info["result"] == "kijken" and info["missing"] == [] and row(info, "Wie zijn ze")["value"] == "Zelf kijken"


def test_an_untouched_level_never_becomes_a_decision(anna):
    fill_in()
    user = anna()
    draft(user)
    info = rerun(lambda d: d["opdrachten_in_blog"]["checks"].update(level=1))
    assert info["result"] == "kijken" and "veranderd" in row(info, "Opdrachten opgenomen")["detail"]


def test_a_draft_saved_before_the_second_reading(anna):
    fill_in()
    user = anna()
    second = db.row("SELECT * FROM ai_runs WHERE run_no=2")
    db.con().execute("UPDATE ai_runs SET status='queued' WHERE run_no=2")
    draft(user)
    db.con().execute("UPDATE ai_runs SET status='done' WHERE id=?", (second["id"],))
    info = change(2, lambda d: (d["introductie"]["checks"].update(wie=False), d["introductie"].update(doubt=True)))
    assert info["result"] == "kijken" and info["missing"] == []


def test_one_changed_tick_does_not_settle_the_rest(anna):
    fill_in()
    user = anna()
    change(1, lambda d: d["verslag"]["missing_quotes"].append("post2_post"))
    for run_no in ai.RUNS:
        change(run_no, without("verslag", "post4_route"))
    ticks = {i: True for i in scoring.active().check_ids(scoring.active().criteria(1)[1], range(4))}
    info = draft(user, verslag={"value": 10, "checks": ticks})
    assert info["result"] == "kijken" and row(info, "Post 2")["detail"] == "Kijk zelf naar: post." and "Post 4" not in [r["name"] for r in info["rows"]]
    # An earlier change stays the judge's, also when a later draft does not mention it.
    assert "Post 4" not in [r["name"] for r in draft(user)["rows"]]
    change(2, lambda d: (d["verslag"]["checks"].update(post2_post=False), d["verslag"].update(doubt=True)))
    info = result()
    assert info["result"] == "kijken" and info["missing"] == []
    info = draft(user, verslag={"value": 9, "checks": {**ticks, "post2_post": False}})
    assert info["missing"] == ["iets over post 2 zelf"]
    assert save(user, True, verslag={"value": 10, "checks": ticks})["result"] == "compleet"
    assert db.value("SELECT COUNT(*) FROM scores WHERE checks LIKE '%_own%'") == 0


def test_a_page_that_does_not_tell_what_changed_decides_nothing(anna):
    fill_in()
    user = anna()
    for told in (None, "wie", [{}, 1]):
        scores = full_scores()
        scores["introductie"] = {"value": 3, "checks": {"wie": False, "groep": True, "rol": True}, "reason": "", "changed": told}
        judging.save(101, 1, user, payload(scores=scores | {"introductie": {**scores["introductie"], "reason": "Staat er niet"}}), False)
        assert result()["result"] == "kijken" and result()["missing"] == []


def test_all_points_by_hand_settle_every_tick(anna):
    fill_in()
    user = anna(complete(intro=post("a", "Even voorstellen", "<p>Wij zitten bij scouting De Oefenaars.</p>")))
    assert result()["result"] != "compleet"
    [p] = judging.overview(1)
    info = draft(user, introductie={"value": 5, "checks": p["proposal"]["introductie"]["checks"], "reason": "Staat op de foto"})
    assert info["result"] == "compleet"


def test_one_reading_never_says_that_something_is_missing():
    fill_in()
    read(complete(intro=None, opdracht=None))
    assert result()["result"] == "mist"
    db.con().execute("UPDATE ai_runs SET status='running', result=NULL WHERE run_no=2")
    info = result()
    assert info["result"] == "kijken" and info["missing"] == [] and info["text"] == ""


def test_points_for_one_sketch_mean_that_there_are_photos(anna):
    fill_in("[Kerktoren, Molen]")
    user = anna(complete(schets=post("c", "Schets", "<p>Schets Kerktoren hebben we onderweg getekend.</p>")))
    assert "geen enkele foto" in row(result(), "Schetsen")["detail"]
    info = draft(user, schets_1={"value": 7})
    assert info["result"] == "kijken" and "schets Molen" not in info["missing"]


def test_all_is_well_only_after_somebody_saw_the_photos(anna):
    fill_in()
    user = anna()
    assert (result()["result"], result()["text"]) == ("compleet", "")
    assert save(user, True)["text"] == "Koppel 101, dag 1. Alles is gevonden."


def test_only_a_photo_added_to_a_post_of_day_one(browser):
    fill_in("[Kerktoren]", "geen")
    old = [post("a", "Even voorstellen", INTRO), post("b", "Dag 1", ROUTE + "<p><img src='http://example.com/oud.jpg'></p>")]
    read(Blog("Test", old))
    more = post("b", "Dag 1", ROUTE + "<p><img src='http://example.com/oud.jpg'></p><p><img src='http://example.com/kerk.jpg'></p>", updated="2026-12-29T14:00:00+01:00")
    new = post("e", "Dag 2", ROUTE.replace("bos", "dorp"), "2026-12-29T14:00:00+01:00")
    info = read(Blog("Test", [old[0], old[1], new]), day=2)
    assert info["missing"] == ["schets Kerktoren"]  # nothing was added
    info = read(Blog("Test", [old[0], more, new]), day=2)
    assert info["result"] == "kijken" and info["missing"] == []
    html = browser("anna").get("/beoordelen/101/2").text
    strip = html[html.index('id="fotos"'):html.index('<details class="whole">')]
    assert "https://example.com/kerk.jpg" in strip and "oud.jpg" not in strip and "nieuw in een ouder bericht" in strip
    # A photo that came in after the closing time is late, also when nothing else in that post changed.
    late = post("b", "Dag 1", more.html, updated="2026-12-29T16:00:00+01:00")
    db.con().execute("DROP TRIGGER snapshots_fixed")
    read(Blog("Test", [old[0], late, post("e", "Dag 2", new.html + "<p>Nog iets.</p>", "2026-12-29T14:00:00+01:00")]), day=2)
    db.con().execute("UPDATE snapshots SET taken_at='2026-12-29T15:30:00+00:00'")
    assert "Dag 1 (16:00)" in row(result(2), "Op tijd")["detail"]


@pytest.mark.parametrize("points,named", [(0, "verslag van route en posten"), (6, "verslag van route en posten (deels)")])
def test_fewer_points_than_the_ticks_is_never_complete(anna, points, named):
    fill_in()
    user = anna()
    checks = {c["id"]: c for c in scoring.active().criteria(1)}
    ticks = {i: True for i in scoring.active().check_ids(checks["verslag"], range(4))}
    given = {"value": points, "checks": ticks, "reason": "Alleen losse woorden"}
    info = draft(user, verslag=given)
    assert info["result"] == "kijken" and "minder punten" in row(info, "Verslag")["detail"]
    info = save(user, True, verslag=given)
    assert info["result"] == "mist" and info["missing"] == [named]


def test_drafts_from_before_this_version_decide_nothing(anna):
    fill_in()
    user = anna()
    draft(user)
    db.con().execute("UPDATE scores SET checks=replace(replace(checks, '\"_own\":[],', ''), '\"wie\":true', '\"wie\":false')")
    db.con().execute("UPDATE scores SET value=3 WHERE key='introductie'")
    info = result()
    assert db.value("SELECT COUNT(*) FROM scores WHERE checks LIKE '%_own%'") == 0 and info["result"] == "kijken" and info["missing"] == []


@pytest.mark.parametrize("number", [101, 201, 301])
def test_the_right_post_is_named(number, monkeypatch):
    monkeypatch.setattr(scoring.ScoringModel, "posts", REAL_POSTS)
    enter_posts()
    fill_in()
    read(number=number)
    category = db.value("SELECT category FROM pairs WHERE number=?", number)
    names = scoring.active().posts(1, category)
    for n, name in enumerate(names, 1):
        runs = db.rows("SELECT id, result FROM ai_runs")
        for run in runs:
            data = json.loads(run["result"])
            data["verslag"]["checks"] = {i: not i.startswith(f"post{n}_") for i in data["verslag"]["checks"]}
            data["verslag"]["missing_quotes"] = []
            db.con().execute("UPDATE ai_runs SET result=? WHERE id=?", (json.dumps(data), run["id"]))
        assert f"het verslag van {name[:1].lower()}{name[1:]}" in result(number=number)["missing"]


def test_blogs_that_the_ai_cannot_read_need_a_look(monkeypatch, browser):
    fill_in()
    info = read(Blog("Test", [post("a", "Foto's", "<img src='https://example.com/a.jpg'>")]))
    assert info["result"] == "kijken" and "Lees het zelf" in row(info, "AI")["detail"]
    assert '<details class="whole">' not in browser("anna").get("/beoordelen/101/1").text
    monkeypatch.setattr(ai, "MAX_CHARS", 100)
    assert read(number=102)["result"] == "kijken"
    assert result(number=102)["todo"] == "Kijk naar: AI."
    monkeypatch.setattr(ai, "MAX_CHARS", 200_000)
    make_pair(103)
    jobs.add_ai(3, 1)
    assert result(number=103) is None  # still waiting for the AI
    db.con().execute("UPDATE ai_runs SET status='failed'")
    assert result(number=103)["result"] == "kijken"


def test_nothing_read_yet_gives_no_result():
    db.set_setting("ai_aan", "0")
    make_pair()
    make_pair(102, blog=False)
    assert result() is None and result(number=102) is None


def test_empty_blog():
    make_pair(blog=Blog("Test", []))
    info = result()
    assert info["label"] == "Blog is leeg" and info["text"] == "Koppel 101, dag 1. Nog niet gevonden: het blogboek van dag 1."


@pytest.mark.parametrize("placed,updated,taken,state", [
    ("2026-12-29T15:29:00+01:00", "", "2026-12-29T14:45:00+00:00", "ja"),
    ("2026-12-29T14:31:00+00:00", "", "2026-12-29T14:45:00+00:00", "kijken"),          # 15:31 in the Netherlands
    ("2026-12-29T06:31:00-08:00", "", "2026-12-29T14:45:00+00:00", "kijken"),          # the same moment, blog set to another time zone
    ("2026-12-29T14:00:00+01:00", "2026-12-29T15:40:00+01:00", "2026-12-29T14:45:00+00:00", "kijken"),
    ("", "", "2026-12-29T14:45:00+00:00", "kijken"),
    ("", "", "2026-12-29T14:29:00+00:00", "ja"),                                        # read before the closing time
])
def test_closing_time_on_day_two(monkeypatch, placed, updated, taken, state):
    fill_in("geen", "geen")
    monkeypatch.setattr(db, "now", lambda: taken)
    found = row(read(Blog("Test", [post("x", "Post 4", ROUTE, placed, updated)]), day=2), "Op tijd")
    assert found["state"] == state and ("29-12 om 15:30" in found["detail"]) == (state == "kijken")


def test_closing_time_can_be_changed_or_switched_off(browser):
    admin = browser("admin")
    form = {"overzicht_dag": "1", "klok_1": "", "klok_2": "2026-12-29T16:00"}
    admin.submit("/admin/instellingen", **form)
    assert infocheck.closing_setting(2) == "2026-12-29T15:30"
    admin.submit("/admin/instellingen", **form, sluit_1="2026-12-28T22:00", sluit_2="")
    model = scoring.active()
    assert infocheck.closing(1, model).isoformat() == "2026-12-28T22:00:00+01:00" and infocheck.closing(2, model) is None
    admin.submit("/admin/instellingen", **form, sluit_1="straks")
    assert "De sluitingstijd klopt niet" in admin.get("/admin").text


def test_overview_and_judging_page(browser):
    fill_in()
    read(complete(opdracht=None))
    read(complete(), number=102)
    anna = browser("anna")
    assert "Mist 1 ding" in anna.get("/").text and "Mist: opdracht Morse." in anna.get("/").text
    page = anna.get("/?filter=mist").text
    assert "/beoordelen/101/1" in page and "/beoordelen/102/1" not in page
    page = anna.get("/beoordelen/101/1").text
    assert "Koppel 101, dag 1. Nog niet gevonden: opdracht Morse." in page and '<details class="whole">' in page
    assert page.count('src="https://example.com/kerk.jpg"') == 2  # in the strip and in the blog


def test_without_the_ai_the_blog_is_open_as_before(browser):
    db.set_setting("ai_aan", "0")
    make_pair()
    page = browser("anna").get("/beoordelen/101/1").text
    assert 'class="infocheck"' not in page and '<details class="whole">' not in page and "Wij zijn koppel 101" in page


def test_text_from_a_blog_stays_text(browser):
    fill_in()
    read(complete(opdracht=post("d", "<script>alert(1)</script>", TASK, updated="2026-12-29T09:00:00+01:00"),
                  schets=post("c", "x", SKETCH + "<img src='https://x.nl/a.jpg' alt='\"><script>alert(2)</script>'><img src='javascript:alert(3)'>")))
    page = browser("anna").get("/beoordelen/101/1").text
    assert "<script>alert" not in page and "javascript:alert" not in page and "x.nl/a.jpg" in page


def test_many_photos_do_not_block_the_page(browser):
    make_pair(blog=complete(schets=post("c", "Foto's", "".join(f"<img src='https://x.nl/{n}.jpg'>" for n in range(5000)))))
    page = browser("anna").get("/beoordelen/101/1").text
    assert page.split('id="fotos"')[1].split("</section>")[0].split('<p class="meta">Opgenomen')[0].count("<img") == 150 and "De rest staat in het blog zelf" in page


def test_day_two_only_looks_at_what_is_new():
    fill_in("geen", "[Morse]")
    read()
    old = complete().posts
    info = read(Blog("Test", [*old, post("e", "Dag 2", ROUTE.replace("bos", "dorp"), "2026-12-29T14:00:00+01:00")]), day=2)
    assert info["missing"] == ["opdracht Morse"] and row(info, "Post 1, 2, 3 en 4")["state"] == "ja"


def test_the_ai_gets_the_names_but_no_photos():
    fill_in()
    make_pair(blog=complete())
    snapshot = db.row("SELECT * FROM snapshots")
    system, user, schema, evidence = ai.build(snapshot, scoring.active(), "junioren")
    assert "- schets_1: Schets Kerktoren" in system and "- opdracht_1: Opdracht Morse" in system
    assert "kerk.jpg" not in system + user and [e["images"] for e in evidence] == [0, 0, 1, 0]
    assert IMAGE_MARK in user and set(schema["properties"]["infocheck"]["properties"]["opdracht_1"]["properties"]) == {"present", "quote", "own_post"}
