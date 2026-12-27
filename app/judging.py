"""Judging: overview, claims, saving and confirming scores."""
import json
import re
from urllib.parse import urlsplit

from . import days, db, scoring, security
from .settings import settings

FLAGS = {
    "onleesbaar": "Niet leesbaar", "twijfel": "Twijfel", "verschil": "Verschil", "citaat": "Citaat niet gevonden",
    "instructie": "Verdachte tekst", "verouderd": "Verouderde score", "adres": "Adres wijkt af", "ai_mislukt": "AI mislukt",
    "geen_dag1": "Geen dag 1 om mee te vergelijken",
    "dag1_gemist": "Later bericht van dag 1", "dag2_opnieuw": "Dag 2 opnieuw lezen", "gemengd": "Dag 1 en 2 in één bericht", "weg": "Bericht van dag 1 is weg",
    "datum": "Datum klopt misschien niet", "over_dag1": "Gaat over dag 1",
    "weinig_tekst": "Weinig tekst", "kopie_dag1": "Tekst van dag 1 herhaald",
}
STATUS = {
    "bevestigd": "Bevestigd", "geclaimd": "Wordt beoordeeld", "bezig": "Blog wordt gelezen", "ai": "AI is bezig",
    "open": "Te beoordelen", "leeg": "Nog leeg", "onleesbaar": "Niet leesbaar", "wacht": "Wacht op momentopname",
    "geen_adres": "Geen adres",
}


class JudgeError(Exception):
    """Dutch message; `fields` holds messages per score field."""

    def __init__(self, message, fields=None):
        super().__init__(message)
        self.fields = fields or {}


OWN = "_own"  # kept with the ticks of a draft: which of them the judge changed


def ticks(saved) -> dict:
    """The saved ticks, or the chosen level, of one score."""
    return {key: val for key, val in json.loads(saved["checks"]).items() if key != OWN}


def own(saved, confirmed=False) -> list | None:
    """Which ticks the judge changed. None: all of it is the judge's, because it is confirmed or because there are only points."""
    checks = json.loads(saved["checks"])
    return None if confirmed or not checks else checks.get(OWN, [])


def _changed(told, ids, before) -> list[str]:
    """The page tells which ticks the judge changed. What it does not mention stays a proposal, unless an earlier draft had it."""
    earlier = own(before) if before else []
    return [i for i in ids if i in (earlier or []) or isinstance(told, list) and i in told]


def _nl(points) -> str:
    return f"{points:g}".replace(".", ",")


def add_pair(number: int, category: str | None, url: str, username: str):
    """Create or update a pair. Returns (pair id, 'nieuw' | 'gewijzigd' | 'gelijk')."""
    from .readers import normalise_url
    from .safe_http import FetchError
    model = scoring.active()
    if not 1 <= number <= 99999:
        raise JudgeError("Het koppelnummer klopt niet.")
    existing = db.row("SELECT * FROM pairs WHERE number=?", number)
    category = (category or "").strip().lower() or (existing["category"] if existing else model.category_for(number)) or ""
    if category not in model.categories:
        raise JudgeError(f"Kies een categorie: {', '.join(model.categories)}.")
    try:
        url = normalise_url(url) or (existing["url"] if existing else "")
    except FetchError as exc:
        raise JudgeError(str(exc)) from None
    with db.tx() as c:
        if existing is None:
            pair_id = c.execute("INSERT INTO pairs(number,category,url,created_at) VALUES(?,?,?,?)", (number, category, url, db.now())).lastrowid
            db.audit(username, "koppel toegevoegd", number, field="adres", new=url)
            return pair_id, "nieuw"
        if (existing["category"], existing["url"]) == (category, url):
            return existing["id"], "gelijk"
        if existing["category"] != category and c.execute("SELECT 1 FROM pair_days WHERE pair_id=? AND confirmed_at IS NOT NULL", (existing["id"],)).fetchone():
            raise JudgeError(f"Koppel {number} heeft al een bevestigde score. Heropen die voordat je de categorie wijzigt.")
        c.execute("UPDATE pairs SET category=?, url=?, check_status='', check_message='', checked_at=NULL WHERE id=?", (category, url, existing["id"]))
        db.audit(username, "koppel gewijzigd", number, field="adres", old=existing["url"], new=url)
        return existing["id"], "gewijzigd"


