# -*- coding: utf-8 -*-
"""Top up delivered weeks from a folder Ops hands over, only the groups still short.

W34 and W35 went back to the customer clean (apply_clean.py), each group below its 1,470. Ops
sent a folder of pictures to fill the gaps (Fiat 2026-09-23), with three rules:
  * only these two weeks — nothing from the folder goes to any other week until they say so;
  * only the vehicle types a week is short of — a group at or over target takes nothing;
  * riders already working the week take the extra trips, past 21 each; no new names; dates
    fall inside the week.
Every round skips a closed week, so none of this can go through the normal round.

Three steps, each its own run:
  --read    pair the halves as the pool does (pool.analyse), join each trip into one picture and
            read it into the first week's '(รออ่าน)' job. A row there counts nowhere: not in the
            scorecard, not in any file, not in the dashboard. Pictures read before are skipped,
            so a second --read picks up only what was added to the folder since.
  (plain)   the plan: for every read row, a repeat of W34/W35 or not, which week and group it
            would join, and why the rest would not.
  --apply   does the plan: each row moves to the rider in its week and group who has the fewest
            trips, gets a day of that week, and a delivered picture numbered after the rider's
            last one in Exports/<week>/<group>/. Rows whose figures do not add up, repeats and
            whatever no week has room for stay in the waiting job and are listed — they never
            go to another week.

    python refill_weeks.py --source <folder id>[,<folder id>] --weeks 2026-08-17,2026-08-24 --read
    python refill_weeks.py --source ... --weeks ...                 # the plan
    python refill_weeks.py --source ... --weeks ... --apply

--take-from <Monday> fills the same gaps with trips already filed in another week (Ops 2026-09-27:
W39's Standard Bike finishes W34). The plan and the rules are the same; the rows come from that
week's riders instead of the waiting job, and their delivered pictures leave its Exports folder.

--replace-nofare --take-from <Monday> swaps every trip of --weeks without Passenger Fare for a trip
of that week, under the same rider (Fiat 2026-12-06, W47 and W48 from W49): see the section below.

    python refill_weeks.py --weeks 2026-11-16,2026-11-23 --take-from 2026-11-30 --replace-nofare
    python refill_weeks.py --weeks 2026-11-16,2026-11-23 --take-from 2026-11-30 --replace-nofare --apply
"""
import argparse
import hashlib
import io
import re
import sys
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select, update

import config
import db
import order_id
import same_trip
from file_after_read import GROUP_OF, HOLDING_RIDER, room_left
from ingest import week_label
from pipeline import _number_in, car_is_standard, halves_conflict
import stitch
from week_phase3 import codes_agree, norm_code, week_rows

MARK = "เติมงาน Ops"                 # every row this reads carries it at the start of its note
SKIP_DEFAULT = r"\d+\s*Aug\.jpg$"     # Ops' page-sized collages — cut apart and sent separately
READ_PARALLEL = 16
# Albums whose every picture is a whole trip on one screen. Ops' 4W folder is: map, chip, income
# and the passenger's block in one screenshot, but not tall enough for the pool to call it long,
# so the pool paired two trips into one picture eight times (read #1, 2026-09-23).
WHOLE_ALBUMS = {"4 W Standard"}


def week_end(d_from):
    return (date.fromisoformat(d_from) + timedelta(days=6)).isoformat()


# ---------------------------------------------------------------- reading ------------------------
def albums_in(drive, folder_ids, skip=SKIP_DEFAULT):
    """Every sub-folder of each source is one album, as the pool's albums are; pictures lying
    loose in a source form an album named after it."""
    pat = re.compile(skip) if skip else None
    out = []
    for fid in folder_ids:
        meta = drive.file_meta(fid) if hasattr(drive, "file_meta") else {}
        subs = [(f["name"], f["id"]) for f in drive.list_folders(fid) if not f["name"].startswith("_")]
        for name, sid in [(meta.get("name") or fid, fid)] + subs:
            imgs = [i for i in drive.list_images(sid) if not (pat and pat.search(i["name"]))]
            if imgs:
                out.append({"album": name, "week": "เติมงาน", "group": "", "images": imgs})
    return out


def trips_in(drive, albums, workers=12, log=print):
    """[(album, label, jpeg bytes)] — one per trip: a stitched pair or a whole picture."""
    import pool
    errors = []
    out = []
    whole = [a for a in albums if a["album"] in WHOLE_ALBUMS]
    for a in whole:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            got = list(ex.map(lambda i: (i["name"], drive.download(i["id"])), a["images"]))
        out += [(a["album"], name, stitch.stitch(data)) for name, data in got]
        log(f"  {a['album']}: {len(got)} รูป → ทั้งใบทุกรูป (ไม่จับคู่)")
    albums = [a for a in albums if a["album"] not in WHOLE_ALBUMS]
    if not albums:
        return out
    data = pool.Images({}, fetch_one=drive.download, workers=workers, errors=errors)
    report = pool.analyse(albums, data, workers)
    for e in report["albums"]:
        for p in e["pairs"]:
            out.append((e["album"], f"{p['top']}+{p['bottom']}",
                        stitch.stitch(data[p["top_id"]], data[p["bottom_id"]])))
        for x in e["long"]:
            out.append((e["album"], x["file"], stitch.stitch(data[x["id"]])))
        log(f"  {e['album']}: {e['n_images']} รูป → คู่ {len(e['pairs'])} · ทั้งใบ {len(e['long'])} · "
            f"ค้าง {len(e['leftovers'])} · ซ้ำในกอง {e['n_duplicates']}")
    for err in errors + report.get("errors", []):
        log(f"  ⚠ {err}")
    return out


def holding_job(d_from):
    d_to = week_end(d_from)
    for j in db.jobs_by_week().get((d_from, d_to), []):
        if (j.get("driver_name") or "") == HOLDING_RIDER:
            return j["id"]
    return db.create_job(HOLDING_RIDER, "Trips", d_from, d_to)


def read_rows(drive, folder_ids, weeks, staged_parent, skip=SKIP_DEFAULT, log=print):
    """Read every trip in the folders not read before into the first week's waiting job."""
    import pipeline
    jid = holding_job(weeks[0])
    have = set()
    for d_from in weeks:
        have |= set(db.seen_image_hashes_week(d_from, week_end(d_from)))
    trips = trips_in(drive, albums_in(drive, folder_ids, skip), log=log)
    fresh, seen = [], 0
    for album, label, data in trips:
        h = hashlib.sha1(data).hexdigest()
        if h in have:
            seen += 1
            continue
        have.add(h)
        fresh.append((album, label, data, h))
    log(f"เที่ยวในกอง {len(trips)} · อ่านไปแล้ว/ซ้ำไฟล์ใน W34-W35 {seen} · ต้องอ่าน {len(fresh)}")
    staged = drive.ensure_folder(staged_parent, "_ต่อแล้ว")

    def one(item):
        album, label, data, h = item
        name = f"{album}_{label}".replace("/", "_")
        fid = drive.upload_file(staged, name if name.lower().endswith(".jpg") else name + ".jpg",
                                data, "image/jpeg")
        tid = db.create_trip(jid, name, None, "image/jpeg",
                             source_url=f"https://drive.google.com/file/d/{fid}/view",
                             image_hash=h, source_album=album)
        db.update_trip(tid, {"note": f"{MARK}: {album}/{label}"})
        st = pipeline.process_trip(tid, jid, image=(data, "image/jpeg"))
        if st == "done":                         # the reader writes its own note — keep ours first
            r = db.get_trip(tid)
            if not (r.get("note") or "").startswith(MARK):
                db.update_trip(tid, {"note": f"{MARK}: {album}/{label}" + (f" | {r['note']}" if r.get("note") else "")})
        return st
    with ThreadPoolExecutor(max_workers=READ_PARALLEL) as ex:
        res = Counter(ex.map(one, fresh))
    db.refresh_job_status(jid)
    log(f"อ่านแล้ว {res.get('done', 0)} · error {res.get('error', 0)} → job #{jid} (รออ่าน) {weeks[0]}")
    return res


