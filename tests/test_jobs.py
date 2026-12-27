"""Safe re-runs, retries, the rehearsal with 90 fake blogs, and a hard kill during a run."""
import os
import random
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest

from app import ai, db, jobs, judging, practice, scoring
from conftest import ORIGIN, make_blog, make_pair, work
from app import snapshots

REAL_FAILURES = practice.maybe_fail


def counts():
    return db.value("SELECT COUNT(*) FROM ai_runs"), db.value("SELECT COUNT(*) FROM ai_runs WHERE status='done'")


def test_running_again_reuses_results():
    db.set_setting("ai_aan", "1")
    pair = make_pair()
    assert jobs.add_ai(pair, 1) == 2 and jobs.add_ai(pair, 1) == 0
    work()
    assert counts() == (2, 2)
    assert jobs.add_ai(pair, 1) == 0
    jobs.add_snapshot(pair, 1, "test")
    assert not jobs.add_snapshot(pair, 1, "test")
    assert jobs.add_ai(pair, 1, force=True) == 2
    work("ai")
    assert counts() == (4, 4)


def test_new_text_or_prompt_gets_new_runs_and_old_ones_stay():
    db.set_setting("ai_aan", "1")
    pair = make_pair()
    jobs.add_ai(pair, 1)
    work("ai")
    snapshots.store(pair, 1, make_blog(text="Heel ander verhaal over de hike. " * 9), "u", "test")
    jobs.add_ai(pair, 1)
    work("ai")
    current = db.row("SELECT * FROM scoring_versions ORDER BY id DESC LIMIT 1")
    scoring.save_version(current["model_yaml"], current["prompt"] + "\nWees streng.", "admin", "")
    assert judging.overview(1)[0]["runs"] == []
    jobs.add_ai(pair, 1)
    work("ai")
    assert counts() == (6, 6) and len(judging.overview(1)[0]["runs"]) == 2


def test_a_crash_between_reading_and_queueing_keeps_the_ai_runs(monkeypatch):
    class Killed(BaseException):
        pass

    def killed(*args):
        raise Killed

    db.set_setting("ai_aan", "1")
    jobs.add_snapshot(make_pair(blog=False), 1, "test")
    with monkeypatch.context() as crash:
        crash.setattr(jobs, "add_ai", killed)
        with pytest.raises(Killed):
            jobs.step(("snapshot",))
    jobs.recover()
    work()
    assert counts() == (2, 2)


def test_confirmed_days_are_never_touched():
    pair = make_pair()
    db.con().execute("UPDATE pair_days SET confirmed_at='x', confirmed_by='test'")
    db.set_setting("ai_aan", "1")
    assert not jobs.add_snapshot(pair, 1, "test") and jobs.add_ai(pair, 1) == 0


def test_crash_in_a_handler_ends_in_a_clear_status(monkeypatch):
    monkeypatch.setattr(jobs, "read_blog", lambda url: 1 / 0)
    pair = make_pair(blog=False)
    jobs.add_snapshot(pair, 1, "test")
    work()
    assert judging.overview(1)[0]["status"] == "onleesbaar"


def test_unreadable_blog_keeps_the_previous_snapshot(monkeypatch):
    pair = make_pair(107)
    jobs.add_snapshot(pair, 1, "test")
    work()
    [row] = judging.overview(1)
    assert row["snapshot_id"] and "niet openbaar" in row["message"] and "onleesbaar" in row["flags"]