def _current_runs(day, model):
    """Latest AI runs per snapshot that belong to the active scoring model and AI model."""
    prints = {category: model.ai_fingerprint(day, category) for category in model.categories}
    found = {}
    for run in db.rows("SELECT r.*, p.category FROM ai_runs r JOIN snapshots s ON s.id=r.snapshot_id JOIN pairs p ON p.id=s.pair_id "
                       "JOIN pair_days d ON d.pair_id=p.id AND d.day=s.day AND d.snapshot_id=s.id WHERE s.day=? AND r.model=? "
                       "ORDER BY r.force_no, r.run_no", day, settings.model_label):
        if run["fingerprint"] == prints.get(run["category"]):
            found.setdefault(run["snapshot_id"], {})[run["run_no"]] = run
    return found


def _wrong_address(model, pair, counts):
    if not pair["url"]:
        return False
    host = urlsplit(pair["url"]).hostname or ""
    pattern = urlsplit(model.raw.get("url_patroon") or "").netloc
    if counts.get(pair["url"], 0) > 1:
        return True
    if not pattern:
        return False
    regex = re.escape(pattern).replace(r"\{letter\}", "[a-z]").replace(r"\{nummer\}", r"\d+")
    expected = urlsplit(model.default_url(pair["number"], pair["category"])).hostname
    return bool(re.fullmatch(regex, host)) and host != expected


def overview(day: int) -> list[dict]:
    model = scoring.active()
    runs = _current_runs(day, model)
    scores: dict = {}
    for s in db.rows("SELECT * FROM scores WHERE day=?", day):
        scores.setdefault(s["pair_id"], {})[s["key"]] = s
    pairs = db.rows("SELECT p.*, d.snapshot_id, d.read_status, d.read_message, d.claimed_by, d.confirmed_by, d.confirmed_at, d.remark, "
                    "u.name AS claimer, s.taken_at, s.warnings, s.sha256, s.source FROM pairs p LEFT JOIN pair_days d ON d.pair_id=p.id AND d.day=? "
                    "LEFT JOIN users u ON u.id=d.claimed_by LEFT JOIN snapshots s ON s.id=d.snapshot_id ORDER BY p.number", day)
    counts: dict = {}
    for p in pairs:
        counts[p["url"]] = counts.get(p["url"], 0) + 1
    issues = days.issues()
    return [_summary(day, model, p, runs.get(p["snapshot_id"], {}), scores.get(p["id"], {}), counts, issues.get(p["id"], days.NOTHING)) for p in pairs]