# ---------------------------------------------------------------- planning -----------------------
def waiting_rows(d_from):
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        rows = c.execute(select(db.trips, j.driver_name)
                         .select_from(db.trips.join(db.jobs, j.id == t.job_id))
                         .where(j.date_from == d_from, j.date_to == week_end(d_from),
                                j.driver_name == HOLDING_RIDER, t.note.like(f"{MARK}%"))
                         .order_by(t.id)).mappings().all()
    return [dict(r) for r in rows]


PAGE_ALBUM = re.compile(r"\d+\s*Aug$|_p\d+$")      # one of Ops' collage or PDF pages, cut into screens


def source_of(r):
    """(album, label) this row was read from — kept at the start of its note by read_rows."""
    m = re.match(rf"{MARK}: (.*?)/([^|]*?)(?: \||$)", r.get("note") or "")
    return (m.group(1), m.group(2).strip()) if m else (None, None)


def half_of_page(r):
    """A screen of a cut page that the pool took for a whole picture is half a trip: a page's
    trips are two screens each, and only a pair (or two screens joined by their place on the
    page) is whole. The two pages whose grid the cutter misread did this (สัญญา/ชุมสิน 6 Aug)."""
    album, label = source_of(r)
    return bool(album and PAGE_ALBUM.search(album) and "+" not in (label or ""))


def joined_wholes(r):
    """Two whole-trip pictures the pool joined as if they were halves."""
    album, label = source_of(r)
    return album in WHOLE_ALBUMS and "+" in (label or "")


def _fingerprint(r):
    """A slip without a booking code (the old app screen) is one trip by its money and distance."""
    if r.get("base_fare") in (None, 0) or r.get("distance_km") in (None, 0):
        return None
    return (GROUP_OF.get(car_is_standard((r.get("service_type") or "").strip())),
            round(r["base_fare"]), round(r.get("net_earnings") or 0), round(r["distance_km"], 1))


class Seen:
    """What the two weeks already hold, and what this top-up adds as it goes."""

    def __init__(self, rows):
        self.codes, self.prints = {}, {}
        for r in rows:
            self.add(r)

    def add(self, r):
        c = norm_code(r.get("booking_code"))
        if c:
            self.codes.setdefault(c[:8], []).append(r)
        fp = _fingerprint(r)
        if fp:
            self.prints.setdefault(fp, r)

    def repeat_of(self, r):
        c = norm_code(r.get("booking_code"))
        if c:
            for other in self.codes.get(c[:8], []):
                if codes_agree(r.get("booking_code"), other.get("booking_code")):
                    return other
            return None                  # a code nobody else has is new, whatever its money
        fp = _fingerprint(r)
        return self.prints.get(fp) if fp else None


def riders(d_from):
    """{group: {job id: (rider, trips)}} — who already works the week, and how much."""
    d_to = week_end(d_from)
    n = Counter(r["job_id"] for r in week_rows(d_from, d_to))
    out = defaultdict(dict)
    for j in db.jobs_by_week().get((d_from, d_to), []):
        if (j.get("driver_name") or "") == HOLDING_RIDER or not j.get("category"):
            continue
        if n.get(j["id"]):
            out[j["category"]][j["id"]] = [j["driver_name"], n[j["id"]]]
    return out


TAKEN_DIR = "_โยกไปงานแก้"


def take_from(d_from, groups):
    """[row] finished in week `d_from` in one of `groups`, in the order they would be taken.

    One trip at a time from whichever rider still has the most, so no rider's week empties while
    another keeps all of theirs. A booking code that week holds twice stays where it is — moving
    one copy would leave the trip in both weeks."""
    rows = [r for r in week_rows(d_from, week_end(d_from))
            if GROUP_OF.get(car_is_standard((r.get("service_type") or "").strip())) in groups
            and (r.get("driver_name") or "") != HOLDING_RIDER]
    codes = Counter(norm_code(r.get("booking_code")) for r in rows if r.get("booking_code"))
    rows = [r for r in rows if not r.get("booking_code") or codes[norm_code(r["booking_code"])] < 2]
    per = defaultdict(list)
    for r in rows:
        per[r["job_id"]].append(r)
    order = []
    for jid, rs in per.items():
        rs.sort(key=lambda r: (r.get("trip_date") or "", r.get("trip_time") or "", r["id"]), reverse=True)
        order += [(len(rs) - k, str(r.get("driver_name")), r["id"], r) for k, r in enumerate(rs)]
    order.sort(key=lambda x: (-x[0], x[1], x[2]))
    wk = week_label(d_from)
    out = []
    for *_, r in order:
        r = dict(r)
        r["from_week"] = d_from
        r["note"] = (f"โยกจาก {wk}: {r.get('driver_name')}/{r.get('customer_image') or '-'}"
                     + (f" | {r['note']}" if r.get("note") else ""))
        out.append(r)
    return out


def plan(weeks, extra=()):
    """[(row, week or None, group, job id or None, why)] for every waiting row, in reading order.
    The first week in `weeks` with room for a row's group takes it. `extra` rows (take_from) come
    after the waiting ones, and one whose group no week has room for left is not listed at all:
    it stays in its own week."""
    existing = []
    for d_from in weeks:
        existing += week_rows(d_from, week_end(d_from))
    seen = Seen(existing)
    room = {d: room_left(d, week_end(d)) for d in weeks}
    who = {d: riders(d) for d in weeks}
    out = []
    # the order of `weeks` is the order they are filled in; the waiting rows may sit under any of
    # them (read in one order, filled in another — W35 first for Ops' W35 album, 2026-09-26)
    waiting = {r["id"]: r for d in weeks for r in waiting_rows(d)}
    for r in [waiting[k] for k in sorted(waiting)] + list(extra):
        group = GROUP_OF.get(car_is_standard((r.get("service_type") or "").strip()))
        if r.get("from_week") and not any(room[d].get(group, 0) > 0 for d in weeks):
            continue
        if r["status"] != "done":
            out.append((r, None, group, None, "อ่านไม่สำเร็จ"))
            continue
        if not group:
            out.append((r, None, group, None, f"ไม่ใช่งานรับคน/ไม่รู้ประเภท ({r.get('service_type') or '-'})"))
            continue
        if half_of_page(r):
            out.append((r, None, group, None, "จอเดียวจากหน้ารวมรูป/PDF — ไม่ครบเที่ยว"))
            continue
        if joined_wholes(r):
            out.append((r, None, group, None, "รูปทั้งใบสองเที่ยวถูกจับเป็นคู่ — อ่านใหม่ทีละรูป"))
            continue
        if r.get("check_status") != "pass":
            out.append((r, None, group, None, "ตัวเลขไม่ลงตัว — รอคนดู"))
            continue
        if gap := db.customer_gap(r):            # apply() approves what it places
            out.append((r, None, group, None, gap))
            continue
        other = seen.repeat_of(r)
        if other:
            where = f"#{other['id']} {other.get('driver_name') or ''}".strip()
            out.append((r, None, group, None, f"ซ้ำกับงานที่มีอยู่ ({where})"))
            continue
        placed = False
        for d in weeks:
            if room[d].get(group, 0) > 0 and who[d].get(group):
                jid = min(who[d][group], key=lambda k: (who[d][group][k][1], who[d][group][k][0]))
                who[d][group][jid][1] += 1
                room[d][group] -= 1
                seen.add({**r, "driver_name": who[d][group][jid][0]})
                out.append((r, d, group, jid, "เติม"))
                placed = True
                break
        if not placed:
            out.append((r, None, group, None, f"{group} ครบเป้าแล้วทั้ง {len(weeks)} สัปดาห์"))
    # a taken row that cannot go stays in its week unmentioned — unless it repeats the weeks topped up
    return [p for p in out if not p[0].get("from_week") or p[1] or p[4].startswith("ซ้ำ")]


