import json

import pytest

from app import db, jobs, judging, scoring, snapshots, verdict
from app.judging import JudgeError
from conftest import full_scores, make_blog, make_pair, payload, work


def save(user, confirm=True, number=101, **more):
    return judging.save(number, 1, user, payload(number, **more), confirm)


@pytest.fixture
def ready(people):
    make_pair()
    judging.claim(101, 1, people["anna"])
    return people


def test_confirming_by_hand_without_ai(ready):
    save(ready["anna"])
    [row] = judging.overview(1)
    assert (row["status"], row["points"], row["confirmed_by"]) == ("bevestigd", 27, "anna")
    assert db.value("SELECT COUNT(*) FROM audit WHERE action='score'") == 5


@pytest.mark.parametrize("value", [-0.5, 10.5, 7.25, "7", True, 1e9, float("nan"), float("inf")])
def test_points_outside_the_limits_are_refused(ready, value):
    with pytest.raises(JudgeError) as refused:
        save(ready["anna"], scores=full_scores(opmaak={"value": value}))
    assert "0 tot 10" in refused.value.fields["opmaak"]
    assert db.value("SELECT COUNT(*) FROM scores") == 0


def test_ticked_parts_and_points_must_match_or_need_a_reason(ready):
    with pytest.raises(JudgeError) as refused:
        save(ready["anna"], scores=full_scores(introductie={"value": 2}))
    assert "geven 5 punten" in refused.value.fields["introductie"]
    save(ready["anna"], scores=full_scores(introductie={"value": 2, "reason": "Erg kort voorgesteld"}))
    assert db.value("SELECT reason FROM audit WHERE field='introductie'") == "Erg kort voorgesteld"


def test_changing_the_ai_proposal_needs_a_reason(people):
    db.set_setting("ai_aan", "1")
    jobs.add_ai(make_pair(), 1)
    work("ai")
    data = {"level": 1}
    for run in db.rows("SELECT * FROM ai_runs"):
        result = json.loads(run["result"])
        result["chronologisch"] |= {"points": 1.0, "checks": data}
        db.con().execute("UPDATE ai_runs SET result=? WHERE id=?", (json.dumps(result), run["id"]))
    judging.claim(101, 1, people["anna"])
    proposal = judging.overview(1)[0]["proposal"]["chronologisch"]
    assert (proposal["value"], proposal["low"], proposal["high"]) == (1, 1, 1)
    scores = {key: {**v, "reason": "Zelf gelezen"} for key, v in full_scores().items()}
    scores["chronologisch"]["reason"] = ""
    with pytest.raises(JudgeError) as refused:
        save(people["anna"], scores=scores)
    assert list(refused.value.fields) == ["chronologisch"] and "afwijkt" not in str(refused.value)
    scores["chronologisch"]["reason"] = "Alles stond op volgorde"
    save(people["anna"], scores=scores)
    assert db.row("SELECT old, new FROM audit WHERE field='chronologisch'")["old"] == "AI 1 tot 1"


def test_ai_score_stays_a_proposal_until_a_judge_confirms(people):
    db.set_setting("ai_aan", "1")
    jobs.add_ai(make_pair(), 1)
    work("ai")
    [row] = judging.overview(1)
    assert row["points"] is not None and row["status"] == "open" and db.value("SELECT COUNT(*) FROM scores") == 0
    assert b"voorlopig" in verdict.export_csv() and not verdict.results()["junioren"][0]["final"]


def test_claims_keep_judges_apart(ready):
    with pytest.raises(JudgeError, match="Anna is al bezig"):
        judging.claim(101, 1, ready["bram"])
    with pytest.raises(JudgeError):
        save(ready["bram"])
    with pytest.raises(JudgeError, match="beheerder"):
        judging.release(101, 1, ready["bram"])
    judging.release(101, 1, ready["admin"])
    judging.claim(101, 1, ready["bram"])
    with pytest.raises(JudgeError, match="Bram"):
        save(ready["anna"])


def test_reopening_is_limited_and_logged(ready):
    save(ready["anna"])
    with pytest.raises(JudgeError, match="al bevestigd"):
        save(ready["anna"])
    with pytest.raises(JudgeError, match="heropenen"):
        judging.reopen(101, 1, ready["bram"], "Ik wil dit anders")
    with pytest.raises(JudgeError, match="reden"):
        judging.reopen(101, 1, ready["anna"], "")
    judging.reopen(101, 1, ready["anna"], "Verkeerd geteld")
    assert db.value("SELECT reason FROM audit WHERE action='heropend'") == "Verkeerd geteld"


def test_stale_pages_cannot_overwrite(ready):
    old = payload()
    snapshots.store(db.value("SELECT id FROM pairs"), 1, make_blog(text="Nieuw verhaal. " * 20), "u", "test")
    with pytest.raises(JudgeError, match="nieuwe momentopname"):
        judging.save(101, 1, ready["anna"], old, True)
    current = db.row("SELECT * FROM scoring_versions")
    data = payload()
    scoring.save_version(current["model_yaml"], current["prompt"] + " Extra.", "admin", "")
    with pytest.raises(JudgeError, match="scoringsmodel"):
        judging.save(101, 1, ready["anna"], data, True)