def _summary(day, model, p, runs, saved, counts, issues):
    done = [r for r in runs.values() if r["status"] == "done"]
    busy = any(r["status"] in ("queued", "running") for r in runs.values())
    flags = set(json.loads(p["warnings"] or "[]"))
    for run in done:
        flags |= set(json.loads(run["flags"]))
    if len(done) == 2 and abs(done[0]["total"] - done[1]["total"]) > model.diff_threshold:
        flags.add("verschil")
    if any(r["status"] == "failed" for r in runs.values()):
        flags.add("ai_mislukt")
    if p["read_status"] == "onleesbaar" or (p["check_status"] == "fout" and not p["snapshot_id"]):
        flags.add("onleesbaar")
    if _wrong_address(model, p, counts):
        flags.add("adres")
    # On both days: often day 1 has to be read again, and day 2 shows why.
    flags |= {flag for flag, key in (("dag1_gemist", "missed"), ("datum", "odd"), ("gemengd", "mixed")) if issues[key]}
    flags |= {"weg"} if day == 1 and issues["gone"] else {"dag2_opnieuw"} if day == 2 and issues["redo"] else set()
    criteria, items = model.criteria(day), model.items(day, p["category"])
    keys = [c["id"] for c in criteria] + [i["id"] for i in items]
    live = {k: s for k, s in saved.items() if k in keys}
    outdated = any(s["fingerprint"] != model.fingerprint(k, day, p["category"]) or s["snapshot_id"] != p["snapshot_id"] for k, s in live.items())
    if outdated or (p["confirmed_at"] and set(keys) - set(live)):
        flags.add("verouderd")
    if p["confirmed_at"]:
        status = "bevestigd"
    elif p["claimed_by"]:
        status = "geclaimd"
    elif p["read_status"] == "bezig":
        status = "bezig"
    elif not p["snapshot_id"]:
        status = "onleesbaar" if "onleesbaar" in flags else "wacht" if p["url"] else "geen_adres"
    elif p["read_status"] == "leeg":
        status = "leeg"
    elif busy and not live:
        status = "ai"
    else:
        status = "open"
    proposal = {c["id"]: propose(model, c, model.posts(day, p["category"]), done) for c in criteria if c["ai"]}
    values = {k: live[k]["value"] if k in live else (proposal.get(k) or {}).get("value") for k in keys}
    blog = [values[c["id"]] for c in criteria]
    return {
        "id": p["id"], "number": p["number"], "category": p["category"], "url": p["url"], "day": day, "status": status,
        "status_label": STATUS[status], "flags": [f for f in FLAGS if f in flags], "claimer": p["claimer"], "claimed_by": p["claimed_by"],
        "message": p["read_message"] or (p["check_message"] if p["check_status"] == "fout" else ""), "check_message": p["check_message"],
        "snapshot_id": p["snapshot_id"], "taken_at": p["taken_at"], "sha256": p["sha256"], "source": p["source"],
        "confirmed_by": p["confirmed_by"], "confirmed_at": p["confirmed_at"], "remark": p["remark"] or "",
        "values": values, "saved": live, "points": sum(v for v in blog if v is not None) if any(v is not None for v in blog) else None,
        "complete": all(v is not None for v in blog), "max": model.maximum(day),
        "item_points": {g: sum(values[i["id"]] or 0 for i in items if i["groep"] == g) for g in ("schetsen", "opdrachten")},
        "item_max": {g: sum(i["max"] for i in items if i["groep"] == g) for g in ("schetsen", "opdrachten")},
        "runs": done, "proposal": proposal, "issues": issues,
    }


def propose(model, criterion, posts, runs):
    """Careful combination of the AI runs: only what every run saw. Differences are shown to the judge."""
    answers = [json.loads(r["result"]).get(criterion["id"]) for r in runs]
    answers = [a for a in answers if a]
    if not answers:
        return None
    if criterion["soort"] == "niveaus":
        checks = {"level": min(a["checks"]["level"] for a in answers)}
    else:
        checks = {i: all(a["checks"].get(i) for a in answers) for i in model.check_ids(criterion, posts)}
    points = [a["points"] for a in answers]
    return {"checks": checks, "value": model.points(criterion, posts, checks), "low": min(points + [model.points(criterion, posts, checks)]),
            "high": max(points), "answers": answers}


class UnknownPair(JudgeError):
    pass


def pair_by_number(number):
    found = db.row("SELECT * FROM pairs WHERE number=?", number)
    if found is None:
        raise UnknownPair(f"Koppel {number} staat niet in de lijst.")
    return found


def _state(c, pair_id, day):
    c.execute("INSERT OR IGNORE INTO pair_days(pair_id,day) VALUES(?,?)", (pair_id, day))
    return c.execute("SELECT d.*, u.name AS claimer FROM pair_days d LEFT JOIN users u ON u.id=d.claimed_by WHERE d.pair_id=? AND d.day=?",
                     (pair_id, day)).fetchone()


