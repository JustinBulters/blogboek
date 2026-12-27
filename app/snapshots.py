"""Create immutable snapshots and decide which content counts for which day."""
import hashlib
import os
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from . import db, scoring
from .readers import Blog, Post
from .settings import settings
from .textutil import IMAGE_MARK, added_lines, html_to_text, is_repeat, line_set, mask, photo_addresses, sentence_set, text_length

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
LITTLE_TEXT = 200
MAX_PDF = 25 * 1024 * 1024
_pdf_slots = threading.Semaphore(2)


class SnapshotError(Exception):
    """Dutch message for the user."""


def _local(stamp: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(stamp)
        return moment.astimezone(AMSTERDAM) if moment.tzinfo else moment.replace(tzinfo=AMSTERDAM)
    except (TypeError, ValueError, OverflowError):
        return None


def _base(pair_id):
    """Day 1 snapshot and its posts that counted for day 1."""
    snapshot = db.row("SELECT s.* FROM pair_days d JOIN snapshots s ON s.id=d.snapshot_id WHERE d.pair_id=? AND d.day=1", pair_id)
    if snapshot is None:
        return None, []
    return snapshot, db.rows("SELECT * FROM snapshot_posts WHERE snapshot_id=? AND state='new' ORDER BY ord", snapshot["id"])


def classify(posts, texts, day, source, base, base_posts, day2_from):
    """`texts` is the plain text of each post. Returns [(post, text, state, text that counts)], and a list of warnings."""
    boundary = day2_from.replace(tzinfo=AMSTERDAM)
    known = {p["ext_id"]: p["text"] for p in base_posts}
    base_text = "\n".join(f"{p['title']}\n{p['text']}" for p in base_posts)
    result, warnings = [], []
    # A PDF has no post ids, so then the only comparison possible is line by line.
    by_line = base is not None and "pdf" in (source, base["source"])
    base_lines, base_sentences = line_set(base_text) if by_line else set(), sentence_set(base_text)
    for post, text in zip(posts, texts):
        placed = _local(post.published)
        late = placed is not None and placed >= boundary
        state, counts = "new", text
        if day == 1 and late:
            state, counts = "same", ""
            warnings.append("dag1_laat")
        elif day == 2 and base is None:
            if placed is not None and not late:
                state, counts = "same", ""
        elif day == 2 and (post.ext_id in known or by_line):
            fresh = added_lines(line_set(known[post.ext_id]) if post.ext_id in known else base_lines, text)
            if not text_length(fresh) and IMAGE_MARK not in fresh:
                state, counts = "same", ""
            elif fresh != text:
                state, counts = "changed", fresh
        if day == 2 and base is not None and is_repeat(base_sentences, counts):
            warnings.append("kopie_dag1")
        result.append((post, text, state, mask(counts)))
    if day == 2 and base is None:
        warnings.append("geen_dag1")
    if sum(text_length(counts) for *_, counts in result) < LITTLE_TEXT:
        warnings.append("weinig_tekst")
    return result, sorted(set(warnings))


def photos_added(snapshot) -> dict[str, set[str]]:
    """Day 2: addresses of photos that were added to posts of day 1, by post id.

    In the text a new photo looks the same as an old one, so such a post can seem unchanged. Only the addresses tell.
    """
    if snapshot["day"] != 2 or not snapshot["base_snapshot_id"]:
        return {}
    before = {post["ext_id"]: post["html"] for post in db.rows("SELECT ext_id, html FROM snapshot_posts WHERE snapshot_id=?", snapshot["base_snapshot_id"])}
    found = {}
    for post in db.rows("SELECT ext_id, html FROM snapshot_posts WHERE snapshot_id=? AND state!='new'", snapshot["id"]):
        if post["ext_id"] in before and "<img" in post["html"]:
            fresh = photo_addresses(post["html"]) - photo_addresses(before[post["ext_id"]])
            if fresh:
                found[post["ext_id"]] = fresh
    return found


def store(pair_id, day, blog: Blog, url, username, source="web", file=None) -> int | None:
    """Save a new snapshot and make it the active one. Returns None when the content did not change."""
    model = scoring.active()
    posts = sorted(blog.posts, key=lambda p: (p.published or "", p.ext_id))
    digest = hashlib.sha256(db.dumps([[p.ext_id, p.kind, p.title, p.html, p.published] for p in posts]).encode()).hexdigest()
    texts = [html_to_text(p.html) for p in posts]  # can take seconds for a huge blog, so not while the database is locked
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO pair_days(pair_id,day) VALUES(?,?)", (pair_id, day))
        current = c.execute("SELECT d.confirmed_at, s.sha256, s.source, s.base_snapshot_id FROM pair_days d LEFT JOIN snapshots s "
                            "ON s.id=d.snapshot_id WHERE d.pair_id=? AND d.day=?", (pair_id, day)).fetchone()
        if current["confirmed_at"]:
            raise SnapshotError("De beoordeling is al bevestigd. Heropen die eerst.")
        base, base_posts = _base(pair_id) if day == 2 else (None, [])
        base_id = base["id"] if base else None
        if (current["sha256"], current["source"], current["base_snapshot_id"]) == (digest, source, base_id):
            c.execute("UPDATE pair_days SET read_status='ok', read_message=? WHERE pair_id=? AND day=?",
                      ("Het blog is niet veranderd sinds de vorige momentopname.", pair_id, day))
            return None
        classified, warnings = classify(posts, texts, day, source, base, base_posts, model.day2_from)
        snapshot_id = c.execute(
            "INSERT INTO snapshots(pair_id,day,source,taken_at,taken_by,url,platform,file,sha256,base_snapshot_id,warnings) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pair_id, day, source, db.now(), username, url, blog.platform, file, digest, base_id, db.dumps(warnings))).lastrowid
        for n, (post, text, state, counts) in enumerate(classified):
            c.execute("INSERT INTO snapshot_posts(snapshot_id,ord,ext_id,kind,title,link,published,updated,html,text,state,score_text) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (snapshot_id, n, post.ext_id, post.kind, post.title, post.link, post.published, post.updated, post.html, text, state, counts))
        status = "ok" if posts else "leeg"
        message = "" if posts else "Het blog bestaat, maar er staan nog geen berichten op."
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