# ---------------------------------------------------------------- applying -----------------------
def _drive_id(row):
    """The file id in '.../file/d/<id>/view'. Read up to '/view' rather than to the next '/', so
    the tests' local file paths, which hold '/' on Linux, read as ids the way Drive's do."""
    url = row.get("source_url") or ""
    m = re.search(r"/file/d/(.+?)/view", url) or re.search(r"/d/([^/]+)", url)
    return m.group(1)


def apply(drive, exports_id, planned, log=print):
    """File every row the plan placed. Returns how many were filed."""
    placed = [p for p in planned if p[1]]
    if not placed:
        return 0
    jobs = {j["id"]: j for js in db.jobs_by_week().values() for j in js}
    # a day of the week for each new trip, taking turns so no day piles up
    per_job = Counter()
    have = Counter(r["job_id"] for d in {p[1] for p in placed} for r in week_rows(d, week_end(d)))
    # the next picture number for each rider in each week, after the last one in use
    taken = {}
    used = {}
    folders = {}
    left = {}                                # (week, group) → {picture name: file} a row leaves behind
    n = 0
    for r, d, group, jid, _why in placed:
        rider, wk = jobs[jid]["driver_name"], week_label(d)
        wkn = f"WK{date.fromisoformat(d).isocalendar()[1]:02d}"
        if d not in used:
            used[d] = set(db.customer_images_in_week(d, week_end(d)))
        if (d, rider) not in taken:
            taken[(d, rider)] = {k for k in (_number_in(x, rider, wkn) for x in used[d]) if k}
        name = next_name(rider, wkn, taken[(d, rider)], used[d])
        if (wk, group) not in folders:
            folders[(wk, group)] = drive.ensure_folder(drive.ensure_folder(exports_id, wk), group)
        drive.upload_file(folders[(wk, group)], name, drive.download(_drive_id(r)), "image/jpeg")
        i = have[jid] + per_job[jid]
        per_job[jid] += 1
        day = (date.fromisoformat(d) + timedelta(days=i % 7)).isoformat()
        if r.get("from_week"):
            leave_picture(drive, exports_id, r, left, log)
        db.move_trips_to_job([r["id"]], jid)
        db.update_trip(r["id"], {"trip_date": day, "customer_image": name,
                                 "note": f"{r['note']} | ลงให้ {rider} · {group} · {wk}"})
        with db.engine.begin() as c:            # approval is not a field a person edits
            c.execute(update(db.trips).where(db.trips.c.id == r["id"]).values(committed=1, auto_approved=1))
        n += 1
    for jid in {p[3] for p in placed} | {p[0]["job_id"] for p in placed if p[0].get("from_week")}:
        db.refresh_job_status(jid)
    return n


def leave_picture(drive, exports_id, r, left, log=print):
    """Move a taken row's delivered picture out of its old week's group folder, into that week's
    _โยกไปงานแก้, so the week it left no longer shows it and a later trip given the freed number
    uploads into an empty place."""
    name, wk = r.get("customer_image"), week_label(r["from_week"])
    if not name or not r.get("category"):
        return
    key = (wk, r["category"])
    if key not in left:
        top = next((f["id"] for f in drive.list_folders(exports_id) if f["name"].strip() == wk), None)
        grp = top and next((f["id"] for f in drive.list_folders(top) if f["name"].strip() == r["category"]), None)
        left[key] = ({i["name"]: i["id"] for i in drive.list_images(grp)} if grp else {}, top)
    files, top = left[key]
    fid = files.pop(name, None)
    if fid:
        drive.move_file(fid, drive.ensure_folder(top, TAKEN_DIR))
    else:
        log(f"  ⚠ #{r['id']}: ไม่เจอรูป {wk}/{r['category']}/{name} ให้ย้ายออก")


def next_name(rider, wkn, nums, used):
    """The rider's next picture name: after the highest number of theirs in use, and never a name
    the week already holds. A rider named '1' reads 'WK34-11.jpg' (their first trip) as trip 11 of
    somebody else, so the numbers alone handed out 'WK34-11.jpg' a second time (W34, 2026-09-23)."""
    k = max(nums, default=0) + 1
    while stitch.customer_name(rider, k, wkn) in used:
        k += 1
    nums.add(k)
    name = stitch.customer_name(rider, k, wkn)
    used.add(name)
    return name


def renumber(drive, exports_id, weeks, log=print):
    """Rename every topped-up picture whose name another row of its week and group also has.
    The delivered copy of the other row stays; ours is uploaded again under a free name and the
    clashing upload moves to the week's _แทนที่แล้ว. Returns how many were renamed."""
    import hashlib
    n = 0
    for d in weeks:
        rows = week_rows(d, week_end(d))
        per = Counter((r.get("category"), r.get("customer_image")) for r in rows if r.get("customer_image"))
        used = {r.get("customer_image") for r in rows if r.get("customer_image")}
        wk = week_label(d)
        wkn = f"WK{date.fromisoformat(d).isocalendar()[1]:02d}"
        taken = {}
        for r in rows:
            key = (r.get("category"), r.get("customer_image"))
            if per[key] < 2 or not (r.get("note") or "").startswith(MARK):
                continue
            rider = r["driver_name"]
            if rider not in taken:
                taken[rider] = {k for k in (_number_in(x, rider, wkn) for x in used) if k}
            folder = drive.ensure_folder(drive.ensure_folder(exports_id, wk), r["category"])
            data = drive.download(_drive_id(r))
            # apply() uploaded the staged bytes as they were: ours is the same-named file holding them
            same = [f for f in drive.list_images(folder) if f["name"] == r["customer_image"]]
            ours = [f for f in same if hashlib.sha1(drive.download(f["id"])).digest() == hashlib.sha1(data).digest()]
            name = next_name(rider, wkn, taken[rider], used)
            drive.upload_file(folder, name, data, "image/jpeg")
            if ours and len(same) > 1:
                drive.move_file(ours[0]["id"], drive.ensure_folder(drive.ensure_folder(exports_id, wk), "_แทนที่แล้ว"))
            db.update_trip(r["id"], {"customer_image": name,
                                     "note": f"{r['note']} | ชื่อรูปชน {r['customer_image']} → {name}"})
            per[key] -= 1
            log(f"  #{r['id']} {rider}: {r['customer_image']} → {name}")
            n += 1
    return n


