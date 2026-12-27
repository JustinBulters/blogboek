"""Which text of a blog counts for which day.

The date decides: what was placed or changed before the start of day 2 is day 1, the rest is day 2. A blog only gives the first
and the last date of a post, not which text came when. So for a post of day 1 that changed on day 2, an earlier reading by the
app tells what is new. A PDF has no dates at all, so there only the comparison with day 1 is left.
"""
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from . import db, scoring
from .readers import Post
from .textutil import IMAGE_MARK, added_lines, count_media, is_repeat, line_set, mask, photo_addresses, sentence_set, text_length

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
LITTLE_TEXT = 200
FEED_DELAY = timedelta(minutes=15)  # a blog can show a new post to the app a little later
ACTIVE = ("id", "url", "source", "sha256", "taken_at", "base_snapshot_id")


def local(stamp: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(stamp)
        return moment.astimezone(AMSTERDAM) if moment.tzinfo else moment.replace(tzinfo=AMSTERDAM)
    except (TypeError, ValueError, OverflowError):
        return None


def day2_start(model=None) -> datetime:
    return (model or scoring.active()).day2_from.replace(tzinfo=AMSTERDAM)


def current_day() -> int:
    """The day that the overview opens with: chosen by an admin, or by the clock."""
    chosen = db.get_setting("overzicht_dag", "auto")
    return int(chosen) if chosen in ("1", "2") else 2 if local(db.now()) >= day2_start() else 1


def before(stamp, boundary) -> bool:
    """False without a date. So is after()."""
    moment = local(stamp)
    return moment is not None and moment < boundary


def after(stamp, boundary) -> bool:
    moment = local(stamp)
    return moment is not None and moment >= boundary


# ---------------------------------------------------------------- what the app read before

def history(pair_id, url, until=None) -> list[tuple[dict, list[dict]]]:
    """Every reading of this blog, oldest first, with its posts but without their text. `until`: only snapshots before this id."""
    address = _address(url)
    return [(s, db.rows("SELECT id, snapshot_id, ext_id, title, published, updated FROM snapshot_posts WHERE snapshot_id=? ORDER BY ord", s["id"]))
            for s in db.rows("SELECT id, url, taken_at FROM snapshots WHERE pair_id=? AND source='web' AND (? IS NULL OR id<?) ORDER BY id", pair_id, until, until)
            if _address(s["url"]) == address]


def _address(url) -> str:
    return url.split("://")[-1].rstrip("/").lower()


def versions(readings, boundary) -> dict[str, dict]:
    """The last version of each post from before day 2 started, whatever day it was read for."""
    return {post["ext_id"]: post for _, posts in readings for post in posts if not after(post["published"], boundary) and before(post["updated"], boundary)}


def as_on_day_one(readings, posts, boundary) -> dict[str, dict]:
    """For day 1: the earlier version of each post that was changed after day 2 started, if the app has one.

    Otherwise text of day 2 in a post of day 1 would count for day 1, and then no longer for day 2.
    """
    earlier = versions(readings, boundary)
    return {post.ext_id: db.row("SELECT title, html, published, updated FROM snapshot_posts WHERE id=?", earlier[post.ext_id]["id"])
            for post in posts if (after(post.updated, boundary) or after(post.published, boundary)) and post.ext_id in earlier}


def known(readings, base, boundary) -> dict[str, dict]:
    """What was there on day 1, by post: this is what day 2 is compared with. `base` is the snapshot of day 1.

    A post can have been extended in the evening, after the reading for day 1. When a later reading saw that, it is the one to compare with.
    """
    found = {p["ext_id"]: p for p in db.rows("SELECT ext_id, text, html FROM snapshot_posts WHERE snapshot_id=? AND state='new'", base["id"])} if base else {}
    if base and base["source"] == "pdf":
        return found
    for ext_id, post in versions(readings, boundary).items():
        if ext_id not in found or post["snapshot_id"] > base["id"]:
            found[ext_id] = db.row("SELECT ext_id, text, html FROM snapshot_posts WHERE id=?", post["id"])
    return found


def base_of(snapshot_id):
    """The snapshot of day 1 and its posts that counted for day 1."""
    base = db.row("SELECT * FROM snapshots WHERE id=?", snapshot_id) if snapshot_id else None
    return base, db.rows("SELECT * FROM snapshot_posts WHERE snapshot_id=? AND state='new' ORDER BY ord", base["id"]) if base else []


# ---------------------------------------------------------------- the split

def _added(seen, text) -> str:
    """The lines that are not in `seen` (from line_set). Empty when that is no text and no photo."""
    fresh = added_lines(seen, text)
    return fresh if text_length(fresh) or IMAGE_MARK in fresh else ""


def classify(posts, texts, day, source, base, base_posts, was_there, boundary):
    """`texts` is the plain text of each post, `was_there` comes from known(). Returns [(post, text, state, text that counts)], and warnings."""
    base_text = "\n".join(f"{p['title']}\n{p['text']}" for p in base_posts)
    result, warnings = [], []
    # A PDF has no post ids, so then the only comparison possible is line by line.
    by_line = base is not None and "pdf" in (source, base["source"])
    base_lines, base_sentences = line_set(base_text) if by_line else set(), sentence_set(base_text)
    for post, text in zip(posts, texts):
        state, counts = "new", text
        if day == 1 and after(post.published, boundary):
            state, counts = "same", ""
        elif day == 2 and (post.ext_id in was_there or by_line):
            fresh = _added(line_set(was_there[post.ext_id]["text"]) if post.ext_id in was_there else base_lines, text)
            in_the_evening = not by_line and before(post.updated, boundary) and not after(post.published, boundary)  # see issues()
            if not fresh or in_the_evening:
                state, counts = "same", ""
            elif fresh != text:
                state, counts = "changed", fresh
        elif day == 2 and before(post.published, boundary):
            state, counts = "same", ""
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
    if snapshot["day"] != 2 or snapshot["source"] == "pdf":
        return {}
    boundary = day2_start()
    posts = [p for p in db.rows("SELECT ext_id, html, published, updated FROM snapshot_posts WHERE snapshot_id=? AND state!='new'", snapshot["id"])
             if "<img" in p["html"] and (not before(p["updated"], boundary) or after(p["published"], boundary))]
    was_there = known(history(snapshot["pair_id"], snapshot["url"], snapshot["id"]), base_of(snapshot["base_snapshot_id"])[0], boundary) if posts else {}
    found = {p["ext_id"]: photo_addresses(p["html"]) - photo_addresses(was_there[p["ext_id"]]["html"]) for p in posts if p["ext_id"] in was_there}
    return {ext_id: fresh for ext_id, fresh in found.items() if fresh}


# ---------------------------------------------------------------- what a judge has to know

NOTHING = {"missed": [], "odd": [], "mixed": [], "gone": [], "redo": False}


def issues() -> dict[int, dict]:
    """Where the split needs a person, by pair. Without this, text could silently count for no day or for the wrong one.

    missed  text of day 1 from after the reading for day 1. It does not count for day 2, and nobody judged it for day 1
    odd     posts with a date from before a reading that did not have them. A pair can choose the date of a post
    mixed   posts of day 1 that were changed on day 2, while the app has no earlier version: all of it counts for day 1
    gone    posts that an earlier reading had, and the reading for day 1 not. A post that a pair is editing can be away for a while
    redo    day 1 was read again, and now other text counts for day 2 than what is in the snapshot of day 2
    """
    boundary, active = day2_start(), {}
    for row in db.rows("SELECT d.pair_id, d.day, s.id, s.url, s.source, s.sha256, s.taken_at, s.base_snapshot_id FROM pair_days d JOIN snapshots s ON s.id=d.snapshot_id"):
        active.setdefault(row["pair_id"], {})[row["day"]] = tuple(row[key] for key in ACTIVE)
    return {pair_id: _issues(db._generation, pair_id, boundary, found.get(1), found.get(2)) for pair_id, found in active.items()}


@lru_cache(maxsize=1024)
def _issues(_generation, pair_id, boundary, one, two) -> dict:
    """Every judge refreshes the overview every few seconds, so this runs once per new snapshot. The result is shared: do not change it."""
    one, two = (dict(zip(ACTIVE, snapshot)) if snapshot else None for snapshot in (one, two))
    web = sorted((s for s in (one, two) if s and s["source"] == "web"), key=lambda s: s["id"])
    found = {"missed": [], "odd": [], "mixed": [], "gone": [], "redo": bool(one and two) and two["base_snapshot_id"] != one["id"] and _splits_differently(pair_id, one, two, boundary)}
    if not web:
        return found
    readings = history(pair_id, web[-1]["url"])
    posts = {s["id"]: db.rows("SELECT id, ext_id, title, published, updated, state FROM snapshot_posts WHERE snapshot_id=? ORDER BY ord", s["id"]) for s in web}
    judged = {p["ext_id"]: p for p in posts.get(one["id"], ()) if p["state"] == "new"} if one else {}  # not by date: an admin can change the start of day 2
    best = versions(readings, boundary)
    found["mixed"] = [_told(p, p["updated"]) for p in judged.values() if after(p["updated"], boundary)]
    if one and one["id"] in posts:
        here = {p["ext_id"] for p in posts[one["id"]]}
        found["gone"] = [_told(p, p["published"]) for p in best.values() if p["ext_id"] not in here and p["snapshot_id"] < one["id"] and _has_more(p["id"])]
    if len(web) == 2 and one["id"] < two["id"]:
        for post in posts[two["id"]]:
            old, last = judged.get(post["ext_id"]), best.get(post["ext_id"])
            first = last or post  # a post can get a new date when a pair publishes it again
            if old is None and before(first["published"], boundary) and _has_more(first["id"]):
                found["missed"].append(_told(post, first["published"], extended=False, mixed=last is None and after(post["updated"], boundary)))
            elif old and last and last["snapshot_id"] > one["id"] and last["updated"] != old["updated"] and _has_more(last["id"], old["id"]):
                found["missed"].append(_told(post, last["updated"], extended=True, mixed=False))
    wrong, missed = _odd_dates(readings, boundary), {post["ext_id"] for post in found["missed"]}
    odd = {p["ext_id"]: _told(p, p["published"], judged=p["ext_id"] in judged and p["ext_id"] not in missed) for s in web for p in posts[s["id"]]
           if p["ext_id"] in wrong and before(p["published"], boundary)}
    return {**found, "odd": list(odd.values())}


def _told(post, stamp, **more) -> dict:
    return {"ext_id": post["ext_id"], "title": post["title"], "moment": local(stamp), **more}


def _has_more(post_id, old_id=None) -> bool:
    """Is there text, a photo or a video in this post that was not in its older version?"""
    post = db.row("SELECT text, html FROM snapshot_posts WHERE id=?", post_id)
    old = db.row("SELECT text, html FROM snapshot_posts WHERE id=?", old_id) if old_id else {"text": "", "html": ""}
    return bool(_added(line_set(old["text"]), post["text"]) or photo_addresses(post["html"]) - photo_addresses(old["html"])
                or count_media(post["html"]) > count_media(old["html"]))


def _odd_dates(readings, boundary) -> set[str]:
    """Posts that say they are from day 1, that the app first saw after day 2 started, and that an app reading in between did not have."""
    wrong, seen, last = set(), set(), None
    for snapshot, posts in readings:
        if last and after(snapshot["taken_at"], boundary):
            wrong |= {p["ext_id"] for p in posts if p["ext_id"] not in seen and before(p["published"], min(boundary, last - FEED_DELAY))}
        seen |= {p["ext_id"] for p in posts}
        last = local(snapshot["taken_at"])
    return wrong


def _splits_differently(pair_id, one, two, boundary) -> bool:
    """Would the snapshot of day 2 count other text, now that there is another snapshot of day 1?"""
    base, base_posts = base_of(one["id"])
    rows = db.rows("SELECT ext_id, title, published, updated, text, state, score_text FROM snapshot_posts WHERE snapshot_id=? ORDER BY ord", two["id"])
    was_there = known(history(pair_id, two["url"]), base, boundary)
    split, _ = classify([Post(p["ext_id"], p["title"], "", p["published"], p["updated"]) for p in rows], [p["text"] for p in rows], 2, two["source"], base, base_posts, was_there, boundary)
    return [(state, counts) for _, _, state, counts in split] != [(p["state"], p["score_text"]) for p in rows]