def test_changed_criterion_marks_confirmed_scores_outdated(ready):
    save(ready["anna"])
    current = db.row("SELECT * FROM scoring_versions")
    scoring.save_version(current["model_yaml"].replace("Vertelt wie ze zijn", "Vertelt meer"), current["prompt"], "admin", "")
    [row] = judging.overview(1)
    assert "verouderd" in row["flags"] and row["points"] == 27
    assert not verdict.results()["junioren"][0]["final"] and b";voorlopig;" in verdict.export_csv()


def test_no_snapshot_needs_a_remark(people):
    make_pair(blog=False)
    judging.claim(101, 1, people["anna"])
    with pytest.raises(JudgeError) as refused:
        save(people["anna"])
    assert "remark" in refused.value.fields
    save(people["anna"], remark="Gelezen op de laptop van de deelnemers")


def test_drafts_can_be_incomplete_but_confirming_cannot(ready):
    scores = full_scores()
    scores["opmaak"]["value"] = None
    save(ready["anna"], confirm=False, scores=scores)
    assert judging.overview(1)[0]["points"] == 20 and not judging.overview(1)[0]["complete"]
    with pytest.raises(JudgeError) as refused:
        save(ready["anna"], scores=scores)
    assert "opmaak" in refused.value.fields


def test_wrong_and_shared_addresses_are_flagged(people):
    make_pair(101, blog=False, url="https://wh26-j110.blogspot.com")
    make_pair(102, blog=False, url="https://wh26-j102.blogspot.com")
    make_pair(103, blog=False, url="https://eigen-naam.nl")
    make_pair(104, blog=False, url="https://eigen-naam.nl")
    assert [("adres" in p["flags"]) for p in judging.overview(1)] == [True, False, True, True]


# ---- verdict and export

def model_text():
    return db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1")


def judged(people, number=101, **scores):
    make_pair(number)
    judging.claim(number, 1, people["anna"])
    judging.save(number, 1, people["anna"], payload(number, scores=full_scores(**scores)), True)
    return verdict.verdict(judging.overview(1)[-1])


def test_verdict_complete(people):
    found = judged(people)
    assert found["definitief"]
    assert found["text"] == "27 van 30 punten. Voldoet aan artikel 11. Niet gecontroleerd: schetsen en opdrachten uit het routeboekje."


def test_verdict_with_the_route_booklet_filled_in(people):
    model = scoring.active()
    listed = model_text().replace("standaard: {1: 0, 2: 0}", "standaard: {1: [Kerktoren, Molen], 2: geen}", 1).replace("standaard: {1: 0, 2: 0}", "standaard: {1: 2, 2: geen}", 1)
    scoring.save_version(listed, model.prompt, "admin", "")
    found = judged(people, schets_2={"value": 0}, opdracht_1={"value": 0})
    assert "Schetsen (Schets Molen), Opdrachten (nummer 1)" in found["text"] and "Niet gecontroleerd" not in found["text"]


def test_verdict_on_a_day_without_assignments(people):
    listed = model_text().replace("standaard: {1: 0, 2: 0}", "standaard: {1: geen, 2: geen}")
    scoring.save_version(listed, scoring.active().prompt, "admin", "")
    assert judged(people, opdrachten_in_blog={"value": 0, "checks": {"level": 0}})["text"] == "24 van 30 punten. Voldoet aan artikel 11."


def test_verdict_names_what_is_missing(people):
    checks = {f"post{n}_{p}": not (n == 3 or (n == 4 and p == "route")) for n in range(1, 5) for p in ("route", "post", "activiteit")}
    found = judged(people, verslag={"value": 6.5, "checks": checks}, opdrachten_in_blog={"value": 0, "checks": {"level": 0}})
    assert found["oordeel"] == "Voldoet deels"
    assert "Verslag van route en posten (Post 3: alles; Post 4: route)" in found["text"] and "Opdrachten opgenomen in het blog" in found["text"]


def test_empty_blog_on_day_one_points_to_the_hike_leaders(people):
    from app.readers import Blog
    make_pair(blog=Blog("Test", []))
    found = verdict.verdict(judging.overview(1)[0])
    assert found["oordeel"] == "Geen blogboek" and "De hikeleiding beslist" in found["text"]


def test_export_opens_in_dutch_excel_and_cannot_run_formulas(people):
    judged(people, opmaak={"value": 6.5})
    db.con().execute("UPDATE pair_days SET remark='=HYPERLINK(\"http://evil\")'")
    text = verdict.export_csv().decode("utf-8")
    assert text.startswith("\ufeffkoppelnummer;categorie;dag;status;oordeel;blogpunten")
    assert ";26,5;30;88,33;" in text and "'=HYPERLINK" in text and ";definitief;" in text
    assert len(text.strip().split("\r\n")) == 3  # header plus one row per day


def test_sketch_points_stay_out_of_the_blog_total(people):
    current = db.row("SELECT * FROM scoring_versions")
    scoring.save_version(current["model_yaml"].replace("schetsen:\n  standaard: {1: 0", "schetsen:\n  standaard: {1: 2"), current["prompt"], "admin", "")
    judged(people)
    [row] = judging.overview(1)
    assert row["points"] == 27 and row["item_points"]["schetsen"] == 10 and row["max"] == 30
