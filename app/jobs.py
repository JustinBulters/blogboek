"""Durable job queue in SQLite with worker threads. Jobs survive a restart and never run twice at once."""
import json
import logging
import random
import threading
import time

from . import ai, db, scoring
from .readers import Unreadable, read_blog
from .safe_http import FetchError
from .settings import settings
from .snapshots import SnapshotError, store
from .textutil import text_length

log = logging.getLogger("blogboek.jobs")
MAX_ATTEMPTS = {"check": 2, "snapshot": 3, "ai": 6}
backoff_base = 3.0  # tests lower this
_stop = threading.Event()
_wake = threading.Condition()
_threads: list[threading.Thread] = []
_pause_until = 0.0


def notify():
    with _wake:
        _wake.notify_all()


def _add(kind, dedupe, payload) -> bool:
    with db.tx() as c:
        added = c.execute("INSERT OR IGNORE INTO jobs(kind,dedupe,payload,created_at) VALUES(?,?,?,?)",
                          (kind, dedupe, db.dumps(payload), db.now())).rowcount
    if added:
        notify()
    return bool(added)


def add_check(pair_id):
    return _add("check", f"check:{pair_id}", {"pair_id": pair_id})


def add_snapshot(pair_id, day, username) -> bool:
    """Queue a snapshot. Skips pairs without a URL and days that are already confirmed."""
    pair = db.row("SELECT p.url, d.confirmed_at FROM pairs p LEFT JOIN pair_days d ON d.pair_id=p.id AND d.day=? WHERE p.id=?", day, pair_id)
    if not pair or not pair["url"] or pair["confirmed_at"]:
        return False
    with db.tx() as c:
        added = _add("snapshot", f"snapshot:{pair_id}:{day}", {"pair_id": pair_id, "day": day, "user": username})
        if added:
            c.execute("INSERT OR IGNORE INTO pair_days(pair_id,day) VALUES(?,?)", (pair_id, day))
            c.execute("UPDATE pair_days SET read_status='bezig', read_message='' WHERE pair_id=? AND day=?", (pair_id, day))
    return added


def add_ai(pair_id, day, force=False) -> int:
    """Queue both AI runs for the active snapshot. Existing results are reused unless `force`."""
    if not ai.is_on():
        return 0
    found = db.row("SELECT d.snapshot_id, d.confirmed_at, p.category FROM pair_days d JOIN pairs p ON p.id=d.pair_id "
                   "WHERE d.pair_id=? AND d.day=?", pair_id, day)
    if not found or not found["snapshot_id"] or found["confirmed_at"]:
        return 0
    length = sum(len(r["title"]) + len(r["score_text"]) if text_length(r["score_text"]) else 0 for r in db.rows(
        "SELECT title, score_text FROM snapshot_posts WHERE snapshot_id=? AND state!='same'", found["snapshot_id"]))
    if not 0 < length <= ai.MAX_CHARS:
        return 0
    model, queued = scoring.active(), 0
    print_ = model.ai_fingerprint(day, found["category"])
    key = (found["snapshot_id"], print_, settings.model_label)
    with db.tx() as c:
        force_no = c.execute("SELECT COALESCE(MAX(force_no),0) FROM ai_runs WHERE snapshot_id=? AND fingerprint=? AND model=?", key).fetchone()[0]
        busy = c.execute("SELECT 1 FROM ai_runs WHERE snapshot_id=? AND fingerprint=? AND model=? AND status IN ('queued','running')", key).fetchone()
        if force and not busy:
            force_no += 1
        for run_no in ai.RUNS:
            c.execute("INSERT OR IGNORE INTO ai_runs(snapshot_id,version_id,fingerprint,model,run_no,force_no,status) "
                      "VALUES(?,?,?,?,?,?,'queued')", (key[0], model.id, print_, key[2], run_no, force_no))
            run = c.execute("SELECT id, status FROM ai_runs WHERE snapshot_id=? AND fingerprint=? AND model=? AND run_no=? AND force_no=?",
                            (*key, run_no, force_no)).fetchone()
            if run["status"] == "done":
                continue
            if run["status"] == "failed":
                c.execute("UPDATE ai_runs SET status='queued', error='' WHERE id=?", (run["id"],))
            queued += _add("ai", f"ai:{run['id']}", {"run_id": run["id"]})
    return queued


def recover():
    """After a restart: put interrupted work back in the queue."""
    with db.tx() as c:
        for job in c.execute("SELECT * FROM jobs WHERE status='running' AND kind!='ai'").fetchall():
            _crashed(job)  # keeps the attempt count, so a blog that kills the app is given up after 3 tries
        c.execute("UPDATE jobs SET status='queued', run_after=0, attempts=MAX(0,attempts-1) WHERE status='running'")
        c.execute("UPDATE ai_runs SET status='queued' WHERE status='running'")
        c.execute("DELETE FROM jobs WHERE status='done'")


def _claim(kinds):
    marks = ",".join("?" * len(kinds))
    query = f"SELECT id FROM jobs WHERE status='queued' AND kind IN ({marks}) AND run_after<=? ORDER BY run_after, id LIMIT 1"
    if db.row(query, *kinds, time.time()) is None:
        return None
    with db.tx() as c:
        found = c.execute(query, (*kinds, time.time())).fetchone()
        if found is None:
            return None
        return c.execute("UPDATE jobs SET status='running', attempts=attempts+1 WHERE id=? RETURNING *", (found["id"],)).fetchone()


def _finish(job, status, error=""):
    with db.tx() as c:
        c.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (status, error, job["id"]))


