"""Verdict per pair and day, based on article 11 of the rules, and the CSV export."""
import csv
import io
import json

from . import scoring
from .judging import FLAGS, overview
from .days import local as _local

ARTICLE = "artikel 11"


def nl(number) -> str:
    """Dutch number format: 7,5 and 8."""
    return "" if number is None else f"{number:g}".replace(".", ",")


def _missing(model, criterion, posts, checks):
    if criterion["soort"] == "onderdelen":
        return [part["tekst"][0].lower() + part["tekst"][1:] for part in criterion["onderdelen"] if not checks.get(part["id"])]
    if criterion["soort"] == "per_post":
        result = []
        for n, name in enumerate(posts, 1):
            gone = [part.get("kort", part["id"]).lower() for part in criterion["onderdelen"] if not checks.get(f"post{n}_{part['id']}")]
            if gone:
                result.append(f"{name}: {'alles' if len(gone) == len(criterion['onderdelen']) else ', '.join(gone)}")
        return result
    return []


def verdict(p: dict) -> dict:
    """Which parts of article 11 are met. `p` is one row from judging.overview()."""
    model, day = scoring.active(), p["day"]
    posts, parts = model.posts(day, p["category"]), []
    for c in model.criteria(day):
        if not c["artikel11"] or c["id"].startswith("opdracht") and model.has_none("opdrachten", day, p["category"]):
            continue
        value = p["values"][c["id"]]
        saved, proposal = p["saved"].get(c["id"]), p["proposal"].get(c["id"])
        checks = json.loads(saved["checks"]) if saved else (proposal or {}).get("checks", {})
        state = "onbekend" if value is None else "ja" if value >= c["max"] else "nee" if value == 0 else "deels"
        missing = _missing(model, c, posts, checks) if state in ("deels", "nee") else []
        parts.append({"naam": c["naam"], "state": state, "missing": missing})
    for group, name in (("schetsen", "Schetsen"), ("opdrachten", "Opdrachten")):
        keys = [i["id"] for i in model.items(day, p["category"]) if i["groep"] == group]
        if keys:
            values = [p["values"][k] for k in keys]
            state = "onbekend" if None in values else "ja" if all(values) else "deels" if any(values) else "nee"
            names = {i["id"]: i["naam"] if i["op_naam"] else f"nummer {n}" for n, i in enumerate((i for i in model.items(day, p["category"]) if i["groep"] == group), 1)}
            parts.append({"naam": name, "state": state, "missing": [names[k] for k, v in zip(keys, values) if v == 0]})
    states = [part["state"] for part in parts]
    if p["status"] == "leeg":
        result = "Geen blogboek"
    elif p["status"] == "geen_adres":
        result = "Geen adres bekend"
    elif "onbekend" in states:
        result = "Nog niet beoordeeld"
    elif all(s == "ja" for s in states):
        result = "Voldoet"
    elif all(s == "nee" for s in states):
        result = "Voldoet niet"
    else:
        result = "Voldoet deels"
    final = bool(p["confirmed_at"])
    lines = []
    if p["points"] is not None:
        lines.append(f"{nl(p['points'])} van {nl(p['max'])} punten{'' if final else ', voorlopig'}.")
    if result.startswith("Voldoet"):
        lines.append(f"{result} aan {ARTICLE}.")
    else:
        lines.append(f"{result}.")
    gaps = [f"{part['naam']} ({'; '.join(part['missing'])})" if part["missing"] else part["naam"] for part in parts if part["state"] in ("deels", "nee")]
    if gaps and result.startswith("Voldoet"):
        lines.append("Niet compleet: " + ", ".join(gaps) + ".")
    unlisted = [group for group in ("schetsen", "opdrachten") if not model.is_listed(group, day, p["category"])]
    if unlisted and result.startswith("Voldoet"):
        lines.append(f"Niet gecontroleerd: {' en '.join(unlisted)} uit het routeboekje.")
    if day == 1 and result in ("Geen blogboek", "Voldoet niet"):
        lines.append("Zonder blogboek mag een koppel mogelijk niet starten op dag 2. De hikeleiding beslist.")
    if not final and result.startswith("Voldoet"):
        lines.append("Dit is een voorlopig oordeel, nog niet door een jurylid bevestigd.")
    return {"oordeel": result, "definitief": final, "parts": parts, "text": " ".join(lines)}


def results() -> dict:
    """Pairs grouped by category, with both days, totals and verdicts."""
    model = scoring.active()
    days = {day: {p["id"]: p for p in overview(day)} for day in scoring.DAYS}
    groups = {category: [] for category in model.categories}
    for pair_id, first in days[1].items():
        both = {day: {**days[day][pair_id], "verdict": verdict(days[day][pair_id])} for day in scoring.DAYS if pair_id in days[day]}
        points = [p["points"] for p in both.values() if p["points"] is not None]
        maximum = sum(model.maximum(d) for d in scoring.DAYS)
        groups.setdefault(first["category"], []).append({
            "number": first["number"], "days": both, "total": sum(points) if points else None, "max": maximum,
            "percent": round(100 * sum(points) / maximum, 2) if points else None,
            "final": all(p["confirmed_at"] and "verouderd" not in p["flags"] for p in both.values())})
    for group in groups.values():
        group.sort(key=lambda g: (-(g["total"] if g["total"] is not None else -1), g["number"]))
    return groups


def _when(stamp) -> str:
    moment = _local(stamp or "")
    return moment.strftime("%Y-%m-%d %H:%M") if moment else ""


def _cell(value) -> str:
    """Excel runs cells that start with these characters as a formula, so make them plain text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def export_csv() -> bytes:
    """One row per pair and day. Also works as a worksheet to continue by hand if the app fails."""
    model = scoring.active()
    keys = list(dict.fromkeys(c["id"] for day in scoring.DAYS for c in model.criteria(day)))
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(["koppelnummer", "categorie", "dag", "status", "oordeel", "blogpunten", "blog_maximum", "percentage", *keys, "schetsen",
                     "opdrachten", "toelichting", "opmerking", "vlaggen", "adres", "bevestigd_door", "bevestigd_op", "momentopname_op",
                     "momentopname_sha256", "scoringsversie"])
    for day in scoring.DAYS:
        for p in overview(day):
            found = verdict(p)
            status = "definitief" if p["confirmed_at"] and "verouderd" not in p["flags"] else "voorlopig" if p["points"] is not None else "niet beoordeeld"
            versions = sorted({s["version_id"] for s in p["saved"].values()})
            row = [p["number"], p["category"], day, status, found["oordeel"], nl(p["points"]), nl(p["max"]),
                   "" if p["points"] is None else nl(round(100 * p["points"] / p["max"], 2)), *(nl(p["values"].get(k)) for k in keys),
                   nl(p["item_points"]["schetsen"]) if p["item_max"]["schetsen"] else "", nl(p["item_points"]["opdrachten"]) if p["item_max"]["opdrachten"] else "",
                   found["text"], p["remark"], ", ".join(FLAGS[f] for f in p["flags"]), p["url"], p["confirmed_by"], _when(p["confirmed_at"]),
                   _when(p["taken_at"]), p["sha256"], ", ".join(map(str, versions))]
            writer.writerow([_cell(v) for v in row])
    return out.getvalue().encode("utf-8-sig")