def claim(number, day, user):
    pair = pair_by_number(number)
    with db.tx() as c:
        state = _state(c, pair["id"], day)
        if state["claimed_by"] not in (None, user["id"]):
            raise JudgeError(f"{state['claimer']} is al bezig met koppel {number}.")
        if state["confirmed_at"]:
            raise JudgeError(f"Koppel {number} is al bevestigd. Heropen de beoordeling om iets te wijzigen.")
        if state["claimed_by"] is None:
            c.execute("UPDATE pair_days SET claimed_by=?, claimed_at=? WHERE pair_id=? AND day=?", (user["id"], db.now(), pair["id"], day))
            db.audit(user["username"], "geclaimd", number, day)


def release(number, day, user):
    pair = pair_by_number(number)
    with db.tx() as c:
        state = _state(c, pair["id"], day)
        if state["claimed_by"] is None:
            return
        if state["claimed_by"] != user["id"] and user["role"] not in security.ADMINS:
            raise JudgeError("Alleen een beheerder kan de claim van iemand anders vrijgeven.")
        c.execute("UPDATE pair_days SET claimed_by=NULL, claimed_at=NULL WHERE pair_id=? AND day=?", (pair["id"], day))
        db.audit(user["username"], "claim vrijgegeven", number, day, old=state["claimer"])


def next_open(day):
    """Number of the first pair that is ready to judge, longest waiting first."""
    ready = [p for p in overview(day) if p["status"] == "open"]
    return min(ready, key=lambda p: (p["taken_at"] or "", p["number"]))["number"] if ready else None


def reopen(number, day, user, reason):
    pair = pair_by_number(number)
    if len(reason.strip()) < 5:
        raise JudgeError("Geef een korte reden voor het heropenen.")
    with db.tx() as c:
        state = _state(c, pair["id"], day)
        if not state["confirmed_at"]:
            raise JudgeError("Deze beoordeling is niet bevestigd.")
        if user["role"] not in security.ADMINS and state["confirmed_by"] != user["username"]:
            raise JudgeError("Alleen een beheerder of degene die bevestigde kan heropenen.")
        c.execute("UPDATE pair_days SET confirmed_at=NULL, confirmed_by=NULL, claimed_by=?, claimed_at=? WHERE pair_id=? AND day=?",
                  (user["id"], db.now(), pair["id"], day))
        db.audit(user["username"], "heropend", number, day, reason=reason.strip()[:300])


