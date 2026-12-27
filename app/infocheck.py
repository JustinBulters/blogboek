"""Infocheck: is everything that article 11 asks for in the blog? One result per pair and day.

It combines both AI runs, the decisions of the judge and what the server knows itself (photos, dates, addresses).
Only what both runs saw, with a quote that is really in the blog, counts as found. All else is for a person to look at:
wrongly saying "Compleet" is worse than asking for a look too often.
"""
import json
from datetime import datetime

from . import ai, db, scoring
from .judging import FLAGS, own, ticks
from .days import day2_start
from .days import local as _local

YES, NO, LOOK, PHOTO = "ja", "nee", "kijken", "foto"  # PHOTO: found in the text, the photo itself needs a glance
CLOSING = {1: "", 2: "2026-12-29T15:30"}              # article 11 names a closing time for day 2 only
FORM = "%d-%m om %H:%M"
LOOK_AT = {
    "adres": "Het adres hoort misschien bij een ander koppel.",
    "instructie": "In het blog staat tekst die de AI probeert te sturen.",
    "kopie_dag1": "Een groot deel van een bericht stond er op dag 1 ook al. Dat telt niet mee.",
    "geen_dag1": "Er is geen momentopname van dag 1 om mee te vergelijken.",
    "dag1_gemist": "Er is tekst van dag 1 die nog niemand heeft beoordeeld. De uitleg staat bovenaan de pagina.",
    "dag2_opnieuw": "Dag 1 is opnieuw gelezen. Daardoor telt nu andere tekst voor dag 2. Lees het blog van dag 2 opnieuw.",
    "gemengd": "Een bericht van dag 1 is op dag 2 nog gewijzigd. De uitleg staat bovenaan de pagina.",
    "weg": "Een bericht van dag 1 stond er bij een eerdere lezing nog wel. De uitleg staat bovenaan de pagina.",
    "datum": "Een bericht stond er later dan de datum zegt. De uitleg staat bovenaan de pagina.",
    "over_dag1": "Er is na de start van dag 2 nog iets over dag 1 geplaatst. De uitleg staat bovenaan de pagina.",
}


def closing_setting(day) -> str:
    return db.get_setting(f"sluit_{day}", CLOSING[day])


def closing(day, model) -> datetime | None:
    """Last moment to hand in. Day 1 has no fixed time, so there it is the start of day 2."""
    return _local(closing_setting(day)) or (day2_start(model) if day == 1 else None)


def not_listed(day, model=None) -> list[str]:
    """Which lists nobody has filled in yet for this day, for at least one category."""
    model = model or scoring.active()
    return [group for group, _, _ in scoring.GROUPS if not all(model.is_listed(group, day, category) for category in model.categories)]


def add(pairs: list[dict], day: int) -> list[dict]:
    """Put the result in p["info"] for rows from judging.overview(). None when nothing has been read yet."""
    model, posts, ai_on = scoring.active(), {}, ai.is_on()
    until, wanted = closing(day, model), {p["snapshot_id"] for p in pairs} - {None}
    one = next(iter(wanted)) if len(wanted) == 1 else None
    for post in db.rows("SELECT s.snapshot_id, s.ext_id, s.state, s.title, s.published, s.updated FROM snapshot_posts s JOIN pair_days d ON d.snapshot_id=s.snapshot_id "
                        "WHERE d.day=? AND (? IS NULL OR s.snapshot_id=?)", day, one, one):
        posts.setdefault(post["snapshot_id"], []).append(post)
    busy = {run["snapshot_id"] for run in db.rows("SELECT snapshot_id FROM ai_runs WHERE status IN ('queued','running')")}
    for p in pairs:
        p["info"] = check(p, model, posts.get(p["snapshot_id"], []), until, ai_on and p["snapshot_id"] not in busy)
    return pairs


