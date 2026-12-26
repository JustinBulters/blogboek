import sqlite3

import pytest

from app import db, snapshots
from app.readers import Blog, Post
from app.textutil import IMAGE_MARK
from conftest import TEXT, make_blog, make_pair


def posts_of(pair_id, day):
    return db.rows("SELECT sp.* FROM snapshot_posts sp JOIN pair_days d ON d.snapshot_id=sp.snapshot_id WHERE d.pair_id=? AND d.day=? ORDER BY ord", pair_id, day)


def new_post(name="p2", text="We liepen naar post 5. ", when="2026-12-29T12:00:00+01:00"):
    return Post(name, name, f"<p>{text * 10}</p>", when)


def test_day_two_counts_only_new_and_changed_text():
    pair = make_pair(blog=make_blog(new_post("p2", "Oude tekst. ", "2026-12-28T15:00:00+01:00")))
    edited = Post("p2", "p2", f"<p>{'Oude tekst. ' * 10}</p><p>Later toegevoegd stuk over post 5.</p>", "2026-12-28T15:00:00+01:00")
    snapshots.store(pair, 2, make_blog(edited, new_post("p3")), "u", "test")
    first, second, third = posts_of(pair, 2)
    assert (first["state"], first["score_text"]) == ("same", "")
    assert (second["state"], second["score_text"]) == ("changed", "Later toegevoegd stuk over post 5.")
    assert third["state"] == "new"


def test_day_two_without_day_one_uses_the_date():
    pair = make_pair(blog=False)
    snapshots.store(pair, 2, make_blog(new_post()), "u", "test")
    assert [p["state"] for p in posts_of(pair, 2)] == ["same", "new"]
    assert "geen_dag1" in db.value("SELECT warnings FROM snapshots")


def test_late_day_one_snapshot_ignores_day_two_posts():
    pair = make_pair(blog=make_blog(new_post()))
    assert [p["state"] for p in posts_of(pair, 1)] == ["new", "same"]
    snapshots.store(pair, 2, make_blog(new_post()), "u", "test")
    assert [p["state"] for p in posts_of(pair, 2)] == ["same", "new"]


def test_new_photos_count_as_change():
    pair = make_pair()
    snapshots.store(pair, 2, make_blog(text=f"{TEXT}</p><img src='https://x/y.jpg'><p>"), "u", "test")
    assert posts_of(pair, 2)[0]["score_text"] == IMAGE_MARK


def test_repeated_snapshot_changes_nothing():
    pair = make_pair()
    assert snapshots.store(pair, 1, make_blog(), "u", "test") is None
    assert db.value("SELECT COUNT(*) FROM snapshots") == 1


@pytest.mark.parametrize("statement", ["UPDATE snapshots SET sha256='x'", "UPDATE snapshot_posts SET text='x'"])
def test_snapshots_cannot_be_changed(statement):
    make_pair()
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.con().execute(statement)


def test_contact_details_never_reach_the_scoring_text():
    pair = make_pair(blog=make_blog(text=f"{TEXT} mail jan@example.nl of bel 06-12345678"))
    assert "example.nl" not in posts_of(pair, 1)[0]["score_text"] and "12345678" not in posts_of(pair, 1)[0]["score_text"]


def make_pdf(text):
    stream = f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET".encode()
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (n, body)
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


def test_pdf_is_read_and_day_two_compares_lines():
    pair = make_pair(blog=False)
    assert snapshots.store_pdf(pair, 1, make_pdf("Wij zijn koppel 101"), "test")
    assert posts_of(pair, 1)[0]["text"] == "Wij zijn koppel 101"
    assert snapshots.store_pdf(pair, 1, make_pdf("Wij zijn koppel 101"), "test") is None
    assert len(list(snapshots.settings.uploads_dir.iterdir())) == 1


@pytest.mark.parametrize("data,message", [(b"<html>", "geen PDF"), (b"%PDF-" + b"x" * snapshots.MAX_PDF, "groter dan")])
def test_other_files_are_refused(data, message):
    with pytest.raises(snapshots.SnapshotError, match=message):
        snapshots.store_pdf(make_pair(blog=False), 1, data, "test")


def test_broken_pdf_is_kept_for_a_human():
    pair = make_pair(blog=False)
    assert snapshots.store_pdf(pair, 1, b"%PDF-1.4 kapot", "test")
    assert db.value("SELECT warnings FROM snapshots") == '["weinig_tekst"]'