def repeats_between(d_from, weeks):
    """[(row, other, how)] — every finished row of week `d_from` that is a slip `weeks` already
    hold: the same booking code (O/0, I/1, a cut '...' agree), or for a slip with no code the same
    group, fare, net and distance. Read only. W39 had August slips in it (2026-09-27)."""
    existing = []
    for d in weeks:
        existing += [{**x, "_week": week_label(d)} for x in week_rows(d, week_end(d))]
    seen = Seen(existing)
    out = []
    for r in week_rows(d_from, week_end(d_from)):
        other = seen.repeat_of(r)
        if other:
            out.append((r, other, "รหัสการจอง" if norm_code(r.get("booking_code")) else "ยอด+ระยะ (ไม่มีรหัส)"))
    return out


REPEAT_COLS = ["id", "ไรเดอร์", "กลุ่ม", "Service Type", "วันที่", "รหัสการจอง", "ค่ารอบ", "คุณได้รับ",
               "ระยะทาง", "รูปส่งลูกค้า", "อัลบั้มที่ส่งมา", "ซ้ำกับ (สัปดาห์)", "ซ้ำกับ id", "ไรเดอร์เดิม",
               "รูปเดิม", "เทียบด้วย"]


def repeats_report(d_from, found, total, log=print):
    """Print the counts and return the workbook."""
    import io

    import openpyxl
    from openpyxl.styles import Font
    wk = week_label(d_from)
    grp = lambda r: GROUP_OF.get(car_is_standard((r.get("service_type") or "").strip())) or r.get("category")
    log(f"\n{wk}: {total:,} แถว · ซ้ำกับงานที่มีอยู่ {len(found):,} แถว ({len(found) / max(total, 1):.1%})")
    for how, k in Counter(h for _r, _o, h in found).most_common():
        log(f"  เทียบด้วย{how}: {k:,}")
    all_by_group = Counter(grp(r) for r in week_rows(d_from, week_end(d_from)))
    for g, k in sorted(Counter(grp(r) for r, _o, _h in found).items(), key=lambda x: str(x[0])):
        log(f"  {g}: ซ้ำ {k:,} จาก {all_by_group.get(g, 0):,}")
    log("  ไรเดอร์ใน " + wk + " ที่มีงานซ้ำมากสุด: " + " · ".join(
        f"{n} {k}" for n, k in Counter(r.get("driver_name") for r, _o, _h in found).most_common(12)))
    log("  อัลบั้มที่ส่งมา: " + " · ".join(
        f"{n or '-'} {k}" for n, k in Counter(r.get("source_album") for r, _o, _h in found).most_common(12)))
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "สรุป"
    ws.append(["กลุ่ม", "แถวทั้งหมด", "ซ้ำ"])
    for g in sorted(all_by_group, key=str):
        ws.append([g, all_by_group[g], sum(1 for r, _o, _h in found if grp(r) == g)])
    ws.append(["รวม", total, len(found)])
    ws.append([])
    ws.append(["ไรเดอร์", "ซ้ำ"])
    for n, k in Counter(r.get("driver_name") for r, _o, _h in found).most_common():
        ws.append([n, k])
    ws.column_dimensions["A"].width = 30
    sh = wb.create_sheet("รายเที่ยว")
    sh.append(REPEAT_COLS)
    for c in sh[1]:
        c.font = Font(bold=True)
    for r, o, how in sorted(found, key=lambda x: (str(x[0].get("driver_name")), x[0].get("trip_date") or "", x[0]["id"])):
        sh.append([r["id"], r.get("driver_name"), r.get("category"), r.get("service_type"), r.get("trip_date"),
                   r.get("booking_code"), r.get("base_fare"), r.get("net_earnings"), r.get("distance_km"),
                   r.get("customer_image"), r.get("source_album"), o.get("_week"), o["id"],
                   o.get("driver_name"), o.get("customer_image"), how])
    for col, w in zip("ABCDEFGHIJKLMNOP", (8, 18, 13, 14, 11, 20, 8, 9, 8, 22, 26, 11, 8, 18, 22, 18)):
        sh.column_dimensions[col].width = w
    sh.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def rename_riders(drive, exports_id, weeks, names, log=print):
    """Put riders' real names on jobs that carry a bare number, and on their delivered pictures.

    W34's first round (Aug) named four riders by their folder's number: '1-อรุณ' became '1',
    '01 - นภสิทธิ์' became '01' — 98 rows, and pictures 'WK34-11.jpg' that say nobody (Ops,
    2026-09-28). `names` is {old: new}. Each picture keeps its number under the new name
    ('WK34-11.jpg' → 'WK34-อรุณ1.jpg') unless the week already holds that name, and is renamed
    where it is on Drive — the same file. Returns how many rows were renamed."""
    n = 0
    for d in weeks:
        wk = week_label(d)
        wkn = f"WK{date.fromisoformat(d).isocalendar()[1]:02d}"
        rows = week_rows(d, week_end(d))
        used = {r.get("customer_image") for r in rows if r.get("customer_image")}
        folders = {}
        for j in db.jobs_by_week().get((d, week_end(d)), []):
            new = names.get((j.get("driver_name") or "").strip())
            if not new:
                continue
            old = j["driver_name"].strip()
            mine = sorted((r for r in rows if r["job_id"] == j["id"]), key=lambda r: r["id"])
            nums = set()
            renamed = []
            for r in mine:
                pic = r.get("customer_image")
                # the number after the old name — _number_in reads every trailing digit, so for a
                # rider called '01' it takes 'WK34-011.jpg' as trip 11
                m = re.fullmatch(re.escape(f"{wkn}-{old}") + r"(\d+)\.jpe?g", pic or "", re.IGNORECASE)
                k = int(m.group(1)) if m else None
                name = stitch.customer_name(new, k, wkn) if k else None
                if not name or name in used:
                    name = next_name(new, wkn, nums, used)
                else:
                    nums.add(k)
                    used.add(name)
                if pic:
                    used.discard(pic)
                cat = r.get("category") or j.get("category")
                if (wk, cat) not in folders:
                    top = next((f["id"] for f in drive.list_folders(exports_id) if f["name"].strip() == wk), None)
                    grp = top and next((f["id"] for f in drive.list_folders(top) if f["name"].strip() == cat), None)
                    folders[(wk, cat)] = {i["name"]: i["id"] for i in drive.list_images(grp)} if grp else {}
                fid = folders[(wk, cat)].pop(pic, None) if pic else None
                if fid:
                    drive.rename_file(fid, name)
                    folders[(wk, cat)][name] = fid
                else:
                    log(f"  ⚠ #{r['id']}: ไม่เจอรูป {wk}/{cat}/{pic} ให้เปลี่ยนชื่อ")
                db.update_trip(r["id"], {"customer_image": name})
                renamed.append((pic, name))
                n += 1
            db.rename_job(j["id"], new)
            log(f"  {wk} job #{j['id']} '{old}' → {new}: {len(renamed)} แถว"
                + (f" · เช่น {renamed[0][0]} → {renamed[0][1]}" if renamed else ""))
    return n