def save(number, day, user, data: dict, confirm=False) -> dict:
    """Validate and store the scores of one pair and day. Only the claimer may do this."""
    model, pair = scoring.active(), pair_by_number(number)
    if data.get("version") != model.id:
        raise JudgeError("Het scoringsmodel is intussen gewijzigd. Vernieuw de pagina.")
    scores = data.get("scores")
    if not isinstance(scores, dict) or not all(isinstance(v, dict) for v in scores.values()):
        raise JudgeError("De aanvraag klopt niet. Vernieuw de pagina.")
    posts = model.posts(day, pair["category"])
    fields = [(c, True) for c in model.criteria(day)] + [(i, False) for i in model.items(day, pair["category"])]
    with db.tx() as c:
        state = _state(c, pair["id"], day)
        if state["confirmed_at"]:
            raise JudgeError("Deze beoordeling is al bevestigd.")
        if state["claimed_by"] != user["id"]:
            raise JudgeError(f"{state['claimer']} is bezig met dit koppel." if state["claimer"] else "Claim dit koppel eerst.")
        if data.get("snapshot") != state["snapshot_id"]:
            raise JudgeError("Er is een nieuwe momentopname. Vernieuw de pagina.")
        runs = [r for r in _current_runs(day, model).get(state["snapshot_id"], {}).values() if r["status"] == "done"]
        old = {s["key"]: s for s in c.execute("SELECT * FROM scores WHERE pair_id=? AND day=?", (pair["id"], day))}
        errors, writes = {}, []
        for field, is_criterion in fields:
            key, given = field["id"], scores.get(field["id"], {})
            points, reason = given.get("value"), str(given.get("reason") or "").strip()[:500]
            if points is None:
                if confirm:
                    errors[key] = "Vul de punten in."
                writes.append((key, None, {}, "", None, None))
                continue
            if isinstance(points, bool) or not isinstance(points, (int, float)) or not 0 <= points <= field["max"] or points * 2 != int(points * 2):
                errors[key] = f"Geef 0 tot {_nl(field['max'])} punten, in hele of halve punten."
                continue
            checks, low, high = {}, None, None
            if is_criterion and field["soort"] != "vrij":
                raw = given.get("checks") if isinstance(given.get("checks"), dict) else {}
                checks = {i: raw.get(i) is True for i in model.check_ids(field, posts)}
                if field["soort"] == "niveaus" and raw.get("level") in [n["punten"] for n in field["niveaus"]]:
                    checks = {"level": raw["level"]}
                computed = model.points(field, posts, checks)
                proposal = propose(model, field, posts, runs) if field["ai"] else None
                if proposal:
                    low, high = proposal["low"], proposal["high"]
                if len(reason) < 5:
                    if proposal and not low <= points <= high:
                        errors[key] = "Je wijkt af van de AI. Geef een korte reden."
                    elif computed is not None and points != computed:
                        errors[key] = f"De aangevinkte onderdelen geven {_nl(computed)} punten. Geef een korte reden voor het verschil."
                if not confirm:  # 'Bewaar' also sends what nobody looked at, so remember what the judge did
                    before = old.get(key)
                    valid = before and (before["snapshot_id"], before["fingerprint"]) == (state["snapshot_id"], model.fingerprint(key, day, pair["category"]))
                    ids = ["level"] if field["soort"] == "niveaus" else list(checks)
                    checks = {**checks, OWN: _changed(given.get("changed"), ids, before if valid else None)}
            writes.append((key, float(points), checks, reason, low, high))
        remark = str(data.get("remark") or "").strip()[:1000]
        if confirm and not state["snapshot_id"] and len(remark) < 5:
            errors["remark"] = "Er is geen momentopname. Schrijf op waar je je beoordeling op baseert."
        if errors:
            raise JudgeError("Nog niet alles klopt. Kijk bij de gemarkeerde onderdelen.", errors)
        for key, points, checks, reason, low, high in writes:
            before = old.get(key)
            if points is None:
                if before:
                    c.execute("DELETE FROM scores WHERE pair_id=? AND day=? AND key=?", (pair["id"], day, key))
                    db.audit(user["username"], "score gewist", number, day, key, _nl(before["value"]))
                continue
            c.execute("INSERT INTO scores(pair_id,day,key,value,checks,reason,ai_low,ai_high,version_id,fingerprint,snapshot_id,updated_by,updated_at) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(pair_id,day,key) DO UPDATE SET value=excluded.value, checks=excluded.checks, "
                      "reason=excluded.reason, ai_low=excluded.ai_low, ai_high=excluded.ai_high, version_id=excluded.version_id, "
                      "fingerprint=excluded.fingerprint, snapshot_id=excluded.snapshot_id, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                      (pair["id"], day, key, points, db.dumps(checks), reason, low, high, model.id, model.fingerprint(key, day, pair["category"]),
                       state["snapshot_id"], user["username"], db.now()))
            if before is None or (before["value"], before["reason"], ticks(before)) != (points, reason, {k: v for k, v in checks.items() if k != OWN}):
                was = _nl(before["value"]) if before else ("" if low is None else f"AI {_nl(low)} tot {_nl(high)}")
                db.audit(user["username"], "score", number, day, key, was, _nl(points), reason)
        c.execute("UPDATE pair_days SET remark=? WHERE pair_id=? AND day=?", (remark, pair["id"], day))
        if confirm:
            c.execute("UPDATE pair_days SET confirmed_by=?, confirmed_at=?, claimed_by=NULL, claimed_at=NULL WHERE pair_id=? AND day=?",
                      (user["username"], db.now(), pair["id"], day))
            db.audit(user["username"], "bevestigd", number, day, new=_nl(sum(w[1] for w in writes)))
    return {"ok": True}