def notes(p) -> list[dict]:
    """Explanation of the flags about days, for the top of the judging page: which posts it is about and what to do."""
    day, issues, found = p["day"], p["issues"], []
    odd = {post["ext_id"] for post in issues["odd"]}
    here = "Heropen de beoordeling en lees het blog dan opnieuw." if p["confirmed_at"] else "Lees het blog opnieuw."
    again = here if day == 1 else "Lees het blog van dag 1 opnieuw."

    def tell(text, quote="", other=False):
        found.append({"text": text, "quote": quote, "other": other})

    if day == 2 and issues["redo"]:
        tell(f"Dag 1 is opnieuw gelezen. Daardoor telt nu andere tekst voor dag 2 dan hieronder staat. {here}")
    missed = [post for post in issues["missed"] if post["ext_id"] not in odd]
    if missed:
        mixed = [post for post in missed if post["mixed"]]
        tell(f"Nadat het blog voor dag 1 was gelezen, kwam er nog tekst van dag 1 bij: {_titles(missed, lambda post: 'aangevuld op ' if post['extended'] else 'geplaatst op ')}. "
             f"Nog niemand heeft dat beoordeeld. {'Het telt voor dag 1 en niet voor dag 2. ' if day == 2 else ''}{again}"
             + (f" Op dag 2 is nog gewijzigd: {_titles(mixed)}. Daar kan dus ook tekst van dag 2 in staan." if mixed else ""), other=day == 2)
    if day == 1 and issues["gone"]:
        tell(f"Bij een eerdere lezing stond dit nog op het blog, maar bij de laatste lezing voor dag 1 niet meer: {_titles(issues['gone'])}. De app telt het niet mee. "
             f"Een koppel dat een bericht bewerkt, kan het tijdelijk hebben weggehaald. Staat het er weer? {here}")
    for judged in (False, True):
        posts = [post for post in issues["odd"] if post["judged"] == judged]
        if posts:
            tell(f"De datum klopt misschien niet: {_titles(posts, lambda post: '')}. De app las het blog daarna nog, en toen stond dit er niet op. "
                 "Misschien was het eerst een concept, of heeft het koppel de datum gewijzigd. Kijk zelf bij welke dag het hoort. "
                 + ("De app telt het voor dag 1." if judged else f"De app telt het voor dag 1, maar nog niemand heeft het daar beoordeeld. Hoort het bij dag 1? {again}"), other=day == 2)
    if issues["mixed"]:
        tell(f"Van dag 1, maar op dag 2 nog gewijzigd: {_titles(issues['mixed'], lambda post: '')}. De app heeft geen eerdere versie en telt alles voor dag 1. "
             "Er kan dus ook tekst van dag 2 in staan. Kijk zelf wat bij welke dag hoort.", other=day == 2)
    late = {told["title"]: told for told in (json.loads(run["result"]).get("_dag1") for run in reversed(p["runs"])) if told}
    for title, told in late.items():
        what = ("een deel van de PDF over dag 1" if p["source"] == "pdf" else "een deel van de nieuwe tekst over dag 1" if title is None else
                f"de nieuwe tekst in {_title(told)} over dag 1, maar die is pas na de start van dag 2 toegevoegd" if told.get("changed") else
                f"{_title(told)} over dag 1, maar dat is pas na de start van dag 2 geplaatst")
        tell(f"Volgens de AI gaat {what}. De AI telt dat niet mee. Beslis zelf of je er punten voor geeft.", quote=told["quote"])
    return found


def _title(post) -> str:
    title = post["title"].strip()
    return f"\u201c{title[:60]}{'...' if len(title) > 60 else ''}\u201d" if title else "een bericht zonder titel"


def _titles(posts, what=None) -> str:
    """The first posts by name. `what` gives the words before the time, and without it there is no time."""
    names = [_title(post) + (f" ({what(post)}{post['moment'].strftime(FORM)})" if what else "") for post in posts[:5]]
    return _list([*names, f"nog {len(posts) - 5}"] if len(posts) > 5 else names)


def _current(p, model) -> dict:
    """Saved scores about this version of the blog and the lists. Older ones say nothing about what is there now.

    'Bewaar' also stores proposals that nobody looked at. judging.own() tells which part of a draft is from the judge.
    """
    return {key: saved for key, saved in p["saved"].items()
            if saved["snapshot_id"] == p["snapshot_id"] and saved["fingerprint"] == model.fingerprint(key, p["day"], p["category"])}


