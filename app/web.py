"""Pages and actions. Every text a user sees is Dutch."""
import csv
import io
import json
import logging
import secrets
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import ai, backup, days, db, infocheck, jobs, judging, scoring, security, snapshots, textutil, verdict
from .judging import JudgeError
from .settings import settings

log = logging.getLogger("blogboek.web")
router = APIRouter()
_env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=select_autoescape(default=True, default_for_string=True),
                   trim_blocks=True, lstrip_blocks=True)


def _moment(stamp, form="%d-%m %H:%M"):
    moment = days.local(stamp or "")
    return moment.strftime(form) if moment else ""


_env.filters |= {"nl": verdict.nl, "num": lambda n: f"{n:g}", "moment": _moment}
_env.globals |= {"FLAGS": judging.FLAGS, "ROLES": security.ROLES, "ADMINS": security.ADMINS, "practice": settings.practice}


class LoginNeeded(Exception):
    def __init__(self, target="/login"):
        self.target = target


class Forbidden(Exception):
    """Dutch message."""


class NotFound(Exception):
    """Dutch message, and a hint about what to do next."""

    def __init__(self, message, hint=""):
        super().__init__(message)
        self.hint = hint


# ---------------------------------------------------------------- access

def _session(request: Request) -> dict | None:
    if not hasattr(request.state, "user"):
        request.state.user = security.session_user(request.cookies.get(security.cookie_name()))
    return request.state.user


def user(request: Request) -> dict:
    found = _session(request)
    if found is None:
        raise LoginNeeded()
    if found["must_change"] and request.url.path not in ("/wachtwoord", "/logout"):
        raise LoginNeeded("/wachtwoord")
    return found


def admin(found: dict = Depends(user)) -> dict:
    if found["role"] not in security.ADMINS:
        raise Forbidden("Alleen een beheerder mag dit.")
    return found


def superadmin(found: dict = Depends(admin)) -> dict:
    if found["role"] != "superadmin":
        raise Forbidden("Alleen de superbeheerder mag dit.")
    return found


def own_password(found: dict = Depends(user)) -> dict:
    if found["role"] == "superadmin":
        raise Forbidden("Het wachtwoord van de superbeheerder staat in het bestand .env. Wijzig het daar.")
    return found


async def _form(request: Request):
    return await request.form(max_files=1, max_fields=60, max_part_size=400_000)


def form(request: Request, found: dict = Depends(user), data=Depends(_form)):
    """Form data of a logged-in user, with a valid CSRF token."""
    _csrf(found, data.get("csrf"))
    return data


def admin_form(found: dict = Depends(admin), data=Depends(form)):
    return data


def _csrf(found, token):
    if not isinstance(token, str) or not secrets.compare_digest(token.encode(), found["csrf"].encode()):
        raise Forbidden("De pagina is verlopen. Vernieuw de pagina en probeer het opnieuw.")


def day_number(day: int) -> int:
    if day not in scoring.DAYS:
        raise Forbidden("Kies dag 1 of dag 2.")
    return day


# ---------------------------------------------------------------- rendering

def page(request, name, status=200, **values):
    found = _session(request)
    values = {"user": found, "csrf": found["csrf"] if found else "", "flash": security.take_flash(found), "path": request.url.path, **values}
    return HTMLResponse(_env.get_template(name).render(**values), status)


def error_page(request, status, message, hint=""):
    if request.headers.get("accept", "").startswith("application/json"):
        return JSONResponse({"message": message}, status)
    try:
        return page(request, "fout.html", status, message=message, code=status, hint=hint)
    except Exception:
        return HTMLResponse(f"<p>{message}</p>", status)


def back(found, target, message=None, kind="goed"):
    if message:
        security.set_flash(found, message, kind)
    return RedirectResponse(target, 303)