def summary(planned, log=print):
    by = Counter((p[1], p[2]) for p in planned if p[1])
    for (d, g), k in sorted(by.items()):
        log(f"  เติม {week_label(d)} · {g}: {k}")
    for why, k in Counter(p[4] for p in planned if not p[1]).most_common():
        log(f"  ไม่เติม {k}: {why}")
    riders_used = Counter((p[1], p[3]) for p in planned if p[1])
    if riders_used:
        log(f"  ไรเดอร์ที่ได้งานเพิ่ม {len(riders_used)} คน · มากสุดคนละ {max(riders_used.values())} เที่ยว")


PLAN_COLS = ["id", "ที่มา", "Service Type", "ค่ารอบ", "คุณได้รับ", "ผู้โดยสารจ่าย", "รหัสการจอง",
             "ระยะทาง", "ผล", "สัปดาห์", "กลุ่ม", "ไรเดอร์", "เหตุผล"]


def plan_workbook(planned):
    """Every waiting row, what the plan does with it and why — for a person to read before --apply."""
    import io

    import openpyxl
    from openpyxl.styles import Font
    jobs = {j["id"]: j for js in db.jobs_by_week().values() for j in js}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "สรุป"
    ws.append(["สัปดาห์", "กลุ่ม", "เติม"])
    for (d, g), k in sorted(Counter((p[1], p[2]) for p in planned if p[1]).items()):
        ws.append([week_label(d), g, k])
    ws.append([])
    ws.append(["ไม่เติม — เหตุผล", "", "จำนวน"])
    for why, k in Counter(re.sub(r" \(#.*\)$", "", p[4]) for p in planned if not p[1]).most_common():
        ws.append([why, "", k])
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 14
    for title, rows in (("เติม", [p for p in planned if p[1]]), ("ไม่เติม", [p for p in planned if not p[1]])):
        sh = wb.create_sheet(title)
        sh.append(PLAN_COLS)
        for c in sh[1]:
            c.font = Font(bold=True)
        for r, d, g, jid, why in rows:
            album, label = source_of(r)
            origin = f"{album}/{label}" if album else (r.get("note") or "").split(" | ")[0]
            sh.append([r["id"], origin, r.get("service_type"), r.get("base_fare"),
                       r.get("net_earnings"), r.get("passenger_paid"), r.get("booking_code"),
                       r.get("distance_km"), "เติม" if d else "ไม่เติม", week_label(d) if d else None,
                       g, jobs[jid]["driver_name"] if jid in jobs else None, why])
        for col, w in zip("ABCDEFGHIJKLM", (8, 40, 14, 8, 9, 11, 20, 9, 8, 10, 13, 18, 44)):
            sh.column_dimensions[col].width = w
        sh.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- trips without Passenger Fare --
# Fiat 2026-12-06: every trip of W47 and W48 without Passenger Fare leaves the file the customer was
# sent, and a trip of W49 takes its place under the same rider, of the same Service Type, on the
# same day, with a picture numbered after the rider's last one. Both weeks go to the customer again
# whole, with a sheet of what left and what came in. W49 runs short and fills from W50 later.
# Everything is read back from the rows, so a second run sees what the first one did.
FIX = "งานแก้"
OUT_WHY = "ไม่มี Passenger Fare"
IN_MARK = re.compile(rf"{FIX} (\S+): แทน #(\d+)")
CAME_FROM = re.compile(r"โยกจาก (\S+): ([^|]*)/([^/|]+?)(?: \||$)")     # take_from's note
SERVICE = {"2 W Saver": "Saver Bike", "2 W Standard": "Standard Bike", "4 W Standard": "Standard Car"}


@dataclass
class Slot:
    """One trip without Passenger Fare leaving a delivered week, and the trip taking its place."""
    week: str                      # Monday of the week it leaves
    out: dict                      # the row leaving: status 'done' until --apply, then 'voided'
    group: str                     # its vehicle group by Service Type, as the customer counts
    into: dict | None = None       # the row taking its place
    name: str | None = None        # the picture name that row takes (its Order ID from W46 on)
    why: str | None = None         # why no row takes its place
    done: bool = False             # `into` sits in the week already (an earlier --apply)


def _group(r):
    return GROUP_OF.get(car_is_standard((r.get("service_type") or "").strip())) or (r.get("category") or "").strip()


def _rows_where(d_from, *where):
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(*db.TRIP_COLS, j.driver_name, j.category)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id))
            .where(j.date_from == d_from, j.date_to == week_end(d_from), *where)
            .order_by(t.id)).mappings().all()]


def no_fare_slots(weeks):
    """[Slot] for every row of `weeks` without Passenger Fare: the ones still in the file, then the
    ones an earlier --apply took out, each with the row that took its place when there is one."""
    slots = []
    for d in weeks:
        wk = week_label(d)
        rows = week_rows(d, week_end(d))
        took = {}
        for r in rows:
            m = IN_MARK.search(r.get("note") or "")
            if m and m.group(1) == wk:
                took[int(m.group(2))] = r
        gone = _rows_where(d, db.trips.c.status == "voided", db.trips.c.note.like(f"{FIX} {wk}: {OUT_WHY}%"))
        for r in [r for r in rows if db.customer_gap(r)] + gone:
            into = took.get(r["id"])
            slots.append(Slot(d, r, _group(r), into, into and into.get("customer_image"), done=into is not None))
    return slots


def delivered(drive, exports_id, d_from):
    """{(group folder, picture name): file id} of a week's customer pictures, with the ones an
    earlier run moved into its _โยกไปงานแก้ under (TAKEN_DIR, name)."""
    top = next((f["id"] for f in drive.list_folders(exports_id) if f["name"].strip() == week_label(d_from)), None)
    out = {}
    for g in (drive.list_folders(top) if top else []):
        name = g["name"].strip()
        if not name.startswith("_") or name == TAKEN_DIR:
            out.update({(name, i["name"]): i["id"] for i in drive.list_images(g["id"])})
    return out


def _picture(pics, r):
    """(file id, still in its group folder) of a row's customer picture, or None."""
    name = r.get("customer_image")
    fid = pics.get(((r.get("category") or "").strip(), name))
    if fid:
        return fid, True
    fid = pics.get((TAKEN_DIR, name))
    return (fid, False) if fid else None


def no_fare_sources(src, groups, pics):
    """({group: [row, ...]}, Counter of why not): the rows of week `src` that can go to the customer
    as they are, in the order take_from hands them out (the rider with the most rows first)."""
    out, skipped = defaultdict(list), Counter()
    for r in take_from(src, groups):
        why = (OUT_WHY if db.customer_gap(r) else
               "ตัวเลขไม่ผ่านการตรวจ" if r.get("check_status") != "pass" else
               "สองครึ่งเงินไม่ตรงกัน" if halves_conflict(r) else
               "ไม่พบรูปที่ส่งลูกค้าบน Drive" if not _picture(pics, r) else None)
        if why:
            skipped[why] += 1
        else:
            out[_group(r)].append(r)
    return out, skipped


def fresh_name(rider, d_from, trip_date, used, ids):
    """A picture name no row of the week has ever held, added to `used`. From ORDER_ID_FROM it is
    the rider's Order ID for that day, numbered after the day's highest — the row that left counts,
    so its number is never given again; otherwise the week-and-number name after the rider's highest."""
    did = ids.get(rider) if order_id.applies(d_from) else None
    if did and trip_date:
        day = order_id.stamp(trip_date)
        seq = 1 + max((p[2] for p in map(order_id.parse, used) if p and p[:2] == (did, day)), default=0)
        name = order_id.picture_name(did, trip_date, seq)
        if seq <= 99 and name not in used:
            used.add(name)
            return name
    wkn = f"WK{date.fromisoformat(d_from).isocalendar()[1]:02d}"
    return next_name(rider, wkn, {k for k in (_number_in(x, rider, wkn) for x in used) if k}, used)