def test_rehearsal_with_90_blogs(monkeypatch):
    """Both days, with slow sites, unreadable blogs, simulated timeouts and rate limits."""
    random.seed(28)
    monkeypatch.setattr(practice, "maybe_fail", REAL_FAILURES)
    monkeypatch.setattr(practice, "slow_down", 0.01)
    monkeypatch.setattr(jobs, "backoff_base", 0.02)
    db.set_setting("ai_aan", "1")
    ids = [make_pair(n, blog=False) for n in [*range(101, 141), *range(201, 236), *range(301, 316)]]
    jobs.start()
    try:
        for day in (1, 2):
            db.set_setting("overzicht_dag", str(day))
            assert sum(jobs.add_snapshot(i, day, "test") for i in ids) == 90
            until = time.time() + 60
            while db.value("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')") and time.time() < until:
                time.sleep(0.05)
        assert jobs.healthy()
    finally:
        jobs.stop()
    failed_first = db.value("SELECT COUNT(*) FROM jobs WHERE kind='ai' AND attempts>1")
    for day in (1, 2):
        rows = judging.overview(day)
        unreadable = [p for p in rows if p["status"] == "onleesbaar"]
        assert {p["number"] % 20 for p in unreadable} == {7} and len(rows) == 90
        assert all(len(p["runs"]) == 2 for p in rows if p not in unreadable)
    assert failed_first > 0
    assert db.value("SELECT COUNT(*) FROM (SELECT 1 FROM ai_runs GROUP BY snapshot_id, fingerprint, model, run_no, force_no HAVING COUNT(*)>1)") == 0


def _start(folder, port):
    code = (f"import app.practice as p, app.jobs as j, uvicorn; p.slow_down=0.15; j.backoff_base=0.1; "
            f"uvicorn.run('app.main:app', port={port}, log_level='warning')")
    env = {**os.environ, "DATA_DIR": str(folder), "OEFENMODUS": "true", "COOKIE_SECURE": "false"}
    process = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).parent.parent, env=env)
    for _ in range(100):
        try:
            if httpx2.get(f"http://127.0.0.1:{port}/healthz", trust_env=False).status_code == 200:
                return process
        except httpx2.TransportError:
            pass
        time.sleep(0.1)
    process.kill()
    pytest.fail("the app does not start")


def test_kill_during_a_run_loses_no_scores_and_makes_no_duplicates(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    folder = tmp_path / "server"
    file = folder / "oefening" / "blogboek.sqlite"
    process = _start(folder, port)
    try:
        web = httpx2.Client(base_url=f"http://127.0.0.1:{port}", headers=ORIGIN, trust_env=False, timeout=20)

        def send(path, files=None, **data):
            token = re.search(r'name="csrf" value="([^"]+)"', web.get("/admin").text)
            return web.post(path, data={"csrf": token[1] if token else "", **data}, files=files)

        web.post("/login", data={"username": "baas", "password": "een-lang-wachtwoord"})
        lines = "\n".join(f"{n},junioren,https://koppel-{n}.oefen.invalid" for n in range(101, 141))
        send("/admin/import", files={"file": ("k.csv", f"koppelnummer,categorie,url\n{lines}")})
        send("/admin/ai", aan="1")
        send("/admin/momentopnamen", dag="1")
        query = lambda sql: db.connect(file).execute(sql).fetchone()[0]
        while query("SELECT COUNT(*) FROM ai_runs WHERE status='done'") < 15:
            time.sleep(0.05)
        send("/claim/101/1")
        page = web.get("/beoordelen/101/1").text
        snapshot, csrf = re.search(r'data-snapshot="(\d+)"', page)[1], re.search(r'data-csrf="([^"]+)"', page)[1]
        saved = web.post("/beoordelen/101/1", headers={"x-csrf": csrf, "accept": "application/json"}, json={
            "version": 1, "snapshot": int(snapshot), "scores": {"opmaak": {"value": 6.5}}})
        assert saved.status_code == 200, saved.text
        process.send_signal(signal.SIGKILL)
        process.wait()
        before = query("SELECT COUNT(*) FROM ai_runs WHERE status='done'")
        assert before < 76  # really killed halfway
        process = _start(folder, port)
        until = time.time() + 40
        while query("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')") and time.time() < until:
            time.sleep(0.1)
        assert query("SELECT value FROM scores WHERE key='opmaak'") == 6.5
        assert query("SELECT COUNT(*) FROM ai_runs WHERE status='done'") == query("SELECT COUNT(*) FROM ai_runs") == 76  # 38 readable blogs, twice
        assert query("SELECT COUNT(*) FROM snapshots") == 38
        assert query("PRAGMA integrity_check") == "ok"
    finally:
        process.kill()
        process.wait()