def _again(job, error, after=None) -> bool:
    if job["attempts"] >= MAX_ATTEMPTS[job["kind"]]:
        return False
    wait = min(60.0, backoff_base * 2 ** (job["attempts"] - 1)) * random.uniform(0.8, 1.3)
    with db.tx() as c:
        c.execute("UPDATE jobs SET status='queued', run_after=?, error=? WHERE id=?", (time.time() + max(wait, after or 0), error, job["id"]))
    return True


def _run_check(job, data):
    pair = db.row("SELECT * FROM pairs WHERE id=?", data["pair_id"])
    if pair is None:
        return _finish(job, "done")
    try:
        blog = read_blog(pair["url"])
        length = sum(text_length(p.html) for p in blog.posts)
        status, message = ("ok", f"{blog.platform}, {len(blog.posts)} berichten") if length else ("leeg", "Bereikbaar, maar nog zonder tekst")
    except (Unreadable, FetchError) as exc:
        if getattr(exc, "retry", False) and _again(job, str(exc)):
            return
        status, message = "fout", str(exc)
    with db.tx() as c:
        c.execute("UPDATE pairs SET check_status=?, check_message=?, checked_at=? WHERE id=?", (status, message, db.now(), pair["id"]))
        _finish(job, "done")


def _run_snapshot(job, data):
    pair_id, day = data["pair_id"], data["day"]
    pair = db.row("SELECT * FROM pairs WHERE id=?", pair_id)
    if pair is None:
        return _finish(job, "done")
    try:
        blog = read_blog(pair["url"])
        store(pair_id, day, blog, pair["url"], data["user"])
    except (Unreadable, FetchError, SnapshotError) as exc:
        if getattr(exc, "retry", False) and _again(job, str(exc)):
            return
        with db.tx() as c:
            c.execute("UPDATE pair_days SET read_status='onleesbaar', read_message=? WHERE pair_id=? AND day=? AND confirmed_at IS NULL", (str(exc), pair_id, day))
            _finish(job, "failed", str(exc))
        return
    with db.tx():  # together, or a crash in between leaves the blog without AI proposals
        _finish(job, "done")
        add_ai(pair_id, day)


def _run_ai(job, data):
    global _pause_until
    run_id = data["run_id"]

    def fail(message):
        with db.tx() as c:
            c.execute("UPDATE ai_runs SET status='failed', error=?, finished_at=? WHERE id=?", (message, db.now(), run_id))
            _finish(job, "failed", message)

    try:
        ai.execute(run_id)
    except ai.Stop as exc:
        # Switch the AI off and keep the job, so switching it on again continues where it stopped.
        with db.tx() as c:
            db.set_setting("ai_aan", "0")
            db.set_setting("ai_melding", str(exc))
            c.execute("UPDATE ai_runs SET status='queued' WHERE id=?", (run_id,))
            c.execute("UPDATE jobs SET status='queued', attempts=attempts-1, error=? WHERE id=?", (str(exc), job["id"]))
        log.warning("AI switched off: %s", exc)
        return
    except ai.Retry as exc:
        wait = exc.after or 0
        if exc.pause:
            _pause_until = max(_pause_until, time.time() + (exc.after or backoff_base))
        with db.tx() as c:
            c.execute("UPDATE ai_runs SET status='queued', error=? WHERE id=?", (str(exc), run_id))
        if not _again(job, str(exc), wait):
            fail(f"{exc} De AI-beoordeling is na {job['attempts']} pogingen gestopt.")
        return
    except ai.Problem as exc:
        return fail(str(exc))
    _finish(job, "done")


_HANDLERS = {"check": _run_check, "snapshot": _run_snapshot, "ai": _run_ai}


def step(kinds) -> bool:
    """Run one job if there is one."""
    if "ai" in kinds and (time.time() < _pause_until or not ai.is_on()):
        return False
    job = _claim(kinds)
    if job is None:
        return False
    try:
        _HANDLERS[job["kind"]](job, json.loads(job["payload"]))
    except Exception as exc:
        # Log the type only: messages can contain blog text.
        log.error("job %s (%s) crashed: %s", job["id"], job["kind"], type(exc).__name__)
        _crashed(job)
    return True


def _crashed(job):
    message = "Er ging iets mis in de app. Probeer het opnieuw."
    if _again(job, message):
        return
    data = json.loads(job["payload"])
    with db.tx() as c:
        if job["kind"] == "snapshot":
            c.execute("UPDATE pair_days SET read_status='onleesbaar', read_message=? WHERE pair_id=? AND day=?", (message, data["pair_id"], data["day"]))
        elif job["kind"] == "ai":
            c.execute("UPDATE ai_runs SET status='failed', error=? WHERE id=?", (message, data["run_id"]))
        _finish(job, "failed", message)


def _loop(kinds):
    while not _stop.is_set():
        try:
            busy = step(kinds)
        except Exception as exc:
            log.error("worker error: %s", type(exc).__name__)
            busy = False
        if not busy:
            with _wake:
                _wake.wait(timeout=1.0)


def start():
    recover()
    _stop.clear()
    plan = [("lezer", ("snapshot", "check"), settings.fetch_workers), ("ai", ("ai",), settings.ai_workers)]
    for name, kinds, count in plan:
        for n in range(count):
            thread = threading.Thread(target=_loop, args=(kinds,), name=f"{name}-{n}", daemon=True)
            thread.start()
            _threads.append(thread)


def stop(timeout=75):
    """Let running jobs finish, so a paid AI answer is not thrown away on a normal restart."""
    _stop.set()
    notify()
    until = time.monotonic() + timeout
    for thread in _threads:
        thread.join(max(0.1, until - time.monotonic()))
    _threads.clear()


def healthy() -> bool:
    return bool(_threads) and all(t.is_alive() for t in _threads)
