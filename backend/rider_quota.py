# -*- coding: utf-8 -*-
"""Nobody holds more than a week's quota of trips, whichever way a trip reaches them.

Every step that gives a trip to a rider asks the same distribute.Allocator, built here over the week
as it stands: filing a read row (file_after_read), carrying one to next week (carry_excess), bringing
one back (carry_back). Those last two used to keep the trip with the rider it had, full or not, and
W52 opened with somebody at 22 (Fiat 2026-12-30: "ไม่ควรเกิน").

even() runs at the start of settling each open week and covers what no step decides: a repeat
somebody puts back after its seat was given away, or slips dropped into a rider's folder by hand."""
import json
from collections import Counter, defaultdict

from sqlalchemy import or_, select

import config
import db
import distribute
import free_dup_seats
from pipeline import car_is_standard

GROUP_OF = {"Saver Bike": "2 W Saver", "Standard Bike": "2 W Standard",
            "Standard Car": "4 W Standard", "Saver Car": "4 W Standard"}
LIVE = ("done", "pending", "error")          # what takes a seat, as overview.riders_with_room counts it


def wheel_of(group):
    return "2W" if group.startswith("2 W") else "4W"


def week_rows(d_from, d_to):
    """The week's live trips that belong to a rider: not the waiting room's, not a hand upload's,
    and not half a trip, which is no trip until its other half is found beside it."""
    t, j = db.trips.c, db.jobs.c
    whole = or_(t.committed == 1, t.kind.is_(None), t.kind.notin_(("top", "bottom")),
                t.id.in_(select(t.merged_into).where(t.merged_into.isnot(None))))
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(t.id, t.status, t.file_name, t.service_type, t.customer_image, t.note,
                   j.id.label("job_id"), j.driver_name, j.category, j.drive_folder_id)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id))
            .where(j.date_from == d_from, j.date_to == d_to, t.status.in_(LIVE), whole,
                   j.driver_name != db.HOLDING_RIDER, j.category.isnot(None), j.category != "")
            .order_by(t.id)).mappings().all()]


def _raised(d_from):
    """{group or wheel: quota} Ops gave this week's rounds. The next round goes back to 21 for new
    work, and must not take the extra trips away again. This round's own figure replaces an earlier
    one, so a figure typed wrong is put right by a round with the right one."""
    try:
        return {**json.loads(db.state_get(f"rider_quota:{d_from}") or "{}"), **config.WEEK_QUOTA}
    except ValueError:
        return dict(config.WEEK_QUOTA)


def _remember(d_from):
    if config.WEEK_QUOTA:
        db.state_set(f"rider_quota:{d_from}", json.dumps(_raised(d_from)))


def allocator(drive, week_id, d_from, d_to, placing=(), log=print):
    """Who has a seat this week, counted from the rows and from the pictures in the folders.

    placing: Drive ids of the trips about to be placed. A run cut short after moving a picture
    leaves it in the folder it was meant for, and there it must not take the seat of its own trip."""
    _remember(d_from)
    names = {k: [n for n, kd in db.name_pool_for(k[0]) if kd == k[1]]
             for k in (("2W", "Win"), ("2W", "Home"), ("4W", "Taxi"), ("4W", "Home"))}
    return distribute.Allocator(
        drive, week_id, names, log=log, styles=db.rider_styles(week_id), first=db.name_pool_first(),
        not_counted={*free_dup_seats.dead_pictures(db.jobs_by_week().get((d_from, d_to), [])), *placing},
        held=Counter(r["driver_name"] for r in week_rows(d_from, d_to)))


def seat(alloc, rider, group, own_only=False):
    """(folder id, whose it is, None) for one more trip of `rider`, or of somebody with room when
    their week is full; (None, None, why) when nobody has. own_only: this rider or nobody."""
    fid = alloc.folder_of(rider, group, wheel_of(group))
    if fid:
        return fid, rider, None
    if own_only:
        return None, None, f"{rider} ครบโควตาสัปดาห์นี้แล้ว"
    fid, why = alloc.folder_for(group, wheel_of(group))
    return (fid, alloc.rider_at(fid), None) if fid else (None, None, why)


def handed_note(rider, to):
    return "" if to == rider else f" · {rider} ครบโควตาแล้ว จึงเป็นของ {to}"


def job_of(folder_id, rider, group, d_from, d_to, status=None, log=print):
    """The week's job behind a rider's folder, made if absent."""
    jid = db.find_job_by_folder(folder_id, d_from) or db.find_job(rider, d_from, d_to, category=group)
    if jid is None:
        jid = db.create_job(rider, "Trips", d_from, d_to, category=group,
                            folder_name=f"{group}/{distribute.bare(rider)}", drive_folder_id=folder_id)
        if status:
            db.set_job_status(jid, status)
        log(f"  + job #{jid} {rider} · {group} · {d_from}..{d_to}")
    return jid


