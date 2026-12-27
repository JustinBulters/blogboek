import os
import tempfile
from pathlib import Path

os.environ.update(DATA_DIR=tempfile.mkdtemp(), CONFIG_DIR=str(Path(__file__).parent.parent / "config"), COOKIE_SECURE="true",
                  PUBLIC_HOST="blogboek.example.nl", SUPERADMIN_USERNAME="baas", SUPERADMIN_PASSWORD="een-lang-wachtwoord", ANTHROPIC_API_KEY_SONNET="", OEFENMODUS="false")

import pytest
from fastapi.testclient import TestClient

from app import ai, db, jobs, judging, practice, scoring, security, snapshots
from app.main import app
from app.readers import Blog, Post
from app.settings import settings

PASSWORD = "een-lang-wachtwoord"
ORIGIN = {"origin": "https://blogboek.example.nl"}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    """A new database per test, practice mode on, no waiting and no random failures."""
    monkeypatch.setattr(settings, "data_root", tmp_path)
    monkeypatch.setattr(settings, "practice", True)
    monkeypatch.setattr(practice, "slow_down", 0)
    monkeypatch.setattr(practice, "maybe_fail", lambda retry: None)
    monkeypatch.setattr(jobs, "backoff_base", 0)
    monkeypatch.setattr(jobs, "_pause_until", 0)
    monkeypatch.setattr(ai, "_cached_client", None)
    practice._failed_once.clear()
    db.reset_connections()
    db.init()
    scoring.seed()
    yield
    db.reset_connections()


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(security, "hash_password", lambda p, cached={}: cached.setdefault(p, security._hasher.hash(p)))
    ids = {name: security.create_user(name, name.capitalize(), PASSWORD, role, "test", must_change=False)
           for name, role in (("admin", "admin"), ("anna", "judge"), ("bram", "judge"))}
    return {name: {"id": i, "username": name, "role": "admin" if name == "admin" else "judge"} for name, i in ids.items()}


class Browser(TestClient):
    csrf = ""

    def login(self, name, password=PASSWORD):
        self.cookies.clear()
        reply = self.post("/login", data={"username": name, "password": password}, headers=ORIGIN)
        self.csrf = db.value("SELECT csrf FROM sessions ORDER BY rowid DESC LIMIT 1", default="")
        return reply

    def submit(self, path, files=None, **data):
        return self.post(path, data={"csrf": self.csrf, **data}, files=files, headers=ORIGIN)

    def judge(self, path, body):
        return self.post(path, json=body, headers={**ORIGIN, "x-csrf": self.csrf, "accept": "application/json"})


@pytest.fixture
def browser(people):
    def make(name=None):
        client = Browser(app, base_url="https://blogboek.example.nl", follow_redirects=False)
        if name:
            assert client.login(name).status_code == 303
        return client
    return make


@pytest.fixture
def boss(browser):
    """The superadmin from .env, logged in."""
    security.sync_superadmin()
    return browser("baas")


def work(*kinds):
    """Run queued jobs until nothing is left."""
    for _ in range(3000):
        if not any([jobs.step((kind,)) for kind in kinds or ("check", "snapshot", "ai")]):
            return
    raise AssertionError("the queue does not become empty")


def with_posts(text, day1="1JSV, 2JS, 3JSV, 4V", day2="5JSV, 6V, 6JS, 7JSV"):
    """The scoring model with another list of posts. This one is made up: the real list is only in the app."""
    for day, posts in ((1, day1), (2, day2)):
        old = f"  {day}: [Post 1, Post 2, Post 3, Post 4]\n"
        assert text.count(old) == 1
        text = text.replace(old, f"  {day}: [{posts}]\n")
    return text


def enter_posts():
    """What an admin does in Beheer: enter a list with letters."""
    text = db.value("SELECT model_yaml FROM scoring_versions ORDER BY id DESC LIMIT 1")
    scoring.save_version(with_posts(text), scoring.active().prompt, "admin", "")
    return scoring.active()


TEXT = "Wij zijn koppel 101 van scouting De Oefenaars. " * 6


def make_blog(*extra, text=TEXT):
    return Blog("Test", [Post("p1", "Wie zijn wij", f"<p>{text}</p>", "2026-12-28T10:00:00+01:00"), *extra])


def make_pair(number=101, day=1, blog=None, url=None):
    pair_id, _ = judging.add_pair(number, None, url or f"https://koppel-{number}.oefen.invalid", "test")
    if blog is not False:
        snapshots.store(pair_id, day, blog or make_blog(), "https://koppel.oefen.invalid", "test")
    return pair_id


def full_scores(day=1, category="junioren", **values):
    """Every part ticked and the free criterion at 7, unless changed through `values`."""
    model, scores = scoring.active(), {}
    for c in model.criteria(day):
        checks = {i: True for i in model.check_ids(c, model.posts(day, category))}
        if c["soort"] == "niveaus":
            checks = {"level": c["max"]}
        scores[c["id"]] = {"value": 7 if c["soort"] == "vrij" else c["max"], "checks": checks, "reason": ""}
    for item in model.items(day, category):
        scores[item["id"]] = {"value": 5, "checks": {}, "reason": ""}
    for key, change in values.items():
        scores[key] = {**scores[key], **change}
    return scores


def payload(number=101, day=1, **more):
    snapshot = db.value("SELECT d.snapshot_id FROM pair_days d JOIN pairs p ON p.id=d.pair_id WHERE p.number=? AND d.day=?", number, day)
    return {"version": scoring.active().id, "snapshot": snapshot, "scores": full_scores(day), "remark": "", **more}
