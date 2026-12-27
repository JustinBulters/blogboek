import pytest

from app import db, scoring
from app.scoring import ModelError, ScoringModel, half
from app.settings import settings
from conftest import with_posts

YAML = (settings.config_dir / "scoring.yaml").read_text(encoding="utf-8")


def parse(old="", new=""):
    assert old in YAML
    return ScoringModel.parse(YAML.replace(old, new, 1) if old else YAML, "prompt")


def test_totals_follow_article_11():
    model = parse()
    assert sum(c["max"] for c in model.criteria(1)) == 30
    assert sum(c["max"] for c in model.criteria(2)) == 20


@pytest.mark.parametrize("day", [1, 2])
def test_points_stay_within_limits(day):
    model = parse()
    posts = model.posts(day, "junioren")
    for c in model.criteria(day):
        ids = model.check_ids(c, posts)
        if c["soort"] in ("onderdelen", "per_post"):
            assert model.points(c, posts, {}) == 0
            assert model.points(c, posts, dict.fromkeys(ids, True)) == c["max"]
            for n in range(len(ids) + 1):
                points = model.points(c, posts, dict.fromkeys(ids[:n], True))
                assert 0 <= points <= c["max"] and points * 2 == int(points * 2)
        if c["soort"] == "niveaus":
            assert model.points(c, posts, {"level": 99}) is None


def lists(**days):
    return ScoringModel.parse(with_posts(YAML, **days), "prompt")


@pytest.mark.parametrize("day,category,names", [
    (1, "junioren", "1JSV 2JS 3JSV"), (1, "senioren", "1JSV 2JS 3JSV"), (1, "veteranen", "1JSV 3JSV 4V"),
    (2, "junioren", "5JSV 6JS 7JSV"), (2, "senioren", "5JSV 6JS 7JSV"), (2, "veteranen", "5JSV 6V 7JSV")])
def test_letters_say_which_category_comes_to_a_post(day, category, names):
    assert lists().posts(day, category) == names.split()


@pytest.mark.parametrize("post,visitors", [
    ("2J", "j"), ("2S", "s"), ("2V", "v"), ("2JS", "js"), ("2JV", "jv"), ("2SV", "sv"), ("2VSJ", "jsv"), ("2js", "js"), ("Post 2JS", "js"), ("2", "jsv"), ("Post 2", "jsv")])
def test_every_combination_of_letters(post, visitors):
    model = lists(day1=f"1JSV, {post}")
    assert "".join(c[0] for c in model.categories if len(model.posts(1, c)) == 2) == visitors
    assert {name for c in model.categories for name in model.posts(1, c)} == {"1JSV", "Post 2" if post == "2" else post}


@pytest.mark.parametrize("post,name", [("Post Molen", "Post Molen"), ("Kerk", "Kerk"), ("2b", "2b"), ("Brug JSV", "Brug JSV")])
def test_a_name_without_category_letters_is_for_everyone(post, name):
    model = lists(day1=f"1JSV, {post}")
    assert all(model.posts(1, c) == ["1JSV", name] for c in model.categories)


@pytest.mark.parametrize("day1,message", [
    ("1JSV, 2JX", "Post 2JX: geen categorie heeft de letter X"), ("1JSV, 2S, 2SV", "voor senioren dubbel"), ("1JSV, 2, 2JS", "voor junioren dubbel"), ("Post 1, 1V", "voor veteranen dubbel"), ("1JSV, {a: b}", "lijst met posten"), ("1SV, 2V", "waar junioren komen")])
def test_wrong_posts_are_refused(day1, message):
    with pytest.raises(ModelError, match=message):
        lists(day1=day1)


def test_posts_must_be_a_list():
    with pytest.raises(ModelError, match="lijst met posten"):
        parse("1: [Post 1, Post 2, Post 3, Post 4]", "1: Post 1")


def test_an_own_list_for_a_category_wins():
    model = ScoringModel.parse(with_posts(YAML).replace("posten:\n", "posten_per_categorie:\n  veteranen: {1: [1, 2JS, Kerk]}\nposten:\n", 1), "prompt")
    assert model.posts(1, "veteranen") == ["Post 1", "2JS", "Kerk"] and len(model.posts(1, "senioren")) == 3 and len(model.posts(2, "veteranen")) == 3


def test_a_post_for_others_does_not_make_scores_outdated():
    before, after = lists(day1="1JSV, 2JS, 3V"), lists(day1="1JSV, 2JS")
    assert before.fingerprint("verslag", 1, "junioren") == after.fingerprint("verslag", 1, "junioren")
    assert before.ai_fingerprint(1, "junioren") == after.ai_fingerprint(1, "junioren")
    assert before.fingerprint("verslag", 1, "veteranen") != after.fingerprint("verslag", 1, "veteranen")


def test_rounding_to_half_points():
    assert [half(x) for x in (0.24, 0.25, 0.74, 0.75, 7.5)] == [0, 0.5, 0.5, 1, 7.5]


@pytest.mark.parametrize("old,new,message", [
    ("maximum: {1: 30, 2: 20}", "maximum: {1: 31, 2: 20}", "samen 30 punten"),
    ("max: {1: 5}", "max: {1: 6}", "samen niet 6"),
    ("max: {1: 2, 2: 2}", "max: {1: 3, 2: 2}", "oplopen van 0 tot 3"),
    ("- id: verslag", "- id: introductie", "dubbel"),
    ("beoordelaar: mens", "beoordelaar: ai", "vrij criterium"),
    ('tekst: "De volgorde is grotendeels te volgen, maar delen staan door elkaar of missen"', "tekst: Een deel, maar niet alles", "aanhalingstekens"),
    ("standaard: {1: 0, 2: 0}", "standaard: {1: 99, 2: 0}", "0 tot 20"),
    ("naam: Winterhike", "naam: [Winterhike", "geldige YAML"),
    ("soort: vrij", "soort: iets", "'soort'"),
])
def test_invalid_models_are_rejected(old, new, message):
    with pytest.raises(ModelError, match=message):
        parse(old, new)


