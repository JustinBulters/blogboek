"""Create immutable snapshots of blogs. Which content counts for which day is decided in days.py."""
import hashlib
import os
import subprocess
import sys
import threading
import uuid
from dataclasses import replace

from . import days, db
from .readers import Blog, Post
from .settings import settings
from .textutil import html_to_text

MAX_PDF = 25 * 1024 * 1024
_pdf_slots = threading.Semaphore(2)


class SnapshotError(Exception):
    """Dutch message for the user."""


def store(pair_id, day, blog: Blog, url, username, source="web", file=None) -> int | None:
    """Save a new snapshot and make it the active one. Returns None when the content did not change."""
    posts, boundary, told = blog.posts, days.day2_start(), ""
    readings = days.history(pair_id, url) if source == "web" else []
    if day == 1 and readings:
        earlier = days.as_on_day_one(readings, posts, boundary)
        posts = [replace(post, **earlier[post.ext_id]) if post.ext_id in earlier else post for post in posts]
        if earlier:
            told = "Een of meer berichten zijn gewijzigd na de start van dag 2. Voor dag 1 telt de versie van daarvoor."
    posts = sorted(posts, key=lambda p: (p.published or "", p.ext_id))
    digest = hashlib.sha256(db.dumps([[p.ext_id, p.kind, p.title, p.html, p.published] for p in posts]).encode()).hexdigest()
    texts = [html_to_text(p.html) for p in posts]  # can take seconds for a huge blog, so not while the database is locked
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO pair_days(pair_id,day) VALUES(?,?)", (pair_id, day))
        current = c.execute("SELECT d.confirmed_at, d.snapshot_id, s.sha256, s.source, s.base_snapshot_id FROM pair_days d LEFT JOIN snapshots s "
                            "ON s.id=d.snapshot_id WHERE d.pair_id=? AND d.day=?", (pair_id, day)).fetchone()
        if current["confirmed_at"]:
            raise SnapshotError("De beoordeling is al bevestigd. Heropen die eerst.")
        base_id = db.value("SELECT snapshot_id FROM pair_days WHERE pair_id=? AND day=1", pair_id) if day == 2 else None
        base, base_posts = days.base_of(base_id)
        classified, warnings = days.classify(posts, texts, day, source, base, base_posts, days.known(readings, base, boundary) if day == 2 else {}, boundary)
        # The same blog can still split in another way, for example after an admin changed the start of day 2.
        if (current["sha256"], current["source"], current["base_snapshot_id"]) == (digest, source, base_id) and [
                (p.ext_id, state, counts) for p, _, state, counts in classified] == [
                (p["ext_id"], p["state"], p["score_text"]) for p in db.rows("SELECT ext_id, state, score_text FROM snapshot_posts WHERE snapshot_id=? ORDER BY ord", current["snapshot_id"])]:
            c.execute("UPDATE pair_days SET read_status='ok', read_message=? WHERE pair_id=? AND day=?",
                      (told or "Het blog is niet veranderd sinds de vorige momentopname.", pair_id, day))
            return None
        snapshot_id = c.execute(
            "INSERT INTO snapshots(pair_id,day,source,taken_at,taken_by,url,platform,file,sha256,base_snapshot_id,warnings) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pair_id, day, source, db.now(), username, url, blog.platform, file, digest, base_id, db.dumps(warnings))).lastrowid
        for n, (post, text, state, counts) in enumerate(classified):
            c.execute("INSERT INTO snapshot_posts(snapshot_id,ord,ext_id,kind,title,link,published,updated,html,text,state,score_text) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (snapshot_id, n, post.ext_id, post.kind, post.title, post.link, post.published, post.updated, post.html, text, state, counts))
        status = "ok" if posts else "leeg"
        message = told if posts else "Het blog bestaat, maar er staan nog geen berichten op."
        c.execute("UPDATE pair_days SET snapshot_id=?, read_status=?, read_message=? WHERE pair_id=? AND day=?",
                  (snapshot_id, status, message, pair_id, day))
        number = c.execute("SELECT number FROM pairs WHERE id=?", (pair_id,)).fetchone()["number"]
        db.audit(username, "momentopname", number, day, "sha256", current["sha256"] or "", digest)
    return snapshot_id


def store_pdf(pair_id, day, data: bytes, username) -> int | None:
    if len(data) > MAX_PDF:
        raise SnapshotError("De PDF is groter dan 25 MB.")
    if not data.startswith(b"%PDF-"):
        raise SnapshotError("Dit is geen PDF-bestand.")
    name = f"{uuid.uuid4().hex}.pdf"
    path = settings.uploads_dir / name
    path.write_bytes(data)
    try:
        # A hostile PDF can hang or eat memory, so extraction runs in its own limited process.
        with _pdf_slots:
            done = subprocess.run([sys.executable, "-m", "app.pdftext", str(path)], capture_output=True, timeout=60, env={"PATH": os.environ.get("PATH", "")})
        text = done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""
    except subprocess.TimeoutExpired:
        text = ""
    from html import escape
    html = "".join(f"<p>{escape(line)}</p>" for line in text.split("\n") if line.strip())
    digest = hashlib.sha256(data).hexdigest()
    try:
        saved = store(pair_id, day, Blog("PDF", [Post(f"pdf-{digest[:16]}", "PDF van het blog", html)]), "", username, "pdf", name)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if saved is None:
        path.unlink(missing_ok=True)
    return saved
