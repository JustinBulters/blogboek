import json
import sqlite3
import zipfile

import pytest

from app import backup, db, jobs, judging, snapshots
from app.settings import settings
from conftest import ORIGIN, make_blog, make_pair, payload, work
from test_snapshots import make_pdf


@pytest.fixture
def filled(people):
    db.set_setting("ai_aan", "1")
    jobs.add_ai(make_pair(), 1)
    snapshots.store_pdf(make_pair(102, blog=False), 1, make_pdf("Blog van 102"), "anna")
    judging.claim(102, 1, people["anna"])
    judging.save(102, 1, people["anna"], payload(102), True)
    return people


def test_backup_can_be_restored(filled):
    archive = backup.create()
    db.con().execute("DELETE FROM scores")
    snapshots.store_pdf(make_pair(103, blog=False), 1, make_pdf("Later toegevoegd"), "anna")
    before = {p.name for p in settings.uploads_dir.iterdir()}
    copy = settings.data_dir / "upload.zip"
    copy.write_bytes(archive.read_bytes())
    backup.queue_restore(copy)
    assert db.value("SELECT COUNT(*) FROM scores") == 0  # nothing changes until the restart
    db.reset_connections()
    assert backup.apply_pending() and not backup.apply_pending()
    db.init()
    assert db.value("SELECT SUM(value) FROM scores") == 27 and db.value("SELECT COUNT(*) FROM pairs") == 2
    assert db.value("SELECT COUNT(*) FROM sessions") == 0
    [pdf] = settings.uploads_dir.iterdir()
    assert pdf.name in before and pdf.name == db.value("SELECT file FROM snapshots WHERE source='pdf'")
    assert len(backup.listing()) == 2  # the state before the restore was saved too


def test_backup_holds_no_logins(browser):
    browser("anna")
    with zipfile.ZipFile(backup.create()) as z:
        (settings.data_dir / "x.sqlite").write_bytes(z.read("blogboek.sqlite"))
    assert db.connect(settings.data_dir / "x.sqlite").execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def tamper(kind, target):
    source = backup.create()
    with zipfile.ZipFile(source) as z:
        files = {n: z.read(n) for n in z.namelist()}
    manifest = json.loads(files["manifest.json"])
    if kind == "changed":
        files["blogboek.sqlite"] = files["blogboek.sqlite"][:-1] + b"x"
    if kind == "slip":
        files["../../evil.pdf"] = b"x"
        manifest["files"]["../../evil.pdf"] = "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
    if kind == "script":
        files["uploads/evil.py"] = b"x"
        manifest["files"]["uploads/evil.py"] = "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"
    if kind == "no manifest":
        manifest = {}
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(target, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)


@pytest.mark.parametrize("kind", ["changed", "slip", "script", "no manifest", "text"])
def test_bad_backups_are_refused_and_data_stays(filled, kind):
    target = settings.data_dir / "fout.zip"
    target.write_bytes(b"geen zip") if kind == "text" else tamper(kind, target)
    with pytest.raises(backup.RestoreError):
        backup.queue_restore(target)
    target.rename(settings.restore_dir / "handmatig.zip")  # also when it is placed in the folder by hand
    assert not backup.apply_pending()
    db.reset_connections()
    assert db.value("SELECT SUM(value) FROM scores") == 27
    assert not (settings.data_dir.parent / "evil.pdf").exists()


def edited(sql):
    """A backup with a changed database and a correct checksum."""
    with zipfile.ZipFile(backup.create()) as z:
        files = {n: z.read(n) for n in z.namelist()}
    path, target = settings.data_dir / "edit.sqlite", settings.data_dir / "edit.zip"
    path.write_bytes(files["blogboek.sqlite"])
    con = sqlite3.connect(path)
    con.executescript(sql)
    con.close()
    manifest = json.loads(files["manifest.json"])
    files["blogboek.sqlite"] = path.read_bytes()
    manifest["files"]["blogboek.sqlite"] = backup._sha(path)
    files["manifest.json"] = json.dumps(manifest).encode()
    with zipfile.ZipFile(target, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return target


@pytest.mark.parametrize("sql", [
    "CREATE TRIGGER t AFTER UPDATE ON users BEGIN UPDATE users SET pw_hash='x'; END",
    "CREATE VIEW extra AS SELECT * FROM users",
    "ALTER TABLE users ADD COLUMN extra TEXT",
    "DROP TRIGGER snapshots_fixed"])
def test_a_backup_with_another_layout_is_refused(filled, sql):
    with pytest.raises(backup.RestoreError, match="andere versie"):
        backup.queue_restore(edited(sql))
    assert not any(settings.restore_dir.iterdir())


def test_logins_added_to_a_backup_are_removed(filled, tmp_path):
    archive = edited("INSERT INTO sessions(token_hash,user_id,csrf,created,seen) SELECT 'x' || id, id, 'x', 9e9, 9e9 FROM users")
    backup.unpack(archive, tmp_path / "uit")
    con = sqlite3.connect(tmp_path / "uit" / "blogboek.sqlite")
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0 and con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
    con.close()


def test_purge_removes_all_participant_data(filled, browser):
    work("ai")
    backup.create()
    admin = browser("admin")
    assert "VERWIJDER ALLES" in admin.submit("/admin/verwijderen", bevestiging="ja", password="x").headers["location"] or db.value("SELECT COUNT(*) FROM pairs") == 2
    admin.submit("/admin/verwijderen", bevestiging="VERWIJDER ALLES", password="fout")
    assert db.value("SELECT COUNT(*) FROM pairs") == 2
    admin.submit("/admin/verwijderen", bevestiging="VERWIJDER ALLES", password="een-lang-wachtwoord")
    for table in ("pairs", "snapshots", "snapshot_posts", "pair_days", "ai_runs", "scores", "jobs"):
        assert db.value(f"SELECT COUNT(*) FROM {table}") == 0
    assert db.value("SELECT COUNT(*) FROM audit") == 1 and db.value("SELECT COUNT(*) FROM users") == 3
    assert not list(settings.uploads_dir.iterdir()) and not backup.listing()
    raw = settings.db_path.read_bytes()
    assert b"scouting De Oefenaars" not in raw and b"koppel-101" not in raw


def test_download_only_lists_real_backups(browser):
    admin = browser("admin")
    name = backup.create().name
    assert admin.get(f"/admin/backup/{name}").content.startswith(b"PK")
    assert admin.get("/admin/backup/..%2Fblogboek.sqlite").status_code in (403, 404)
    assert admin.get("/admin/backup/blogboek.sqlite").status_code == 404


def test_only_the_superadmin_restores_through_the_browser(boss, browser):
    data = backup.create().read_bytes()
    admin = browser("admin")
    assert "/admin/terugzetten" not in admin.get("/admin").text
    reply = admin.submit("/admin/terugzetten", files={"file": ("b.zip", data)})
    assert reply.status_code == 403 and "Alleen de superbeheerder" in reply.text and not any(settings.restore_dir.iterdir())
    boss.submit("/admin/terugzetten", files={"file": ("b.zip", data)})
    assert "Herstart de container" in boss.get("/admin").text and any(settings.restore_dir.iterdir())
    assert not list(settings.tmp_dir.iterdir())