def _set_cookie(response, token):
    response.set_cookie(security.cookie_name(), token, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/", max_age=security.ABSOLUTE)
    return response


def _address(request):
    return security.client_address(request.client.host if request.client else "", ",".join(request.headers.getlist("x-forwarded-for")))


def _day(value=None) -> int:
    return int(value) if str(value) in ("1", "2") else days.current_day()


def _number(text) -> int | None:
    text = str(text).strip()
    return int(text) if text.isdecimal() and len(text) <= 5 else None


def deadline(day):
    """End of judging for this day, as an ISO time with offset, or ''."""
    moment = days.local(db.get_setting(f"klok_{day}", "2026-12-29T16:00" if day == 2 else ""))
    return moment.isoformat() if moment else ""


# ---------------------------------------------------------------- login

@router.get("/healthz")
def health():
    ok = db.value("SELECT 1") == 1 and jobs.healthy()
    return JSONResponse({"status": "ok" if ok else "error"}, 200 if ok else 503)


@router.get("/login")
def login_page(request: Request):
    return RedirectResponse("/", 303) if _session(request) else page(request, "login.html")


@router.post("/login")
def login(request: Request, data=Depends(_form)):
    try:
        token = security.login(str(data.get("username", "")), str(data.get("password", "")), _address(request))
    except security.AuthError as exc:
        return page(request, "login.html", 401, error=str(exc), given=data)
    return _set_cookie(RedirectResponse("/", 303), token)


@router.post("/logout")
def logout(request: Request, data=Depends(form)):
    security.logout(request.cookies.get(security.cookie_name()))
    response = RedirectResponse("/login", 303)
    response.delete_cookie(security.cookie_name(), path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return response


@router.get("/wachtwoord")
def password_page(request: Request, found=Depends(own_password)):
    return page(request, "wachtwoord.html")


@router.post("/wachtwoord")
def password(request: Request, found=Depends(own_password), data=Depends(form)):
    try:
        security.check_current(found, str(data.get("current", "")), _address(request))
        security.set_password(found["id"], str(data.get("password", "")), found["username"], must_change=False)
    except security.AuthError as exc:
        return page(request, "wachtwoord.html", 400, error=str(exc))
    return _set_cookie(RedirectResponse("/", 303), security.start_session(found["id"]))


# ---------------------------------------------------------------- overview

FILTERS = {"": "Alle", "todo": "Nog te doen", "compleet": "Compleet", "mist": "Mist iets", "kijken": "Zelf kijken", "twijfel": "Twijfel", "verschil": "Verschil", "onleesbaar": "Niet leesbaar", "mijn": "Van mij"}


def _table(found, day, chosen, category):
    everything = infocheck.add(judging.overview(day), day)
    keep = {"": lambda p: True, "todo": lambda p: p["status"] != "bevestigd", "mijn": lambda p: p["claimed_by"] == found["id"],
            **{key: lambda p, k=key: bool(p["info"]) and p["info"]["result"] == k for key in ("compleet", "mist", "kijken")}}
    test = keep.get(chosen, lambda p: chosen in p["flags"])
    shown = [p for p in everything if test(p) and category in ("", p["category"])]
    counts = {key: sum(1 for p in everything if (keep.get(key) or (lambda q, k=key: k in q["flags"]))(p)) for key in FILTERS}
    return {"pairs": shown, "counts": counts, "day": day, "chosen": chosen, "category": category, "filters": FILTERS,
            "done": counts[""] - counts["todo"], "all": counts[""], "ready": sum(p["status"] == "open" for p in everything),
            "categories": scoring.active().categories, "ai_on": ai.is_on(), "ai_message": db.get_setting("ai_melding"),
            "not_listed": infocheck.not_listed(day)}


@router.get("/")
def overview_page(request: Request, dag: str = "", filter: str = "", categorie: str = "", found=Depends(user)):
    chosen = filter if filter in FILTERS else ""
    day = _day(dag)
    return page(request, "overzicht.html", deadline=deadline(day), **_table(found, day, chosen, categorie))


@router.get("/overzicht/tabel")
def overview_table(request: Request, dag: str = "", filter: str = "", categorie: str = "", found=Depends(user)):
    chosen = filter if filter in FILTERS else ""
    values = _table(found, _day(dag), chosen, categorie)
    return HTMLResponse(_env.get_template("_tabel.html").render(user=found, csrf=found["csrf"], **values))


@router.post("/koppel")
def enter_pair(request: Request, found=Depends(user), data=Depends(form)):
    """A pair has checked out: store its address if given and take a snapshot."""
    day, raw = _day(data.get("dag")), str(data.get("number", "")).strip()
    target = f"/?dag={day}"
    number = _number(raw)
    if number is None:
        return back(found, target, "Vul een koppelnummer in.", "fout")
    url, model = str(data.get("url", "")).strip(), scoring.active()
    try:
        known = db.row("SELECT * FROM pairs WHERE number=?", number)
        if not url and not (known and known["url"]):
            category = known["category"] if known else model.category_for(number)
            url = model.default_url(number, category) if category else ""
        pair_id, _ = judging.add_pair(number, None, url, found["username"])
    except JudgeError as exc:
        return back(found, target, str(exc), "fout")
    if jobs.add_snapshot(pair_id, day, found["username"]):
        return back(found, target, f"Het blog van koppel {number} wordt nu gelezen.")
    return back(found, target, f"Koppel {number} is al bevestigd, wordt al gelezen of heeft geen adres.", "fout")


@router.post("/momentopname/{number}/{day}")
def take_snapshot(number: int, day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    pair = judging.pair_by_number(number)
    if jobs.add_snapshot(pair["id"], day, found["username"]):
        return back(found, f"/?dag={day}", f"Het blog van koppel {number} wordt opnieuw gelezen.")
    return back(found, f"/?dag={day}", f"Koppel {number} is al bevestigd, wordt al gelezen of heeft geen adres.", "fout")


# ---------------------------------------------------------------- judging

@router.post("/claim/{number}/{day}")
def claim(number: int, day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    try:
        judging.claim(number, day, found)
    except JudgeError as exc:
        return back(found, f"/?dag={day}", str(exc), "fout")
    return RedirectResponse(f"/beoordelen/{number}/{day}", 303)


def _claim_next(day, found):
    for _ in range(5):  # another judge may claim the same pair at the same moment
        number = judging.next_open(day)
        if number is None:
            return None
        try:
            judging.claim(number, day, found)
            return number
        except JudgeError:
            continue
    return None


@router.post("/volgende/{day}")
def next_pair(day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    number = _claim_next(day, found)
    if number is None:
        return back(found, f"/?dag={day}", "Er staat nu geen blog klaar om te beoordelen.")
    return RedirectResponse(f"/beoordelen/{number}/{day}", 303)


@router.post("/vrijgeven/{number}/{day}")
def release(number: int, day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    try:
        judging.release(number, day, found)
    except JudgeError as exc:
        return back(found, f"/?dag={day}", str(exc), "fout")
    return back(found, f"/?dag={day}", f"Koppel {number} is weer vrij.")


@router.post("/heropenen/{number}/{day}")
def reopen(number: int, day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    try:
        judging.reopen(number, day, found, str(data.get("reason", "")))
    except JudgeError as exc:
        return back(found, f"/beoordelen/{number}/{day}", str(exc), "fout")
    return RedirectResponse(f"/beoordelen/{number}/{day}", 303)


MAX_PHOTOS = 150  # in the strip on the judging page; the blog itself shows all of them


@router.get("/beoordelen/{number}/{day}")
def judge_page(request: Request, number: int, day: int = Depends(day_number), found=Depends(user)):
    judging.pair_by_number(number)
    model = scoring.active()
    [p] = infocheck.add([row for row in judging.overview(day) if row["number"] == number], day)
    posts = model.posts(day, p["category"])
    snapshot = db.row("SELECT * FROM snapshots WHERE id=?", p["snapshot_id"]) if p["snapshot_id"] else None
    content = db.rows("SELECT * FROM snapshot_posts WHERE snapshot_id=? ORDER BY ord", p["snapshot_id"]) if snapshot else []
    content = [{**post, "shown": shown, "media": media} for post, (shown, media) in zip(content, textutil.for_display([c["html"] for c in content]))]
    photos, room, added = [], MAX_PHOTOS, days.photos_added(snapshot) if snapshot else {}
    for post in content:
        shots, note = textutil.photos(post["shown"], room), ""
        if post["state"] == "same":  # a photo can be added to a post of day 1 without any new text
            shots, note = [shot for shot in shots if shot["src"] in added.get(post["ext_id"], ())], "nieuw in een ouder bericht"
        elif post["state"] == "changed":
            note = "ouder bericht, ook met foto's van dag 1"
        room -= len(shots)
        if shots:
            photos.append({"title": post["title"], "note": note, "photos": shots})
    fields = []
    for c in model.criteria(day):
        saved, proposal = p["saved"].get(c["id"]), p["proposal"].get(c["id"])
        fields.append({**c, "criterion": True, "value": saved["value"] if saved else (proposal or {}).get("value"),
                       "checks": json.loads(saved["checks"]) if saved else (proposal or {}).get("checks", {}),
                       "reason": saved["reason"] if saved else "", "ai_runs": (proposal or {}).get("answers", []), "proposal": proposal})
    for item in model.items(day, p["category"]):
        saved = p["saved"].get(item["id"])
        fields.append({**item, "soort": "vrij", "criterion": False, "value": saved["value"] if saved else None, "checks": {}, "ai_runs": [],
                       "reason": saved["reason"] if saved else "", "uitleg": "", "proposal": None})
    mine = p["claimed_by"] == found["id"] and not p["confirmed_at"]
    suspicious = [json.loads(r["result"]).get("_suspicious") for r in p["runs"]]
    return page(request, "beoordelen.html", p=p, day=day, posts=posts, snapshot=snapshot, content=content, fields=fields, mine=mine, model=model,
                suspicious=[s for s in suspicious if s], notes=infocheck.notes(p), missed=[post["ext_id"] for post in p["issues"]["missed"]], verdict=verdict.verdict(p), deadline=deadline(day), photos=photos, more_photos=room <= 0,
                may_reopen=bool(p["confirmed_at"]) and (found["role"] in security.ADMINS or p["confirmed_by"] == found["username"]))


@router.post("/beoordelen/{number}/{day}")
async def save_scores(request: Request, number: int, day: int = Depends(day_number), found=Depends(user)):
    from fastapi.concurrency import run_in_threadpool
    _csrf(found, request.headers.get("x-csrf"))
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"message": "De aanvraag klopt niet."}, 400)
    try:
        await run_in_threadpool(judging.save, number, day, found, data, data.get("confirm") is True)
    except JudgeError as exc:
        return JSONResponse({"message": str(exc), "fields": exc.fields}, 409 if not exc.fields else 422)
    return JSONResponse({"url": await run_in_threadpool(_after_confirm, day, found, data.get("next") is True) if data.get("confirm") is True else ""})


def _after_confirm(day, found, wants_next):
    number = _claim_next(day, found) if wants_next else None
    return f"/beoordelen/{number}/{day}" if number else f"/?dag={day}"


@router.post("/pdf/{number}/{day}")
def upload_pdf(number: int, day: int = Depends(day_number), found=Depends(user), data=Depends(form)):
    target, upload = f"/beoordelen/{number}/{day}", data.get("file")
    pair = judging.pair_by_number(number)
    if not hasattr(upload, "file") or not upload.filename:
        return back(found, target, "Kies eerst een PDF-bestand.", "fout")
    try:
        saved = snapshots.store_pdf(pair["id"], day, upload.file.read(snapshots.MAX_PDF + 1), found["username"])
    except snapshots.SnapshotError as exc:
        return back(found, target, str(exc), "fout")
    if saved is None:
        return back(found, target, "Deze PDF was al toegevoegd.")
    jobs.add_ai(pair["id"], day)
    text = db.value("SELECT SUM(LENGTH(text)) FROM snapshot_posts WHERE snapshot_id=?", saved, default=0)
    return back(found, target, "De PDF is toegevoegd." if text else "De PDF is toegevoegd, maar er zit geen leesbare tekst in. Beoordeel hem met de hand.")


@router.get("/pdf/{snapshot_id}")
def show_pdf(snapshot_id: int, found=Depends(user)):
    name = db.value("SELECT file FROM snapshots WHERE id=? AND source='pdf'", snapshot_id)
    path = settings.uploads_dir / Path(name).name if name else None
    if path is None or not path.is_file():
        raise NotFound("Deze PDF bestaat niet meer.", "Open het koppel opnieuw vanaf het overzicht. Daar zie je wat er nu bewaard is.")
    return FileResponse(path, media_type="application/pdf", content_disposition_type="inline", filename=f"blog-{snapshot_id}.pdf",
                        headers={"content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; object-src 'self'; frame-ancestors 'none'"})


# ---------------------------------------------------------------- results

@router.get("/uitslag")
def results_page(request: Request, found=Depends(user)):
    return page(request, "uitslag.html", groups=verdict.results(), model=scoring.active())


@router.get("/uitslag.csv")
def results_csv(found=Depends(user)):
    stamp = datetime.now(days.AMSTERDAM).strftime("%Y%m%d-%H%M")
    return Response(verdict.export_csv(), media_type="text/csv; charset=utf-8",
                    headers={"content-disposition": f'attachment; filename="blogboek-uitslag-{stamp}.csv"'})


# ---------------------------------------------------------------- prompt

@router.get("/prompt")
def prompt_page(request: Request, found=Depends(user)):
    """Read-only for every user. Admins change the prompt in /admin."""
    current = db.row("SELECT id,prompt,created_at,created_by FROM scoring_versions ORDER BY id DESC LIMIT 1")
    return page(request, "prompt.html", current=current, rules=ai.RULES.replace("-{nonce}", ""))


# ---------------------------------------------------------------- admin

@router.get("/admin")
def admin_page(request: Request, found=Depends(admin)):
    return _admin(request)


def _admin(request, status=200, **values):
    current = db.row("SELECT * FROM scoring_versions ORDER BY id DESC LIMIT 1")
    usage = db.row("SELECT COUNT(*) AS runs, COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout FROM ai_runs WHERE status='done'")
    return page(request, "admin.html", status, **{
        "current": current, "model_yaml": current["model_yaml"], "prompt": current["prompt"],
        "versions": db.rows("SELECT id,created_at,created_by,note FROM scoring_versions ORDER BY id DESC LIMIT 10"),
        "pairs": db.rows("SELECT * FROM pairs ORDER BY number"), "users": db.rows("SELECT * FROM users ORDER BY name"), "manages": security.MANAGES[_session(request)["role"]],
        "usage": usage, "cost": ai.spent(), "budget": settings.budget_usd, "ai_on": ai.is_on(), "ai_message": db.get_setting("ai_melding"),
        "has_key": bool(settings.api_key), "ai_model": settings.model_label, "backups": backup.listing(),
        "waiting": db.row("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued','running')")["n"],
        "active_day": _day(), "opens_with": db.get_setting("overzicht_dag", "auto"), "day2_start": days.day2_start(), "clocks": {d: db.get_setting(f"klok_{d}", "2026-12-29T16:00" if d == 2 else "") for d in scoring.DAYS},
        "closings": {d: infocheck.closing_setting(d) for d in scoring.DAYS},
        "seen_as": _address(request), "peer": request.client.host if request.client else "",
        "restore_ready": any(settings.restore_dir.glob("*.zip")), "categories": scoring.active().categories,
        "log": db.rows("SELECT * FROM audit ORDER BY id DESC LIMIT 25"), **values})


@router.post("/admin/import")
def import_csv(request: Request, found=Depends(admin), data=Depends(admin_form)):
    upload = data.get("file")
    raw = upload.file.read(400_000) if hasattr(upload, "file") else b""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    lines = text.splitlines()
    if not lines or "koppelnummer" not in lines[0].lower():
        return back(found, "/admin#koppels", "Het bestand moet beginnen met de regel: koppelnummer,categorie,url", "fout")
    reader = csv.DictReader(io.StringIO(text), delimiter=";" if lines[0].count(";") > lines[0].count(",") else ",")
    reader.fieldnames = [(n or "").strip().lower() for n in reader.fieldnames]
    counts, problems = {"nieuw": 0, "gewijzigd": 0, "gelijk": 0}, []
    for n, line in enumerate(reader, 2):
        number = _number(line.get("koppelnummer") or "")
        if not any((v or "").strip() for v in line.values() if isinstance(v, str)):
            continue
        if number is None:
            problems.append(f"Regel {n}: het koppelnummer ontbreekt of klopt niet.")
            continue
        try:
            pair_id, result = judging.add_pair(number, line.get("categorie"), (line.get("url") or ""), found["username"])
            counts[result] += 1
            if db.value("SELECT url FROM pairs WHERE id=?", pair_id):
                jobs.add_check(pair_id)
        except JudgeError as exc:
            problems.append(f"Regel {n}: {exc}")
    message = f"{counts['nieuw']} nieuw, {counts['gewijzigd']} gewijzigd, {counts['gelijk']} ongewijzigd."
    if problems:
        return _admin(request, import_problems=problems, import_message=message)
    return back(found, "/admin#koppels", message + " De adressen worden nu gecontroleerd.")


@router.post("/admin/controleren")
def check_all(found=Depends(admin), data=Depends(admin_form)):
    count = sum(jobs.add_check(p["id"]) for p in db.rows("SELECT id FROM pairs WHERE url!=''"))
    return back(found, "/admin#koppels", f"{count} adressen worden gecontroleerd.")


@router.post("/admin/koppel/{number}/verwijderen")
def delete_pair(number: int, found=Depends(admin), data=Depends(admin_form)):
    pair = judging.pair_by_number(number)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM pair_days WHERE pair_id=? AND confirmed_at IS NOT NULL", (pair["id"],)).fetchone():
            return back(found, "/admin#koppels", f"Koppel {number} heeft een bevestigde score. Heropen die eerst.", "fout")
        files = [r["file"] for r in c.execute("SELECT file FROM snapshots WHERE pair_id=? AND file IS NOT NULL", (pair["id"],))]
        db.set_setting("kosten_vorige", float(db.get_setting("kosten_vorige", "0")) + c.execute(
            "SELECT COALESCE(SUM(r.cost),0) FROM ai_runs r JOIN snapshots s ON s.id=r.snapshot_id WHERE s.pair_id=?", (pair["id"],)).fetchone()[0])
        c.execute("DELETE FROM pair_days WHERE pair_id=?", (pair["id"],))
        c.execute("DELETE FROM pairs WHERE id=?", (pair["id"],))
        db.audit(found["username"], "koppel verwijderd", number)
    for name in files:
        (settings.uploads_dir / name).unlink(missing_ok=True)
    return back(found, "/admin#koppels", f"Koppel {number} is verwijderd.")


@router.post("/admin/momentopnamen")
def snapshot_all(found=Depends(admin), data=Depends(admin_form)):
    day, only_missing = _day(data.get("dag")), data.get("welke") != "alle"
    have = {r["pair_id"] for r in db.rows("SELECT pair_id FROM pair_days WHERE day=? AND snapshot_id IS NOT NULL", day)} if only_missing else set()
    count = sum(jobs.add_snapshot(p["id"], day, found["username"]) for p in db.rows("SELECT id FROM pairs WHERE url!=''") if p["id"] not in have)
    return back(found, f"/?dag={day}", f"{count} blogs worden gelezen voor dag {day}.")


@router.post("/admin/ai")
def switch_ai(found=Depends(admin), data=Depends(admin_form)):
    wanted = data.get("aan") == "1"
    if wanted and not (settings.practice or settings.api_key):
        return back(found, "/admin#ai", "Vul eerst ANTHROPIC_API_KEY_SONNET in het bestand .env in. Maak daarna de container opnieuw aan (zie de README: docker compose up -d, of Stop, Build en Start); alleen herstarten leest .env niet opnieuw.", "fout")
    db.set_setting("ai_aan", "1" if wanted else "0")
    db.set_setting("ai_melding", "")
    db.audit(found["username"], "AI-beoordeling", new="aan" if wanted else "uit")
    jobs.notify()
    return back(found, "/admin#ai", "De AI-beoordeling staat aan." if wanted else "De AI-beoordeling staat uit. Lopende aanvragen worden nog afgemaakt.")


@router.post("/admin/ai/starten")
def start_ai(found=Depends(admin), data=Depends(admin_form)):
    if not ai.is_on():
        return back(found, "/admin#ai", "Zet de AI-beoordeling eerst aan.", "fout")
    day, force = _day(data.get("dag")), data.get("opnieuw") == "1"
    given = str(data.get("number", "")).strip()
    number = _number(given)
    if number is None and (force or given):
        return back(found, "/admin#ai", "Vul een geldig koppelnummer in. Alleen zonder nieuwe beoordeling mag het leeg blijven.", "fout")
    pairs = [judging.pair_by_number(number)] if number is not None else db.rows("SELECT id FROM pairs")
    count = sum(jobs.add_ai(p["id"], day, force) for p in pairs)
    if force and count:
        db.audit(found["username"], "AI opnieuw gestart", number, day)
    return back(found, f"/?dag={day}", f"{count} AI-beoordelingen gestart. Bestaande resultaten zijn hergebruikt." if not force else f"{count} nieuwe AI-beoordelingen gestart.")


@router.post("/admin/model")
def save_model(request: Request, found=Depends(admin), data=Depends(admin_form)):
    text, prompt = str(data.get("model_yaml", "")), str(data.get("prompt", ""))
    try:
        version = scoring.save_version(text, prompt, found["username"], str(data.get("note", "")).strip()[:200])
    except scoring.ModelError as exc:
        return _admin(request, 400, model_error=str(exc), model_yaml=text, prompt=prompt)
    if version is None:
        return back(found, "/admin#model", "Er is niets gewijzigd.")
    return back(found, "/admin#model", f"Versie {version} is opgeslagen. Scores die hierdoor veranderen, zijn gemarkeerd als verouderd.")


@router.post("/admin/instellingen")
def save_settings(found=Depends(admin), data=Depends(admin_form)):
    chosen = str(data.get("overzicht_dag", ""))
    db.set_setting("overzicht_dag", chosen if chosen in ("1", "2") else "auto")
    for day in scoring.DAYS:
        value = str(data.get(f"klok_{day}", ""))
        if value and days.local(value) is None:
            return back(found, "/admin#instellingen", "De eindtijd klopt niet.", "fout")
        db.set_setting(f"klok_{day}", value)
        until = data.get(f"sluit_{day}")
        if until is not None:  # a page from before this setting existed does not send it
            if until and days.local(str(until)) is None:
                return back(found, "/admin#instellingen", "De sluitingstijd klopt niet.", "fout")
            db.set_setting(f"sluit_{day}", until)
    return back(found, "/admin#instellingen", "De instellingen zijn opgeslagen.")


@router.post("/admin/gebruikers")
def add_user(request: Request, found=Depends(admin), data=Depends(admin_form)):
    password = secrets.token_urlsafe(9)
    username, role = str(data.get("username", "")).strip(), str(data.get("role", ""))
    try:
        with db.tx():
            if not security.may_manage(found, role):
                raise security.AuthError("Je mag deze rol niet geven.")
            security.create_user(username, str(data.get("name", "")), password, role, found["username"])
    except security.AuthError as exc:
        return back(found, "/admin#gebruikers", str(exc), "fout")
    return _admin(request, new_login={"username": username, "password": password})


@router.post("/admin/gebruikers/{user_id}")
def edit_user(request: Request, user_id: int, found=Depends(admin), data=Depends(admin_form)):
    try:
        if data.get("actie") == "wachtwoord":
            password = secrets.token_urlsafe(9)
            username = security.reset_password(user_id, password, found)
            return _admin(request, new_login={"username": username, "password": password})
        security.change_user(user_id, str(data.get("role", "")), data.get("active") == "1", found)
    except security.AuthError as exc:
        return back(found, "/admin#gebruikers", str(exc), "fout")
    return back(found, "/admin#gebruikers", "Het account is gewijzigd.")


@router.post("/admin/backup")
def make_backup(found=Depends(admin), data=Depends(admin_form)):
    path = backup.create()
    db.audit(found["username"], "back-up gemaakt", field=path.name)
    return back(found, "/admin#backup", f"De back-up {path.name} is gemaakt.")


@router.get("/admin/backup/{name}")
def download_backup(name: str, found=Depends(admin)):
    if name not in {b["name"] for b in backup.listing()}:
        raise NotFound("Deze back-up bestaat niet.", "Bij Beheer staan de back-ups die er wel zijn.")
    db.audit(found["username"], "back-up gedownload", field=name)
    return FileResponse(settings.backups_dir / name, media_type="application/zip", filename=name)


@router.post("/admin/terugzetten")
def restore(found=Depends(superadmin), data=Depends(admin_form)):
    """Superadmin only: a backup contains the accounts, so an edited one could give its maker any role."""
    upload = data.get("file")
    if not hasattr(upload, "file") or not upload.filename:
        return back(found, "/admin#backup", "Kies eerst een back-upbestand.", "fout")
    with tempfile.NamedTemporaryFile(dir=settings.tmp_dir, suffix=".zip", delete=False) as handle:
        while chunk := upload.file.read(1 << 20):
            handle.write(chunk)
    path = Path(handle.name)
    try:
        backup.queue_restore(path)
    except backup.RestoreError as exc:
        return back(found, "/admin#backup", str(exc), "fout")
    finally:
        path.unlink(missing_ok=True)
    db.audit(found["username"], "back-up klaargezet om terug te zetten")
    return back(found, "/admin#backup", "De back-up is gecontroleerd en staat klaar. Herstart de container om hem terug te zetten.")


@router.post("/admin/verwijderen")
def purge(request: Request, found=Depends(admin), data=Depends(admin_form)):
    if str(data.get("bevestiging", "")).strip() != "VERWIJDER ALLES":
        return back(found, "/admin#verwijderen", "Typ precies VERWIJDER ALLES om door te gaan.", "fout")
    try:
        security.check_current(found, str(data.get("password", "")), _address(request))
    except security.AuthError as exc:
        return back(found, "/admin#verwijderen", str(exc), "fout")
    backup.purge(found["username"])
    return back(found, "/admin#verwijderen", "Alle gegevens van deelnemers zijn verwijderd, ook de PDF's en back-ups in deze app.")