def test_versions_are_kept_and_only_changed_criteria_change_fingerprint():
    first = scoring.active()
    assert scoring.save_version(YAML, first.prompt, "admin", "") is None
    scoring.save_version(YAML.replace("Vertelt wie ze zijn", "Vertelt precies wie ze zijn"), first.prompt, "admin", "scherper")
    second = scoring.active()
    assert second.id == first.id + 1 and db.value("SELECT COUNT(*) FROM scoring_versions") == 2
    assert first.fingerprint("introductie", 1, "junioren") != second.fingerprint("introductie", 1, "junioren")
    assert first.fingerprint("verslag", 1, "junioren") == second.fingerprint("verslag", 1, "junioren")
    assert first.ai_fingerprint(1, "junioren") != second.ai_fingerprint(1, "junioren")


def test_sketches_and_assignments_come_on_top():
    model = parse("schetsen:\n  standaard: {1: 0, 2: 0}", "schetsen:\n  standaard: {1: 2, 2: 0}\n  veteranen: {1: 1}")
    assert [i["id"] for i in model.items(1, "junioren")] == ["schets_1", "schets_2"]
    assert [i["id"] for i in model.items(1, "veteranen")] == ["schets_1"]
    assert model.maximum(1) == 30


@pytest.mark.parametrize("listed,names", [
    ("[Kerktoren, Schets van de brug, 7]", ["Schets Kerktoren", "Schets van de brug", "Schets 7"]), ("2", ["Schets 1", "Schets 2"]), ("geen", []), ("0", [])])
def test_sketches_by_name_number_or_none(listed, names):
    model = parse("schetsen:\n  standaard: {1: 0, 2: 0}", f"schetsen:\n  standaard: {{1: {listed}, 2: 0}}")
    assert [i["naam"] for i in model.items(1, "junioren")] == names
    assert model.is_listed("schetsen", 1, "junioren") == (listed != "0") and not model.is_listed("schetsen", 2, "junioren")


@pytest.mark.parametrize("listed", ["[]", "ja", "-1", "21", "[Kerk, kerk]", "['']", "[{a: b}]", "[" + "x" * 81 + "]", "", "[" + ", ".join(map(str, range(21))) + "]"])
def test_wrong_lists_of_sketches_are_refused(listed):
    with pytest.raises(ModelError, match="schetsen voor dag 1"):
        parse("schetsen:\n  standaard: {1: 0, 2: 0}", f"schetsen:\n  standaard: {{1: {listed}, 2: 0}}")


@pytest.mark.parametrize("extra,message", [("  veteraan: {1: 1}", "veteraan"), ("  junioren: {3: 1}", "alleen dag 1 en 2"), ("  junioren: [1]", "verkeerde plek")])
def test_typing_mistakes_in_the_lists_are_refused_when_saving(extra, message):
    text = YAML.replace("schetsen:\n", f"schetsen:\n{extra}\n", 1)
    with pytest.raises(ModelError, match=message):
        scoring.save_version(text, "prompt", "admin", "")
    assert db.value("SELECT COUNT(*) FROM scoring_versions") == 1


def test_an_empty_key_does_not_break_the_fingerprint():
    model = parse("    naam: Chronologische volgorde\n", "    naam: Chronologische volgorde\n    onderdelen:\n")
    assert model.fingerprint("chronologisch", 1, "junioren") == parse().fingerprint("chronologisch", 1, "junioren")


def test_texts_for_the_infocheck_do_not_make_scores_outdated():
    plain, other = parse(), parse("van welke scoutinggroep jullie zijn", "jullie groep")
    assert plain.fingerprint("introductie", 1, "junioren") == other.fingerprint("introductie", 1, "junioren")
    assert plain.ai_fingerprint(1, "junioren") == other.ai_fingerprint(1, "junioren")
    renamed = parse("schetsen:\n  standaard: {1: 0, 2: 0}", "schetsen:\n  standaard: {1: [Kerk], 2: 0}")
    again = parse("schetsen:\n  standaard: {1: 0, 2: 0}", "schetsen:\n  standaard: {1: [Molen], 2: 0}")
    assert renamed.fingerprint("schets_1", 1, "junioren") != again.fingerprint("schets_1", 1, "junioren")
    assert len({m.ai_fingerprint(1, "junioren") for m in (plain, renamed, again)}) == 3


def test_answer_schema_never_asks_the_ai_for_points_of_layout_or_items():
    model = parse("schetsen:\n  standaard: {1: 0, 2: 0}", "schetsen:\n  standaard: {1: [Kerk], 2: 0}")
    assert set(model.answer_schema(1, "junioren")["properties"]["infocheck"]["properties"]) == {"schets_1", "reason", "doubt"}
    assert "infocheck" not in model.answer_schema(2, "junioren")["properties"]
    schema = parse().answer_schema(1, "junioren")
    assert set(schema["properties"]) == {"introductie", "verslag", "chronologisch", "opdrachten_in_blog", "suspicious"}