def plan_no_fare(weeks, src, pics):
    """(slots, skipped, repeats). Each slot with no row in its place gets the next row of week `src`
    in its group that is no trip `weeks` hold already, the rows that left included, and the name its
    picture will take. repeats: [(source row, the row it repeats)] passed over on the way."""
    slots = no_fare_slots(weeks)
    todo = [s for s in slots if not s.into]
    sources, skipped = no_fare_sources(src, {s.group for s in todo}, pics)
    held = [r for d in weeks for r in week_rows(d, week_end(d))] + [s.out for s in slots if s.out["status"] != "done"]
    seen, fares = Seen(held), defaultdict(list)
    for r in held:
        if r.get("base_fare") is not None:
            fares[round(r["base_fare"], 2)].append(r)
    used = {d: {r["customer_image"] for r in _rows_where(d, db.trips.c.customer_image.isnot(None))} for d in weeks}
    ids = db.driver_ids()
    queue = {g: deque(rs) for g, rs in sources.items()}
    repeats = []
    for s in todo:
        q = queue.get(s.group, deque())
        while q:
            r = q.popleft()
            other = seen.repeat_of(r) or (r.get("base_fare") is not None
                                          and same_trip.find_twin(r, fares[round(r["base_fare"], 2)])[0])
            if other:
                repeats.append((r, other))
                continue
            seen.add(r)
            if r.get("base_fare") is not None:
                fares[round(r["base_fare"], 2)].append(r)
            s.into = r
            s.name = fresh_name(s.out["driver_name"], s.week, s.out["trip_date"], used[s.week], ids)
            break
        else:
            s.why = f"{week_label(src)} ไม่มีงาน {SERVICE.get(s.group, s.group)} ที่ใช้แทนได้เหลือแล้ว"
    return slots, skipped, repeats


def apply_no_fare(drive, exports_id, slots, src, pics, log=print):
    """Each slot whole, in turn: the new picture first, the source week's picture into its
    _โยกไปงานแก้, then both rows in one transaction, so a run stopped anywhere leaves rows the next
    plan reads the same way. The row that leaves is voided, never deleted. A source row someone
    changed since the plan read it stays where it is, and so does its slot. Returns (out, in)."""
    t = db.trips.c
    folders = {}

    def folder(*path):
        if path not in folders:
            folders[path] = drive.ensure_folder(folder(*path[:-1]) if len(path) > 1 else exports_id, path[-1])
        return folders[path]

    gone = put = 0
    for s in slots:
        if s.done or (s.out["status"] != "done" and not s.into):
            continue
        wk = week_label(s.week)
        if s.into:
            fid, in_group = _picture(pics, s.into)
            drive.upload_file(folder(wk, (s.out.get("category") or "อัปโหลดมือ").strip()), s.name,
                              drive.download(fid), "image/jpeg")
            if in_group:
                drive.move_file(fid, folder(week_label(src), TAKEN_DIR))
        tag = f"แทนด้วย #{s.into['id']}" if s.into else ""
        with db.engine.begin() as c:
            if s.into:
                if not c.execute(update(db.trips).where(t.id == s.into["id"], t.status == "done", t.committed == 1,
                                                        t.job_id == s.into["job_id"]).values(
                        job_id=s.out["job_id"], trip_date=s.out["trip_date"], customer_image=s.name, committed=1,
                        note=f"{s.into['note']} | {FIX} {wk}: แทน #{s.out['id']} · {s.group}")).rowcount:
                    log(f"  ⚠ #{s.into['id']} เปลี่ยนไปหลังอ่านแผน — ไม่ได้โยก ช่องของ #{s.out['id']} รอรอบหน้า")
                    continue
                c.execute(update(db.ingested_files).where(db.ingested_files.c.trip_id == s.into["id"])
                          .values(job_id=s.out["job_id"]))
                put += 1
            if s.out["status"] == "done":
                note = f"{FIX} {wk}: {OUT_WHY} — เอาออกจากไฟล์ที่ส่งลูกค้า" + (f" · {tag}" if tag else "")
                c.execute(update(db.trips).where(t.id == s.out["id"], t.status == "done").values(
                    status="voided", committed=0, note=note + (f" | {s.out['note']}" if s.out.get("note") else "")))
                gone += 1
            else:
                c.execute(update(db.trips).where(t.id == s.out["id"]).values(note=t.note + f" | {FIX} {wk}: {tag}"))
    return gone, put


def _order(name):
    return order_id.of_picture(name) or name


def _came_from(r):
    """(week label, rider, picture) a row was taken from, as take_from wrote it on its note."""
    m = CAME_FROM.match((r or {}).get("note") or "")
    return m.groups() if m else (None, None, None)


def _state(s):
    if s.done:
        return "ทำแล้ว"
    if s.into:
        return "จะแทน"
    return "จะเอาออก (ไม่มีงานมาแทน)" if s.out["status"] == "done" else "เอาออกแล้ว (ยังไม่มีงานมาแทน)"


def _sheet(wb, title, head, rows, widths):
    from openpyxl.styles import Font
    ws = wb.create_sheet(title)
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = "A2"


CHANGE_COLS = ["สัปดาห์", "Service Type", "Driver Name", "Driver ID", "วันที่", "Order ID ที่เอาออก", "เหตุผล",
               "Order ID ที่ใส่แทน", "Service Type ที่ใส่แทน", "Passenger Fare (THB) ที่ใส่แทน"]


