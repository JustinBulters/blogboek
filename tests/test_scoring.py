import pytest

from app import db, scoring
from app.scoring import ModelError, ScoringModel, half
from app.settings import settings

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


def test_answer_schema_never_asks_the_ai_for_layout_or_items():
    schema = parse().answer_schema(1, "junioren")
    assert set(schema["properties"]) == {"introductie", "verslag", "chronologisch", "opdrachten_in_blog", "suspicious"}
