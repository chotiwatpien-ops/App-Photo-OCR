# -*- coding: utf-8 -*-
"""Which week and which album an album's repeats came from, for the งานซ้ำ tab (2026-12-24).

All day someone asks Fiat "this repeat repeats which trip, of which week?". Each album of
accounting.album_report gets its `dup` split into source lines, made from the same accounting items
that `dup` counts, so the lines always add up to it:

    week    Monday of the week that counts the trip; None = the system did not find the trip, or it
            is a copy (a copy is dropped before reading, and only the album it copies is noted)
    album   that trip's album; None = not noted. Rows from before 2026-09-13 only have a rider's
            folder name there, and this summary goes to LINE groups, so the name stays out
    same    the trip is in the repeat's own album
    copy    the very same picture file sent again
    trips   how many

Read only.
"""
import collections

from sqlalchemy import select

import accounting
import db
import duplicate_report as dr
from accounting import COPY, DELETED_REPEAT, REPEAT

Source = collections.namedtuple("Source", "week album same copy")


def _album(name):
    return accounting.canon((name or "").strip()) or None


def _originals(items, cases):
    """{repeat's row id: (week, album) of the trip it repeats}. `cases` are the week's own; the rows
    the pool sent on to a later week are looked up in that week."""
    def twins(found):
        return {c["id"]: (c["สัปดาห์ของต้นฉบับ"], _album(c["ของไรเดอร์"]) if c["ต้นฉบับแน่ชัด"] else None)
                for c in found}
    out = twins(cases)
    for week in sorted({i["filed"] for i in items if i["why"] == REPEAT and i["id"] not in out}):
        out.update(twins(dr.build(*dr.load(week, week))[0]))
    return out


def _twin(row):
    """(week, album) of the counted trip a deleted row repeats."""
    pair = dr.ALBUM.match(row["file_name"] or "")
    return row["date_from"], _album(row.get("source_album")) or _album(pair and pair.group(1))


def lines(items, album, week, originals):
    """One album's repeats as source lines, the week with the most first."""
    trips = collections.Counter()
    full, half = collections.Counter(), collections.Counter()
    for i in items:
        if i["why"] == COPY:
            to = _album(i["same_as_album"])
            (full if i["pictures"] == "เต็ม" else half)[Source(week if to == album else None, to, to == album, True)] += 1
        else:
            of_week, to = _twin(i["twin"]) if i["why"] == DELETED_REPEAT else originals.get(i["id"], (None, None))
            trips[Source(of_week, to, to == album, False)] += 1
    # two halves are one trip, so the albums copied share the rounding: each takes what the running
    # total grows by, and together they are accounting's own count
    f = h = 0
    for s in sorted(full + half, key=lambda s: (-full[s] - half[s], s.album or "")):
        before = accounting.copy_trips(f, h)
        f, h = f + full[s], h + half[s]
        if grown := accounting.copy_trips(f, h) - before:
            trips[s] = grown

    def block(s):                                        # the lines shown under one heading
        return s.week is None, s.week or "", s.week is None and s.copy
    total = collections.Counter()
    for s, n in trips.items():
        total[block(s)] += n
    order = sorted(trips, key=lambda s: (-total[block(s)], block(s), -trips[s], s.album or ""))
    return [{**s._asdict(), "trips": trips[s]} for s in order]


def _whole_slips(pre):
    """{(album, file)} among the pictures these copies repeat that are a whole slip each, not a half:
    the same test accounting.build uses, for albums it left to another week's report."""
    if not pre:
        return set()
    t = db.trips.c
    with db.engine.begin() as c:
        rows = c.execute(select(t.source_album, t.file_name).where(
            t.source_album.in_(sorted({p["ไรเดอร์ผู้ส่ง"] for p in pre})),
            t.file_name.in_(sorted({_kept(p) for p in pre})), t.status != "merged")).all()
    return {(_album(a), f) for a, f in rows if not accounting.TAG.search(f)}


def _kept(p):
    return (p["ซ้ำกับไฟล์"] or "").split("/")[-1]


def _carried(known, cases, pre):
    """{album: items} for the week's repeats of albums that are not in the week's report."""
    out = collections.defaultdict(list)
    for c in cases:
        if (a := _album(c["ไรเดอร์ผู้ส่ง"])) not in known:
            out[a].append({"why": REPEAT, "id": c["id"]})
    pre = [p for p in pre if _album(p["ไรเดอร์ผู้ส่ง"]) not in known]
    whole = _whole_slips(pre)
    for p in pre:
        a = _album(p["ไรเดอร์ผู้ส่ง"])
        out[a].append({"why": COPY, "same_as_album": p["ของอัลบั้ม"],
                       "pictures": "เต็ม" if (a, _kept(p)) in whole else "ครึ่ง 1"})
    return out


def add(report, data, cases, pre):
    """accounting.album_report with `sources` on every album, and `carried`: albums with repeats in
    this week whose trips the report of `first_week` counts (None: nothing of the album was ever
    filed, it is all copies). They are in no total here. `cases` and `pre` are the week's, from
    duplicate_report."""
    week = data["d_from"]
    items = collections.defaultdict(list)
    for i in data["items"]:
        if i["why"] in (REPEAT, DELETED_REPEAT, COPY):
            items[i["album"]].append(i)
    originals = _originals([i for mine in items.values() for i in mine], cases)
    admins = [{**g, "albums": [{**x, "sources": lines(items[x["album"]], x["album"], week, originals)}
                               for x in g["albums"]]} for g in report["admins"]]
    carried = []
    elsewhere = _carried({x["album"] for x in data["albums"]}, cases, pre)
    first = accounting._first_week(set(elsewhere))
    for a, mine in elsewhere.items():
        parts = lines(mine, a, week, originals)
        carried.append({"album": a, "admin": accounting.admin_of(a), "dup": sum(s["trips"] for s in parts),
                        "sources": parts, "first_week": first.get(a)})
    carried.sort(key=lambda x: (-x["dup"], x["album"]))
    return {**report, "admins": admins, "carried": carried}