def change_sheet(data, slots):
    """The week's file with a sheet of every trip that left it and the trip in its place."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data))
    ids = db.driver_ids()
    rows = []
    for s in sorted(slots, key=lambda s: (s.group, s.out.get("driver_name") or "", s.out.get("trip_date") or "", s.out["id"])):
        o, n = s.out, s.into or {}
        # the customer is not told which week the trip came from (Fiat 2026-12-06); the plan workbook keeps it
        rows.append([week_label(s.week), SERVICE.get(s.group, s.group), o.get("driver_name"), ids.get(o.get("driver_name")),
                     o.get("trip_date"), _order(o.get("customer_image")), OUT_WHY, _order(n.get("customer_image")),
                     n.get("service_type"), n.get("passenger_paid")])
    _sheet(wb, FIX, CHANGE_COLS, rows, (10, 14, 22, 9, 11, 16, 20, 16, 14, 12))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def no_fare_workbook(slots, skipped, repeats, src):
    """The plan for a person to read before --apply: every slot and what happens to it."""
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    by = defaultdict(list)
    for s in slots:
        by[(s.week, s.group)].append(s)
    _sheet(wb, "สรุป", ["สัปดาห์", "Service Type", "ไม่มี Passenger Fare", "มีงานมาแทน", "ว่าง", "ทำแล้ว"],
           [[week_label(d), SERVICE.get(g, g), len(ss), sum(1 for s in ss if s.into), sum(1 for s in ss if not s.into),
             sum(s.done for s in ss)] for (d, g), ss in sorted(by.items())]
           + [[], [f"{week_label(src)} ใช้แทนไม่ได้", "", "จำนวน"]] + [[k, "", v] for k, v in skipped.most_common()]
           + [["ซ้ำกับงานในสัปดาห์ที่แก้", "", len(repeats)]], (30, 14, 18, 12, 8, 8))
    ids = db.driver_ids()
    rows = []
    for s in slots:
        o, n = s.out, s.into or {}
        was, rider, pic = _came_from(n)
        rows.append([week_label(s.week), SERVICE.get(s.group, s.group), o.get("driver_name"), ids.get(o.get("driver_name")),
                     o["id"], _order(o.get("customer_image")), o.get("trip_date"), o.get("service_type"), _state(s),
                     n.get("id"), was, rider, _order(pic), n.get("service_type"), n.get("passenger_paid"),
                     _order(s.name), s.why])
    _sheet(wb, "รายการ", ["สัปดาห์", "Service Type", "ไรเดอร์", "Driver ID", "id ที่เอาออก", "Order ID ที่เอาออก", "วันที่",
                          "Service Type ที่เอาออก", "ผล", "id ที่มาแทน", "มาจาก", "ไรเดอร์เดิม", "Order ID เดิม",
                          "Service Type ที่มาแทน", "Passenger Fare ที่มาแทน", "Order ID ใหม่", "เหตุผลที่ว่าง"],
           rows, (10, 14, 22, 9, 9, 16, 11, 14, 24, 9, 10, 22, 16, 14, 12, 16, 36))
    _sheet(wb, "ซ้ำ-ไม่ใช้", ["id", "ไรเดอร์", "Order ID", "รหัสการจอง", "ค่ารอบ", "ซ้ำกับ id", "ไรเดอร์ที่ซ้ำ", "Order ID ที่ซ้ำ"],
           [[r["id"], r.get("driver_name"), _order(r.get("customer_image")), r.get("booking_code"), r.get("base_fare"),
             o["id"], o.get("driver_name"), _order(o.get("customer_image"))] for r, o in repeats],
           (9, 22, 16, 22, 8, 9, 22, 16))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def report_no_fare(slots, skipped, repeats, src, log=print):
    """Totals for the log, which is public: counts only, never a rider, a code or a picture name."""
    by = defaultdict(list)
    for s in slots:
        by[(s.week, s.group)].append(s)
    for (d, g), ss in sorted(by.items()):
        log(f"  {week_label(d)} · {SERVICE.get(g, g)}: ไม่มี Passenger Fare {len(ss)} · มีงานมาแทน "
            f"{sum(1 for s in ss if s.into)} · ว่าง {sum(1 for s in ss if not s.into)} · ทำแล้ว {sum(s.done for s in ss)}")
    for d in sorted({s.week for s in slots}):
        lost = Counter(s.out.get("driver_name") for s in slots if s.week == d)
        log(f"  {week_label(d)}: ไรเดอร์ที่เสียงาน {len(lost)} คน · มากสุดคนละ {max(lost.values())} เที่ยว")
    log(f"  {week_label(src)} ใช้แทนไม่ได้: " + " · ".join(f"{k} {v}" for k, v in skipped.most_common())
        + f" · ซ้ำกับงานในสัปดาห์ที่แก้ {len(repeats)}")
    now = Counter(_group(r) for r in week_rows(src, week_end(src)) if (r.get("driver_name") or "") != HOLDING_RIDER)
    took = Counter(s.group for s in slots if s.into and not s.done)
    log(f"  {week_label(src)} ตอนนี้ → หลังโยก: " + " · ".join(
        f"{SERVICE.get(g, g)} {now[g]:,} → {now[g] - took[g]:,}" for g in sorted(now)))
    gave = Counter(s.into.get("driver_name") for s in slots if s.into and not s.done)
    if gave:
        log(f"  ไรเดอร์ใน {week_label(src)} ที่ถูกโยกงาน {len(gave)} คน · มากสุดคนละ {max(gave.values())} เที่ยว")


def reissue(drive, exports_id, weeks, log=print):
    """Each week's Phase 3 file written again over the one delivered (same folder and name, so the
    same Drive file), with the sheet of what left and what came in; its picture folders tidied to
    the rows in it first, which moves the pictures of the rows that left into _ไม่อยู่ในไฟล์."""
    import excel_writer
    import week_files
    for d in weeks:
        week_files.tidy(drive, exports_id, d, week_end(d), log=log)
        rows = week_rows(d, week_end(d))
        slots = no_fare_slots([d])
        data = change_sheet(excel_writer.build_fare_lines_workbook(rows, every_week=True), slots)
        drive.upload_xlsx(week_files.folder(drive, exports_id, d), week_files.name(d), data)
        log(f"📄 {week_label(d)}/{week_files.name(d)}: {len(rows):,} แถว · ชีต {FIX} {len(slots)} แถว")


def audit_after(drive, exports_id, weeks, log=print):
    """week_audit over each week with its pictures, the report in Exports/_ตรวจสัปดาห์. True when the
    four checks this batch is held to are all 0."""
    import week_audit
    bar = (week_audit.NO_FARE, "งานซ้ำ-รหัสการจอง", "ชื่อรูปซ้ำในกลุ่มเดียวกัน", "รูปหายจาก Drive")
    clean = True
    for d in weeks:
        rows = week_rows(d, week_end(d))
        found = week_audit.audit(rows, week_audit.pictures_on_drive(drive, exports_id, d))
        log(f"\nตรวจ {week_label(d)}")
        log("\n".join(week_audit.summary(rows, found)))
        drive.upload_xlsx(drive.ensure_folder(exports_id, week_audit.DRIVE_DIR), f"ตรวจ {week_label(d)}.xlsx",
                          week_audit.build_xlsx(rows, found, d))
        counts = {k: len(found[k]) if k in found else None for k in bar}
        ok = all(v == 0 for v in counts.values())
        log(("✓ " if ok else "✗ ") + week_label(d) + ": " + " · ".join(
            f"{k} {'ตรวจไม่ได้' if v is None else v}" for k, v in counts.items()))
        clean = clean and ok
    return clean


def replace_no_fare(drive, exports_id, weeks, src, report="", apply=False, log=print):
    """--replace-nofare: the plan in the log and as a workbook in Exports/<report>/; with `apply`,
    the rows and pictures, both weeks' files again, the source week's file, and the audit.
    Returns the exit code: 1 when the audit after --apply is not clean."""
    if not src or src in weeks:
        log("✗ ต้องระบุ --take-from เป็นสัปดาห์ที่ไม่อยู่ใน --weeks")
        return 2
    pics = delivered(drive, exports_id, src)
    slots, skipped, repeats = plan_no_fare(weeks, src, pics)
    log(f"\nแผน{FIX}: {', '.join(map(week_label, weeks))} · งานที่ไม่มี Passenger Fare {len(slots)} เที่ยว · "
        f"เติมจาก {week_label(src)}")
    report_no_fare(slots, skipped, repeats, src, log)
    report = report or f"{FIX} " + "-".join(f"WK{date.fromisoformat(d).isocalendar()[1]:02d}" for d in weeks)
    name = f"แผน{FIX} ไม่มี Passenger Fare {'-'.join(week_label(d)[-3:] for d in weeks)}.xlsx"
    drive.upload_xlsx(drive.ensure_folder(exports_id, report), name, no_fare_workbook(slots, skipped, repeats, src))
    log(f"📋 แผนรายเที่ยว → Exports/{report}/{name}")
    if not apply:
        log("\n(รายงานอย่างเดียว — ใส่ --apply เพื่อทำจริง)")
        return 0
    gone, put = apply_no_fare(drive, exports_id, slots, src, pics, log)
    log(f"\n✓ เอาออก {gone} เที่ยว · ใส่แทน {put} เที่ยว")
    reissue(drive, exports_id, weeks, log)
    if src not in db.closed_weeks():
        import week_files
        week_files.write(drive, exports_id, weeks=[(src, week_end(src))], log=log)
    return 0 if audit_after(drive, exports_id, weeks, log) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="เติมงานสัปดาห์ที่ส่งแล้ว จากโฟลเดอร์ที่ Ops ให้ — เฉพาะกลุ่มที่ยังขาด")
    ap.add_argument("--source", default="", help="id โฟลเดอร์รูป (คั่นด้วยจุลภาค)")
    ap.add_argument("--weeks", required=True, help="วันจันทร์ของแต่ละสัปดาห์ เรียงตามลำดับที่จะเติมก่อน")
    ap.add_argument("--skip", default=SKIP_DEFAULT, help="regex ชื่อไฟล์ที่ไม่เอา")
    ap.add_argument("--read", action="store_true", help="จับคู่และอ่านรูปใหม่เข้าที่พัก")
    ap.add_argument("--apply", action="store_true", help="ลงงานตามแผนจริง")
    ap.add_argument("--renumber", action="store_true", help="ตั้งชื่อรูปใหม่ให้แถวที่เติมแล้วชื่อชนกับแถวอื่นในกลุ่มเดียวกัน")
    ap.add_argument("--report", default="", help="โฟลเดอร์ใน Exports ที่จะวางไฟล์แผนรายเที่ยว (ว่าง = ไม่เขียน)")
    ap.add_argument("--take-from", default="", help="วันจันทร์ของสัปดาห์ที่จะโยกงานมาเติม (แทนรูปจาก Ops)")
    ap.add_argument("--rename-rider", default="",
                    help="'เลขเดิม=ชื่อจริง;…' เปลี่ยนชื่อไรเดอร์ที่เป็นตัวเลข พร้อมชื่อรูปที่ส่งลูกค้า")
    ap.add_argument("--repeats", action="store_true",
                    help="อ่านอย่างเดียว: นับแถวของสัปดาห์ --take-from ที่เป็นสลิปเดียวกับงานใน --weeks")
    ap.add_argument("--replace-nofare", action="store_true",
                    help="เอางานที่ไม่มี Passenger Fare ออกจาก --weeks แล้วใส่งานของ --take-from แทน ให้ไรเดอร์คนเดิม")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    db.init_db()
    weeks = [w.strip() for w in a.weeks.split(",") if w.strip()]
    shut = set(db.closed_weeks())
    for d in weeks:
        print(f"{week_label(d)} ({d}..{week_end(d)}){' · ปิดสัปดาห์แล้ว' if d in shut else ''} · "
              + " · ".join(f"{g} ว่าง {max(0, v)}" for g, v in sorted(room_left(d, week_end(d)).items())))
    if a.replace_nofare:
        import roster
        return replace_no_fare(roster._drive(), config.DRIVE_EXPORTS_FOLDER_ID, weeks, a.take_from.strip(),
                               a.report, a.apply)
    drive = None
    if a.repeats:
        src = a.take_from.strip()
        if not src:
            print("✗ ต้องระบุ --take-from")
            return 2
        found = repeats_between(src, weeks)
        total = len(week_rows(src, week_end(src)))
        data = repeats_report(src, found, total)
        if a.report:
            import roster
            drive = roster._drive()
            exp = config.DRIVE_EXPORTS_FOLDER_ID
            folder = next((f["id"] for f in drive.list_folders(exp) if f["name"].strip() == a.report), None) \
                or drive.ensure_folder(exp, a.report)
            name = f"งาน {week_label(src)} ที่ซ้ำกับ {'-'.join(week_label(d)[-3:] for d in weeks)}.xlsx"
            drive.upload_xlsx(folder, name, data)
            print(f"📋 รายเที่ยว → Exports/{a.report}/{name}")
        return 0
    if a.rename_rider:
        import roster
        names = dict(p.split("=", 1) for p in a.rename_rider.split(";") if "=" in p)
        names = {k.strip(): v.strip() for k, v in names.items() if k.strip() and v.strip()}
        n = rename_riders(roster._drive(), config.DRIVE_EXPORTS_FOLDER_ID, weeks, names)
        print(f"✓ เปลี่ยนชื่อ {n} แถว")
        return 0
    if a.renumber:
        import roster
        n = renumber(roster._drive(), config.DRIVE_EXPORTS_FOLDER_ID, weeks)
        print(f"✓ ตั้งชื่อรูปใหม่ {n} แถว")
        return 0
    if a.read or a.apply:
        import roster
        drive = roster._drive()
    if a.read:
        ids = [x.strip() for x in a.source.split(",") if x.strip()]
        if not ids:
            print("✗ ต้องระบุ --source")
            return 2
        wk = next((f for f in drive.list_folders(config.DRIVE_INBOX_FOLDER_ID)
                   if f["name"].strip() == weeks_folder_name(weeks[0])), None)
        parent = wk["id"] if wk else ids[0]
        read_rows(drive, ids, weeks, drive.ensure_folder(parent, f"_{MARK}"), a.skip)
    extra = []
    if a.take_from:
        short = {g for d in weeks for g, v in room_left(d, week_end(d)).items() if v > 0}
        extra = take_from(a.take_from.strip(), short)
        print(f"โยกจาก {week_label(a.take_from.strip())}: กลุ่มที่ยังขาด {', '.join(sorted(short)) or '-'} · "
              f"แถวที่โยกได้ {len(extra)}")
    planned = plan(weeks, extra)
    print(f"\nแผน: แถวที่รอเติม {len(planned)}")
    summary(planned)
    if a.report:
        import roster
        drive = drive or roster._drive()
        exp = config.DRIVE_EXPORTS_FOLDER_ID
        folder = next((f["id"] for f in drive.list_folders(exp) if f["name"].strip() == a.report), None) \
            or drive.ensure_folder(exp, a.report)
        name = f"แผนเติมงาน {'-'.join(week_label(d)[-3:] for d in weeks)}.xlsx"
        drive.upload_xlsx(folder, name, plan_workbook(planned))
        print(f"📋 แผนรายเที่ยว → Exports/{a.report}/{name}")
    if not a.apply:
        print("\n(รายงานอย่างเดียว — ใส่ --apply เพื่อลงงานจริง)")
        return 0
    n = apply(drive, config.DRIVE_EXPORTS_FOLDER_ID, planned)
    print(f"\n✓ ลงงานแล้ว {n} เที่ยว")
    return 0


def weeks_folder_name(d_from):
    """'2026-08-17' → 'Week 17-23 Aug' — the Inbox folder of that week."""
    a = date.fromisoformat(d_from)
    b = a + timedelta(days=6)
    if a.month == b.month:
        return f"Week {a.day}-{b.day} {a:%b}"
    return f"Week {a.day} {a:%b}-{b.day} {b:%b}"


if __name__ == "__main__":
    sys.exit(main())