def surplus(d_from, d_to):
    """{rider: (trips held, quota, rows)} for whoever is over, their rows in the order they would be
    handed on: those the customer has no picture of yet, then those carried in from the week before,
    then the newest."""
    from carry_back import carried_note
    raised, mark = _raised(d_from), carried_note(d_from, d_to)
    by_rider = defaultdict(list)
    for r in week_rows(d_from, d_to):
        by_rider[r["driver_name"]].append(r)
    out = {}
    for rider, rows in by_rider.items():
        groups = {r["category"].strip() for r in rows}
        quota = max([config.EXPECTED_TRIPS_PER_WEEK]
                    + [raised.get(k, 0) for g in groups for k in (g, wheel_of(g))])
        if len(rows) > quota:
            out[rider] = (len(rows), quota, sorted(rows, reverse=True, key=lambda r: (
                r["customer_image"] is None, mark in (r["note"] or ""), r["id"])))
    return out


def over_quota(d_from, d_to):
    """["name 22/21"] of the riders whose readable trips alone are above quota."""
    return [f"{rider} {n}/{quota}" for rider, (_held, quota, rows) in sorted(surplus(d_from, d_to).items())
            if (n := sum(r["status"] == "done" for r in rows)) > quota]


def even(drive, inbox_id, d_from, d_to, log=print):
    """Hand every trip above a rider's quota to somebody with room. Returns (moved, [why not])."""
    _remember(d_from)
    over = surplus(d_from, d_to)
    if not over:
        return 0, []
    import ingest
    from carry_excess import REPLACED_DIR
    from rebalance_quota import week_folder
    week = week_folder(drive, inbox_id, d_from, d_to)
    if week is None:
        return 0, [f"ไม่พบโฟลเดอร์สัปดาห์ที่เริ่ม {d_from} ใน Inbox"]
    stuck, going = [], []
    for rider, (held, quota, rows) in sorted(over.items()):
        said = f"{rider} มี {held} งาน เกินโควตา {quota}"
        done = [r for r in rows if r["status"] == "done"][:held - quota]
        going += [(rider, quota, said, r) for r in done]
        unread = min(held - quota - len(done), sum(r["status"] == "error" for r in rows))
        if unread:
            stuck.append(f"{said} · {unread} งานเป็นรูปที่อ่านไม่สำเร็จ ย้ายให้ไม่ได้")
    pics = db.drive_ids_for_trips([r["id"] for *_said, r in going])
    alloc = allocator(drive, week["id"], d_from, d_to, placing=pics.values(), log=log)
    exports = ingest.export_week_folder(drive, d_from)
    export_dir = {f["name"].strip(): f["id"] for f in drive.list_folders(exports)} if exports else {}
    delivered, moved = {}, 0
    for rider, quota, said, r in going:
        group = GROUP_OF.get(car_is_standard((r["service_type"] or "").strip())) or r["category"].strip()
        fid, why = alloc.folder_for(group, wheel_of(group))
        if fid is None:
            stuck.append(f"{said} และไม่มีใครว่างรับ #{r['id']} — {why}")
            continue
        to, pic = alloc.rider_at(fid), pics.get(r["id"])
        # not "เดิม job #": that names the job a carried trip goes home to (carry_back.home_job)
        note = f"ย้ายจาก {rider} เพราะเกินโควตา {quota} งานต่อสัปดาห์ → {to} (จาก job #{r['job_id']})"
        try:
            if pic:
                drive.move_file(pic, fid)
            old = export_dir.get(r["category"].strip())
            if r["customer_image"] and old:
                if old not in delivered:
                    delivered[old] = {i["name"]: i["id"] for i in drive.list_images(old)}
                if r["customer_image"] in delivered[old]:
                    drive.move_file(delivered[old][r["customer_image"]],
                                    drive.ensure_folder(exports, REPLACED_DIR))
            db.move_trips_to_job([r["id"]], job_of(fid, to, group, d_from, d_to, "committed", log), {r["id"]: {
                "customer_image": None, "note": f"{note} | {r['note']}" if r["note"] else note}})
        except Exception as e:  # noqa: BLE001 — this trip waits for the next round; the rest go on
            stuck.append(f"{said} · ย้าย #{r['id']} ไม่สำเร็จ: {str(e)[:80]}")
            if pic and r["drive_folder_id"]:
                try:
                    drive.move_file(pic, r["drive_folder_id"])      # the picture stays with its row
                except Exception:  # noqa: BLE001 — the next round finds it by id and moves it on
                    log(f"  ⚠ รูปของ #{r['id']} ยังอยู่ในโฟลเดอร์ของ {to}")
            continue
        moved += 1
        log(f"  👤 #{r['id']} {said} → {to} · {group}")
    return moved, stuck
