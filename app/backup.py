"""Backup, restore and deletion of all participant data."""
import hashlib
import json
import logging
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from . import db
from .settings import settings
from .snapshots import AMSTERDAM

log = logging.getLogger("blogboek.backup")
DB_NAME = "blogboek.sqlite"
MAX_RESTORE = 4 * 1024**3


class RestoreError(Exception):
    """Dutch message for the user."""


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def create() -> Path:
    """Consistent copy of the database plus uploads, with a checksum per file."""
    stamp = datetime.now(AMSTERDAM).strftime("%Y%m%d-%H%M%S-%f")[:-3]
    target = settings.backups_dir / f"blogboek-{stamp}.zip"
    with tempfile.TemporaryDirectory(dir=settings.tmp_dir) as folder:
        copy = Path(folder) / DB_NAME
        db.con().execute("VACUUM INTO ?", (str(copy),))
        cleaned = sqlite3.connect(copy)
        cleaned.execute("DELETE FROM sessions")  # a stolen backup must not contain usable logins
        cleaned.commit()
        cleaned.close()
        files = {DB_NAME: copy, **{f"uploads/{p.name}": p for p in settings.uploads_dir.glob("*.pdf")}}
        partial = target.with_suffix(".part")
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, path in files.items():
                archive.write(path, name)
            archive.writestr("manifest.json", json.dumps({"made": stamp, "files": {n: _sha(p) for n, p in files.items()}}))
        partial.replace(target)
    return target


def _layout(con) -> set:
    return set(con.execute("SELECT type, name, sql FROM sqlite_master").fetchall())


def _expected_layout() -> set:
    fresh = sqlite3.connect(":memory:")
    try:
        fresh.executescript(db.SCHEMA)
        return _layout(fresh)
    finally:
        fresh.close()


def unpack(archive_path: Path, folder: Path):
    """Extract and verify a backup into `folder`. Raises RestoreError and leaves live data alone."""
    try:
        with zipfile.ZipFile(archive_path) as archive:
            manifest = json.loads(archive.read("manifest.json"))["files"]
            if DB_NAME not in manifest or sum(i.file_size for i in archive.infolist()) > MAX_RESTORE:
                raise RestoreError("Dit is geen geldige back-up van Blogboek.")
            (folder / "uploads").mkdir(parents=True, exist_ok=True)
            for name, digest in manifest.items():
                pure = Path(name)
                if name != DB_NAME and (pure.parent != Path("uploads") or pure.suffix != ".pdf" or pure.name.startswith(".")):
                    raise RestoreError("De back-up bevat een onverwacht bestand.")
                with archive.open(name) as source, (folder / pure).open("wb") as sink:
                    shutil.copyfileobj(source, sink)
                if _sha(folder / pure) != digest:
                    raise RestoreError("De back-up is beschadigd.")
        check = sqlite3.connect(folder / DB_NAME)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreError("De database in de back-up is niet geldig.")
            if _layout(check) != _expected_layout():  # also refuses added triggers, which would run in the live database
                raise RestoreError("Deze back-up is gewijzigd of komt uit een andere versie van Blogboek.")
            check.execute("DELETE FROM sessions")
            check.commit()
        finally:
            check.close()
    except (zipfile.BadZipFile, KeyError, ValueError, sqlite3.DatabaseError, OSError) as exc:
        raise RestoreError("Dit bestand is geen geldige back-up van Blogboek.") from exc


def queue_restore(archive_path: Path):
    """Check a backup and put it ready; it is applied at the next start of the container."""
    with tempfile.TemporaryDirectory(dir=settings.tmp_dir) as folder:
        unpack(archive_path, Path(folder))
    for old in settings.restore_dir.glob("*.zip"):
        old.unlink()
    shutil.move(str(archive_path), settings.restore_dir / "terugzetten.zip")


def apply_pending() -> bool:
    """Called before the database opens. A bad archive is set aside and the current data stays."""
    waiting = sorted(settings.restore_dir.glob("*.zip"))
    if not waiting:
        return False
    archive = waiting[-1]
    try:
        with tempfile.TemporaryDirectory(dir=settings.tmp_dir) as name:
            folder = Path(name)
            unpack(archive, folder)
            if settings.db_path.exists():
                db.reset_connections()
                try:
                    create()
                    db.con().close()
                except sqlite3.DatabaseError:  # a broken database is often the reason for the restore
                    shutil.copy2(settings.db_path, settings.backups_dir / "blogboek-kapot.sqlite")
                db.reset_connections()
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(f"{settings.db_path}{suffix}").unlink(missing_ok=True)
            (folder / DB_NAME).replace(settings.db_path)
            for old in settings.uploads_dir.glob("*.pdf"):
                old.unlink()
            for new in (folder / "uploads").glob("*.pdf"):
                new.replace(settings.uploads_dir / new.name)
    except RestoreError as exc:
        log.error("restore failed: %s", exc)
        archive.replace(archive.with_suffix(".mislukt"))
        return False
    archive.unlink()
    log.warning("backup restored")
    return True


def clear_tmp():
    """Leftovers of an interrupted upload, backup or restore can hold participant data."""
    shutil.rmtree(settings.tmp_dir, ignore_errors=True)
    settings.make_dirs()


def listing() -> list[dict]:
    return [{"name": p.name, "size": p.stat().st_size} for p in sorted(settings.backups_dir.glob("blogboek-*.zip"), reverse=True)]


def purge(username) -> None:
    """Delete everything about participants: database rows, PDFs, backups and waiting restores.

    Accounts, the scoring model and the total cost stay.
    """
    with db.tx() as c:
        total = c.execute("SELECT COALESCE(SUM(cost),0) FROM ai_runs").fetchone()[0]
        db.set_setting("kosten_vorige", total + float(db.get_setting("kosten_vorige", "0")))
        for table in ("jobs", "scores", "ai_runs", "pair_days", "snapshot_posts", "snapshots", "pairs", "audit"):
            c.execute(f"DELETE FROM {table}")
    for folder in (settings.uploads_dir, settings.backups_dir, settings.restore_dir):
        for path in folder.iterdir():
            if path.is_file():
                path.unlink()
    clear_tmp()
    db.con().execute("VACUUM")
    db.audit(username, "alle deelnemersgegevens verwijderd")