def check(p, model, posts, until, should_be_read=False) -> dict | None:
    day, category = p["day"], p["category"]
    answers = [json.loads(run["result"]) for run in p["runs"]]
    if not p["snapshot_id"]:
        return None
    p = {**p, "decided": _current(p, model)}
    judged = any(own(saved, p["confirmed_at"]) != [] for saved in p["decided"].values())
    photo_posts = {key for answer in answers for key in answer.get("_info", {}).get("photo_posts", [])}
    late = [post for post in posts if post["state"] != "same" or post["ext_id"] in photo_posts]
    posts = [post for post in posts if post["state"] != "same"]
    # A judge who already confirmed could not know about these two, so they stay open.
    others = _on_time(p, late, until) + [_row(FLAGS[flag], LOOK, text, firm=(flag, day) in (("dag1_gemist", 1), ("dag2_opnieuw", 2))) for flag, text in LOOK_AT.items() if flag in p["flags"]]
    if not judged and not posts:
        first = _row("Blogboek", NO, "Het blog is nog leeg." if day == 1 else "Er staat niets nieuws op het blog sinds dag 1.", missing=[f"het blogboek van dag {day}"])
        return _result(p, [first, *others], model, "Blog is leeg" if day == 1 else "Niets nieuws")
    if not judged and not answers:  # no text, too much text, or the AI failed twice
        return _result(p, [_row("AI", LOOK, "De AI heeft dit blog niet gelezen. Lees het zelf."), *others], model) if should_be_read else None
    items = model.items(day, category)
    tasks = _assignments([i for i in items if i["groep"] == "opdrachten"], p, answers, model.is_listed("opdrachten", day, category))
    rows = []
    for c in model.criteria(day):
        if not c["ai"] and not c["artikel11"]:
            continue
        rows += (_level(c, p, answers, model, tasks) if c["soort"] == "niveaus" else _by_hand(c, p) if c["soort"] == "vrij" else
                 _parts(c, p, answers, model))
    rows += tasks + _sketches([i for i in items if i["groep"] == "schetsen"], p, answers, model.is_listed("schetsen", day, category)) + others
    if len(answers) == 1:
        rows.append(_row("AI", LOOK, "Er is maar één AI-lezing gelukt.", firm=False))
    return _result(p, rows, model, fold=bool(answers))


# ---------------------------------------------------------------- parts of the check

def _row(name, state, detail="", quote="", missing=(), value="", firm=True):
    """`firm`: still something to look at after a judge confirmed, because the judge could not have answered it."""
    return {"name": name, "state": state, "detail": detail, "quote": quote, "missing": list(missing), "value": value, "firm": firm}


def _lower(text) -> str:
    """For use inside a sentence. An abbreviation such as AI stays as it is."""
    return text if text[1:2].isupper() else text[:1].lower() + text[1:]


def _list(names) -> str:
    """a, b en c"""
    names = list(names)
    return " en ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _doubts(entries) -> str:
    return next((e["reason"] or "De AI geeft geen reden." for e in entries if e["doubt"]), "")


def _both(entries) -> bool:
    """One reading is not enough to say that something is missing."""
    return len(entries) >= len(ai.RUNS)


def _by_hand(c, p):
    saved = p["decided"].get(c["id"])
    if not saved:
        return [_row(c["naam"], LOOK, "Dit beoordeelt een jurylid zelf.")]
    return [_row(c["naam"], YES if saved["value"] else NO, missing=[] if saved["value"] else [_lower(c["naam"])])]


