"""Application start, middleware and error pages."""
import logging
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import backup, db, jobs, judging, scoring, security, web
from .settings import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx2").setLevel(logging.WARNING)
log = logging.getLogger("blogboek")

SMALL_BODY, LARGE_BODY = 512 * 1024, 27 * 1024 * 1024
MAX_RESTORE_BODY = 1024 * 1024 * 1024
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' https: data:; font-src 'self'; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


class Guard:
    """Security headers, a body size limit and a same-origin check for every request that changes something."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        path = scope["path"]
        limit = MAX_RESTORE_BODY if path == "/admin/terugzetten" else LARGE_BODY if path.startswith("/pdf/") else SMALL_BODY

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message["headers"]}
                extra = {b"x-content-type-options": b"nosniff", b"referrer-policy": b"same-origin", b"x-frame-options": b"DENY",
                         b"content-security-policy": CSP.encode(), b"cache-control": b"no-cache" if path.startswith("/static/") else b"no-store",
                         b"permissions-policy": b"camera=(), microphone=(), geolocation=()", b"cross-origin-opener-policy": b"same-origin"}
                if settings.cookie_secure:
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                message["headers"] = [*message["headers"], *((k, v) for k, v in extra.items() if k not in have)]
            await send(message)

        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            if not self._same_origin(headers):
                return await PlainTextResponse("Deze aanvraag komt niet van Blogboek zelf.", 403)(scope, receive, send_with_headers)
            length = headers.get("content-length", "")
            if "transfer-encoding" in headers or not length.isdigit():
                return await PlainTextResponse("De grootte van de aanvraag ontbreekt.", 411)(scope, receive, send_with_headers)
            if int(length) > limit:
                return await PlainTextResponse("Het bestand is te groot.", 413)(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _same_origin(headers) -> bool:
        site = headers.get("sec-fetch-site")
        if site:
            return site in ("same-origin", "none")
        origin = headers.get("origin", "")
        return origin.split("://")[-1].lower() in {headers.get("host", "").lower(), settings.public_host} - {""}


@asynccontextmanager
async def lifespan(app):
    settings.make_dirs()
    backup.clear_tmp()
    tempfile.tempdir = str(settings.tmp_dir)
    backup.apply_pending()
    db.init()
    scoring.seed()
    security.sync_superadmin()
    if not settings.practice and not settings.api_key:
        log.info("no API key set, AI scoring is not available")
    if settings.practice:
        log.info("practice mode: fake blogs, fake AI, separate database")
    jobs.start()
    yield
    jobs.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(Guard)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(web.router)


@app.exception_handler(web.LoginNeeded)
async def login_needed(request: Request, exc):
    if request.headers.get("accept", "").startswith("application/json") or request.headers.get("x-partial"):
        return JSONResponse({"message": "Je bent uitgelogd. Log opnieuw in."}, 401)
    return RedirectResponse(exc.target, 303)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    return web.error_page(request, 404, "Deze pagina bestaat niet.", "Controleer het adres op typfouten, of ga terug en zoek vanaf daar verder.")


@app.exception_handler(judging.UnknownPair)
async def unknown_pair(request: Request, exc):
    return web.error_page(request, 404, str(exc), "Controleer het nummer. Is het koppel nieuw? Vul het nummer dan in op het overzicht.")


@app.exception_handler(web.NotFound)
async def gone(request: Request, exc):
    return web.error_page(request, 404, str(exc), exc.hint)


@app.exception_handler(web.Forbidden)
async def forbidden(request: Request, exc):
    return web.error_page(request, 403, str(exc))


@app.exception_handler(422)
@app.exception_handler(400)
async def bad_request(request: Request, exc):
    return web.error_page(request, 400, "De aanvraag klopt niet.")


@app.exception_handler(Exception)
async def crashed(request: Request, exc):
    log.error("request failed: %s %s: %s", request.method, request.url.path, type(exc).__name__)
    return web.error_page(request, 500, "Er ging iets mis in de app. Probeer het opnieuw.")
