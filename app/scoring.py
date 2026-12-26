"""Scoring model: validation, points, versions and the answer format for the AI.

All points are calculated here on the server. The AI and the judges only say which parts are present.
"""
import hashlib
import json
import math
import re
from datetime import datetime
from functools import lru_cache

import yaml

from . import db
from .settings import settings

DAYS = (1, 2)
ITEM_MAX = 10  # article 11: at most 10 points per sketch and per assignment
KINDS = ("onderdelen", "per_post", "niveaus", "vrij")


class ModelError(ValueError):
    """Dutch message that tells the admin what is wrong in the scoring model."""


def half(number: float) -> float:
    return math.floor(number * 2 + 0.5) / 2


def _need(condition, message):
    if not condition:
        raise ModelError(message)


def _is_points(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and value * 2 == int(value * 2)


def _parts(criterion):
    levels = criterion.get("niveaus") or []
    return [*(criterion.get("onderdelen") or []), *(level for group in (levels.values() if isinstance(levels, dict) else [levels]) for level in group)]


class ScoringModel:
    def __init__(self, raw: dict, prompt: str, version_id: int = 0):
        self.raw, self.prompt, self.id = raw, prompt, version_id
        self._validate()

    @classmethod
    def parse(cls, text: str, prompt: str, version_id: int = 0):
        try:
            raw = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            raise ModelError("Het scoringsmodel is geen geldige YAML" + (f" (regel {mark.line + 1})." if mark else ".")) from None
        _need(isinstance(raw, dict), "Het scoringsmodel is leeg of heeft een verkeerde vorm.")
        try:
            return cls(raw, prompt, version_id)
        except ModelError:
            raise
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ModelError(f"In het scoringsmodel ontbreekt iets of staat iets op de verkeerde plek: {exc}") from None

    def _validate(self):
        raw = self.raw
        _need(self.prompt.strip(), "De prompt mag niet leeg zijn.")
        _need(raw.get("categorieen"), "Vul minstens één categorie in bij 'categorieen'.")
        self.categories = list(raw["categorieen"])
        self.diff_threshold = float(raw.get("verschil_drempel", 3))
        try:
            self.day2_from = datetime.fromisoformat(str(raw["dag2_vanaf"]))
        except (KeyError, ValueError):
            raise ModelError("Vul bij 'dag2_vanaf' een datum en tijd in, zoals 2026-12-29T06:00.") from None
        for day in DAYS:
            for category in self.categories:
                posts = self.posts(day, category)
                _need(isinstance(posts, list) and 0 < len(posts) <= 20, f"Vul 1 tot 20 posten in voor dag {day}.")
                for group in ("schetsen", "opdrachten"):
                    count = self._count(group, day, category)
                    _need(isinstance(count, int) and 0 <= count <= 20, f"Het aantal {group} voor dag {day} moet 0 tot 20 zijn.")
        seen = set()
        for criterion in raw["criteria"]:
            key, name = criterion["id"], criterion["naam"]
            _need(re.fullmatch(r"[a-z][a-z0-9_]{1,30}", str(key)), f"De id '{key}' mag alleen kleine letters, cijfers en _ bevatten.")
            _need(key not in seen and not key.startswith(("schets_", "opdracht_")), f"De id '{key}' is dubbel of niet toegestaan.")
            seen.add(key)
            for part in _parts(criterion):
                extra = set(part) - {"id", "tekst", "punten", "kort"}
                _need(not extra, f"{name}: onbekende tekst '{', '.join(map(str, extra))}'. Zet een tekst met een komma tussen aanhalingstekens.")
            _need(criterion["soort"] in KINDS, f"{name}: 'soort' moet een van deze zijn: {', '.join(KINDS)}.")
            _need(criterion["beoordelaar"] in ("ai", "mens"), f"{name}: 'beoordelaar' moet ai of mens zijn.")
            _need(criterion["soort"] != "vrij" or criterion["beoordelaar"] == "mens",
                  f"{name}: een vrij criterium heeft geen vaste niveaus en kan alleen door mensen worden beoordeeld.")
            for day, maximum in criterion["max"].items():
                _need(day in DAYS and _is_points(maximum) and maximum > 0, f"{name}: het maximum voor dag {day} klopt niet.")
                if criterion["soort"] in ("onderdelen", "per_post"):
                    ids = [part["id"] for part in criterion["onderdelen"]]
                    _need(ids and len(set(ids)) == len(ids) and all(re.fullmatch(r"[a-z][a-z0-9]{1,20}", i) for i in ids),
                          f"{name}: elk onderdeel heeft een eigen id nodig met alleen kleine letters en cijfers.")
                if criterion["soort"] == "onderdelen":
                    _need(all(_is_points(p["punten"]) for p in criterion["onderdelen"]), f"{name}: punten zijn hele of halve getallen.")
                    _need(sum(p["punten"] for p in criterion["onderdelen"]) == maximum,
                          f"{name}: de punten van de onderdelen zijn samen niet {maximum}.")
                if criterion["soort"] == "niveaus":
                    points = [level["punten"] for level in self._levels(criterion, day)]
                    _need(points == sorted(set(points)) and points[0] == 0 and points[-1] == maximum and all(map(_is_points, points)),
                          f"{name}: de niveaus voor dag {day} moeten oplopen van 0 tot {maximum}.")
        for day in DAYS:
            total = sum(c["max"] for c in self.criteria(day))
            _need(total == raw["maximum"][day], f"De criteria voor dag {day} zijn samen {total:g} punten, maar het maximum is {raw['maximum'][day]}.")

    @staticmethod
    def _levels(criterion, day):
        levels = criterion["niveaus"]
        return levels[day] if isinstance(levels, dict) else levels

    def _count(self, group, day, category):
        table = self.raw.get(group) or {}
        return {**(table.get("standaard") or {}), **(table.get(category) or {})}.get(day, 0)

    def posts(self, day, category) -> list[str]:
        special = (self.raw.get("posten_per_categorie") or {}).get(category) or {}
        return special.get(day) or self.raw["posten"][day]

    def criteria(self, day) -> list[dict]:
        found = []
        for c in self.raw["criteria"]:
            if day in c["max"]:
                found.append({"id": c["id"], "naam": c["naam"], "soort": c["soort"], "ai": c["beoordelaar"] == "ai",
                              "uitleg": c.get("uitleg", ""), "artikel11": bool(c.get("artikel11")), "max": c["max"][day], "onderdelen": c.get("onderdelen", []),
                              "niveaus": self._levels(c, day) if c["soort"] == "niveaus" else []})
        return found

    def items(self, day, category) -> list[dict]:
        """Sketches and assignments: judge-only, on top of the blog points."""
        return [{"id": f"{key}_{n}", "naam": f"{name} {n}", "max": ITEM_MAX, "groep": group}
                for group, key, name in (("schetsen", "schets", "Schets"), ("opdrachten", "opdracht", "Opdracht"))
                for n in range(1, self._count(group, day, category) + 1)]

    def maximum(self, day) -> float:
        return self.raw["maximum"][day]

    def category_for(self, number: int) -> str | None:
        first = str(number)[0]
        return next((name for name, c in self.raw["categorieen"].items() if str(c.get("eerste_cijfer")) == first), None)

    def default_url(self, number: int, category: str) -> str:
        pattern, info = self.raw.get("url_patroon") or "", self.raw["categorieen"].get(category) or {}
        return pattern.replace("{letter}", str(info.get("letter", ""))).replace("{nummer}", str(number))

    def check_ids(self, criterion, posts) -> list[str]:
        if criterion["soort"] == "onderdelen":
            return [part["id"] for part in criterion["onderdelen"]]
        if criterion["soort"] == "per_post":
            return [f"post{n}_{part['id']}" for n in range(1, len(posts) + 1) for part in criterion["onderdelen"]]
        return []

    def points(self, criterion, posts, checks: dict) -> float | None:
        """Points that follow from the ticked parts or the chosen level. None when nothing can be calculated."""
        if criterion["soort"] == "onderdelen":
            return float(sum(p["punten"] for p in criterion["onderdelen"] if checks.get(p["id"])))
        if criterion["soort"] == "per_post":
            ids = self.check_ids(criterion, posts)
            return min(float(criterion["max"]), half(criterion["max"] * sum(bool(checks.get(i)) for i in ids) / len(ids)))
        if criterion["soort"] == "niveaus" and checks.get("level") in [n["punten"] for n in criterion["niveaus"]]:
            return float(checks["level"])
        return None

    def fingerprint(self, key, day, category) -> str:
        """Changes when anything that influences this score changes."""
        criterion = next((c for c in self.criteria(day) if c["id"] == key), None)
        parts = [criterion or ITEM_MAX]
        if criterion and criterion["soort"] == "per_post":
            parts.append(self.posts(day, category))
        return _digest(parts)

    def ai_fingerprint(self, day, category) -> str:
        return _digest([self.prompt, [c for c in self.criteria(day) if c["ai"]], self.posts(day, category)])

    def answer_schema(self, day, category) -> dict:
        def obj(properties):
            return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
        properties = {}
        for c in self.criteria(day):
            if not c["ai"]:
                continue
            if c["soort"] == "niveaus":
                fields = {"level": {"type": "number", "enum": [n["punten"] for n in c["niveaus"]]}, "quote": {"type": "string"}}
            else:
                check = obj({"present": {"type": "boolean"}, "quote": {"type": "string"}})
                fields = {i: check for i in self.check_ids(c, self.posts(day, category))}
            properties[c["id"]] = obj({**fields, "reason": {"type": "string"}, "doubt": {"type": "boolean"}})
        properties["suspicious"] = obj({"found": {"type": "boolean"}, "quote": {"type": "string"}})
        return obj(properties)


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


@lru_cache(maxsize=32)
def _load(version_id: int, _generation: int) -> ScoringModel:
    found = db.row("SELECT * FROM scoring_versions WHERE id=?", version_id)
    return ScoringModel.parse(found["model_yaml"], found["prompt"], version_id)


def active() -> ScoringModel:
    return _load(db.value("SELECT MAX(id) FROM scoring_versions"), db._generation)


def seed():
    """Store the config files as version 1. Later changes are made in /admin."""
    if db.value("SELECT COUNT(*) FROM scoring_versions"):
        return
    text = (settings.config_dir / "scoring.yaml").read_text(encoding="utf-8")
    prompt = (settings.config_dir / "prompt.md").read_text(encoding="utf-8")
    ScoringModel.parse(text, prompt)
    with db.tx() as c:
        c.execute("INSERT INTO scoring_versions(model_yaml,prompt,created_at,created_by,note) VALUES(?,?,?,?,?)",
                  (text, prompt, db.now(), "systeem", "Uit het configuratiebestand"))


def save_version(text: str, prompt: str, username: str, note: str) -> int | None:
    """Validate and store a new version. Returns None when nothing changed."""
    text, prompt = text.replace("\r\n", "\n"), prompt.replace("\r\n", "\n")
    ScoringModel.parse(text, prompt)
    current = db.row("SELECT * FROM scoring_versions ORDER BY id DESC LIMIT 1")
    if (current["model_yaml"].strip(), current["prompt"].strip()) == (text.strip(), prompt.strip()):
        return None
    with db.tx() as c:
        new = c.execute("INSERT INTO scoring_versions(model_yaml,prompt,created_at,created_by,note) VALUES(?,?,?,?,?)",
                        (text, prompt, db.now(), username, note)).lastrowid
        db.audit(username, "scoringsmodel gewijzigd", field="versie", old=current["id"], new=new, reason=note)
    return new