def _parts(c, p, answers, model):
    """Yes/no checks: the introduction, and the report of every post."""
    posts = model.posts(p["day"], p["category"])
    ids, saved, entries = model.check_ids(c, posts), p["decided"].get(c["id"]), [a[c["id"]] for a in answers if c["id"] in a]
    marks, mine = (ticks(saved), own(saved, p["confirmed_at"])) if saved else ({}, [])
    computed = model.points(c, posts, marks)
    by_hand = bool(saved) and saved["value"] >= c["max"] and computed < c["max"]  # the judge gave all points without all ticks
    decided = set(ids) if mine is None or by_hand else set(mine)
    proposed = (p["proposal"].get(c["id"]) or {}).get("checks", {})
    doubt = "" if decided >= set(ids) else _doubts(entries)

    def seen(i):
        if i in decided:
            return YES if by_hand or marks.get(i) else NO
        if saved and bool(marks.get(i)) != bool(proposed.get(i)):
            return LOOK  # the AI read the blog again after this draft, so the page shows something else than the proposal
        votes = [bool(e["checks"].get(i)) and i not in e["missing_quotes"] for e in entries]
        if votes and all(votes):
            return YES
        return NO if _both(entries) and not any(e["checks"].get(i) for e in entries) and not doubt else LOOK

    def quote(i):
        return next((e["quotes"][i] for e in entries if e["quotes"].get(i) and i not in e["missing_quotes"]), "")

    rows = []
    if c["soort"] == "onderdelen":
        for part in c["onderdelen"]:
            state = seen(part["id"])
            missing = [part.get("mist") or _lower(part["tekst"])] if state == NO else []
            rows.append(_row(part.get("naam") or part["tekst"], state, "Niet gevonden." if state == NO else "", quote(part["id"]), missing))
    else:
        complete = []
        for n, name in enumerate(posts, 1):
            states = [(part, seen(f"post{n}_{part['id']}")) for part in c["onderdelen"]]
            short = {state: [_lower(part.get("kort", part["id"])) for part, s in states if s == state] for state in (NO, LOOK)}
            if not short[NO] and not short[LOOK]:
                complete.append(name)
                continue
            place = _lower(name) if name.casefold().startswith("post") else name
            if len(short[NO]) == len(states):
                missing, detail = [f"het verslag van {place}"], "Niets gevonden over deze post."
            else:
                missing = [part["mist"].replace("{post}", place) if part.get("mist") else f"{_lower(part.get('kort', part['id']))} bij {place}"
                           for part, state in states if state == NO]
                detail = " ".join([f"Niet gevonden: {_list(short[NO])}."] * bool(short[NO]) + [f"Kijk zelf naar: {_list(short[LOOK])}."] * bool(short[LOOK]))
            rows.append(_row(name, LOOK if short[LOOK] else NO, detail, missing=missing))
        if complete:
            numbered = all(name.startswith("Post ") for name in complete)
            name = f"Post {_list(name[5:] for name in complete)}" if numbered else _list(complete)
            found = _list(_lower(part.get("kort", part["id"])) for part in c["onderdelen"])
            rows.insert(0, _row(name, YES, f"{found[:1].upper()}{found[1:]} gevonden."))
    if doubt:
        rows.append(_row(c["naam"], LOOK, f"De AI twijfelt: {doubt}"))
    if saved and saved["value"] < computed:  # the judge took points away and left the ticks, so the ticks do not tell the whole story
        detail, missing = "Het jurylid gaf minder punten dan de vinkjes.", _lower(c["naam"]) + (" (deels)" if saved["value"] else "")
        rows.append(_row(c["naam"], NO, detail, missing=[missing]) if p["confirmed_at"] else _row(c["naam"], LOOK, detail))
    return rows


def _level(c, p, answers, model, tasks):
    """One chosen level. A row only when article 11 asks for it, or when a person has to look."""
    day, category = p["day"], p["category"]
    assignments = c["id"].startswith("opdracht")
    if assignments and model.has_none("opdrachten", day, category):
        return []
    saved, entries = p["decided"].get(c["id"]), [a[c["id"]] for a in answers if c["id"] in a]
    levels, proposal = {e["checks"]["level"] for e in entries}, p["proposal"].get(c["id"])
    if saved and own(saved, p["confirmed_at"]) == []:  # a draft in which the judge left this as it was
        if ticks(saved).get("level") != (proposal or {}).get("checks", {}).get("level"):
            return [_row(c["naam"], LOOK, "Het voorstel van de AI is veranderd nadat dit is bewaard.")]
        saved = None
    if not saved:
        problem = (f"De AI-lezingen verschillen: {_list(f'{level:g}'.replace('.', ',') for level in sorted(levels))} punten." if len(levels) > 1 else
                   "Het citaat van de AI staat niet in het blog." if any(e["missing_quotes"] for e in entries) else
                   f"De AI twijfelt: {_doubts(entries)}" if _doubts(entries) else "" if entries else "Nog niet beoordeeld.")
        if problem:
            return [_row(c["naam"], LOOK, problem)]
    if not c["artikel11"]:
        return []
    value = saved["value"] if saved else levels.pop()
    text = next((level["tekst"] for level in reversed(c["niveaus"]) if level["punten"] <= value), "")
    partly = "" if value in (0, c["max"]) else "Deels"
    if not saved and not _both(entries) and value < c["max"]:
        return [_row(c["naam"], LOOK, f"Eén AI-lezing koos: {_lower(text)}.")]
    if assignments and model.is_listed("opdrachten", day, category):
        if value >= c["max"] or tasks[0]["state"] != YES:
            return []  # the list of assignments already says it, and by name
        if not saved:
            return [_row(c["naam"], LOOK, f"Alle opdrachten lijken er te zijn, maar de AI koos: {_lower(text)}.")]
        return [_row(c["naam"], NO, f"{text}.", missing=["de uitwerking van de opdrachten"], value=partly)]
    return [_row(c["naam"], YES if value >= c["max"] else NO, f"{text}.", missing=[] if value >= c["max"] else [_lower(c["naam"])], value=partly)]


def _votes(item, answers):
    return [a["_info"]["items"][item["id"]] for a in answers if item["id"] in a.get("_info", {}).get("items", {})]


def _found(votes) -> bool:
    """Both runs saw it, with a quote that is really in the blog."""
    return bool(votes) and all(v["present"] and v["post"] is not None for v in votes)


def _names(items) -> str:
    return _list(i["naam"] for i in items)


def _assignments(items, p, answers, listed):
    """Article 11: every assignment is worked out, in a post of its own."""
    if not listed:
        return [_row("Opdrachten", LOOK, "De lijst met opdrachten is nog niet ingevuld in Beheer.")]
    if not items:
        return []
    decided, confirmed = p["decided"], bool(p["confirmed_at"])
    votes = {i["id"]: _votes(i, answers) for i in items}
    places = {key: {v["post"] for v in found if v["present"]} - {None} for key, found in votes.items()}
    gone, mixed, look, fine = [], [], [], []
    for i in items:
        key, saved = i["id"], decided.get(i["id"])
        if saved and not saved["value"] or not saved and _both(votes[key]) and not any(v["present"] for v in votes[key]):
            gone.append(i)
        elif not saved and not _found(votes[key]):
            look.append(i)
        elif saved and (confirmed or not _found(votes[key])):
            fine.append(i)  # the judge found it
        elif p["source"] != "pdf" and _both(votes[key]) and not any(v["own_post"] for v in votes[key]):
            mixed.append(i)  # points say nothing about a post of its own, so this stays until the judge confirms
        elif (p["source"] == "pdf" or not all(v["own_post"] and not v["changed"] for v in votes[key])
              or any(places[key] & places[j["id"]] for j in items if j is not i)):
            look.append(i)
        else:
            fine.append(i)
    doubt = _doubts([a["_info"] for a in answers if "_info" in a]) if any(i["id"] not in decided for i in items) else ""
    if doubt:
        unsure = [i for i in items if i in look or i in mixed or i in gone and i["id"] not in decided]
        gone, mixed, look = [i for i in gone if i not in unsure], [], unsure
    detail = " ".join([f"Niet gevonden: {_names(gone)}."] * bool(gone) + [f"Niet in een eigen bericht: {_names(mixed)}."] * bool(mixed)
                      + [f"Kijk zelf naar: {_names(look)}."] * bool(look) + [f"De AI twijfelt: {doubt}"] * bool(doubt))
    missing = [_lower(i["naam"]) for i in gone] + [f"{_lower(i['naam'])} in een eigen bericht" for i in mixed]
    state = LOOK if look or doubt else NO if missing else YES
    return [_row("Opdrachten in eigen bericht", state, detail or "Allemaal gevonden.", missing=missing, value="" if state == LOOK else f"{len(fine)} van {len(items)}")]


def _sketches(items, p, answers, listed):
    """The AI cannot see photos. It says where the blog names a sketch, the server counts the photos there."""
    if not listed:
        return [_row("Schetsen", LOOK, "De lijst met schetsen is nog niet ingevuld in Beheer.")]
    if not items:
        return []
    gone = [i for i in items if i["id"] in p["decided"] and not p["decided"][i["id"]]["value"]]
    rest = [i for i in items if i["id"] not in p["decided"]]
    infos, pdf, details, state = [a["_info"] for a in answers if "_info" in a], p["source"] == "pdf", [], YES
    if rest:
        doubt, votes = _doubts(infos), {i["id"]: _votes(i, answers) for i in rest}
        judge_saw_one = any(p["decided"][i["id"]]["value"] for i in items if i["id"] in p["decided"])
        if infos and not pdf and not doubt and not judge_saw_one and not any(info["images"] or info["media"] for info in infos):
            gone, rest = [i for i in items if i in gone or i in rest], []
            details = ["Er staat geen enkele foto in dit deel van het blog."]
        else:
            unsure = [i for i in rest if not _found(votes[i["id"]]) or not pdf and not all(v["images"] for v in votes[i["id"]])]
            count = sum({v["post"]: v["images"] for found in votes.values() for v in found if v["images"]}.values())
            state = LOOK if unsure or doubt or p["confirmed_at"] or not pdf and count < len(rest) else PHOTO
            details = [f"Zoek de schetsen in de PDF: {_names(rest)}." if pdf else f"{count} foto{'' if count == 1 else chr(39) + 's'} bij de schetsen, {len(rest)} verwacht."]
            details += [f"Niet zeker, zoek zelf: {_names(unsure)}."] * bool(unsure) + [f"De AI twijfelt: {doubt}"] * bool(doubt)
    if gone:
        details.insert(0, f"Niet gevonden: {_names(gone)}.")
        state = state if state == LOOK else NO
    value = "" if rest else f"{len(items) - len(gone)} van {len(items)}"
    return [_row("Schetsen", state, " ".join(details) or "Bekeken door een jurylid.", missing=[_lower(i["naam"]) for i in gone], value=value)]


def _on_time(p, posts, until):
    if until is None or not posts:
        return []
    form = FORM
    taken, moments = _local(p["taken_at"]), []
    for post in posts:
        found = [m for m in (_local(post["published"]), _local(post["updated"])) if m]
        moments.append((max(found) if found else None, post["title"] or "Zonder titel"))
    last = max((m for m, _ in moments if m), default=None)
    detail = f"Laatste bericht {last.strftime(form)}." if last else f"Gelezen op {taken.strftime(form)}."
    if taken <= until:
        return [_row("Op tijd geplaatst", YES, detail)]
    late = [f"{title[:60]} ({m.strftime('%H:%M')})" for m, title in moments if m and m > until]
    if late:
        return [_row("Op tijd geplaatst", LOOK, f"Geplaatst of gewijzigd na {until.strftime(form)}: {_list(late[:3])}{' en meer' if len(late) > 3 else ''}.", firm=False)]
    if any(m is None for m, _ in moments):
        return [_row("Op tijd geplaatst", LOOK, f"Gelezen na {until.strftime(form)}, en het blog geeft geen tijden.", firm=False)]
    return [_row("Op tijd geplaatst", YES, detail)]


# ---------------------------------------------------------------- result

WORDS = {YES: "Ja", NO: "Nee", LOOK: "Zelf kijken", PHOTO: "Foto's bekijken"}


def _result(p, rows, model, label="", fold=False):
    done, day, category = bool(p["confirmed_at"]), p["day"], p["category"]
    looks = [row for row in rows if row["state"] == LOOK and (row["firm"] or not done)]
    for row in rows:
        settled = done and row["state"] in (LOOK, PHOTO) and row not in looks
        row["value"] = "Bekeken" if settled else row["value"] or WORDS[row["state"]]
    missing = [text for row in rows for text in row["missing"]]
    look = [row["name"] for row in looks]
    result = "kijken" if look else "mist" if missing else "compleet"
    label = label if label and not look else {"kijken": "Zelf kijken", "mist": f"Mist {len(missing)} ding{'' if len(missing) == 1 else 'en'}", "compleet": "Compleet"}[result]
    open_ = [_lower(c["naam"]) for c in model.criteria(day) if not c["ai"] and c["id"] not in p["decided"]]
    open_ += [group for group, _, _ in scoring.GROUPS if any(i["groep"] == group and i["id"] not in p["decided"] for i in model.items(day, category))]
    if look:
        todo = f"Kijk naar: {_list(_lower(name) for name in look)}." + (f" Mist ook {len(missing)} ding{'' if len(missing) == 1 else 'en'}." if missing else "")
    elif missing:
        todo = f"Mist: {_list(missing)}."
    else:
        todo = "" if done else f"Bekijk de foto's en geef punten voor {_list(open_)}." if open_ else "Bevestig de beoordeling."
    start = f"Koppel {p['number']}, dag {p['day']}."
    unseen = look or not done and any(row["state"] == PHOTO for row in rows)  # do not tell the pair that all is well before a person saw the photos
    text = f"{start} Nog niet gevonden: {_list(missing)}." if missing else "" if unseen else f"{start} Alles is gevonden."
    return {"result": result, "label": label, "todo": todo, "rows": rows, "missing": missing, "text": text, "fold": fold}
