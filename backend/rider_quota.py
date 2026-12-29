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

from sqlalchemy import select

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
    """The week's live rows that belong to a rider: not the waiting room's, not a hand upload's."""
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(t.id, t.status, t.file_name, t.service_type, t.customer_image, t.note,
                   j.id.label("job_id"), j.driver_name, j.category)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id))
            .where(j.date_from == d_from, j.date_to == d_to, t.status.in_(LIVE),
                   j.driver_name != db.HOLDING_RIDER, j.category.isnot(None), j.category != "")
            .order_by(t.id)).mappings().all()]


def _raised(d_from):
    """{group or wheel: quota} Ops raised for one of this week's rounds. The next round goes back to
    21 for new work, and must not take the extra trips away again."""
    try:
        return json.loads(db.state_get(f"rider_quota:{d_from}") or "{}")
    except ValueError:
        return {}


def allocator(drive, week_id, d_from, d_to, log=print):
    """Who has a seat this week, counted from the rows and from the pictures in the folders."""
    if config.WEEK_QUOTA:
        raised = _raised(d_from)
        for k, n in config.WEEK_QUOTA.items():
            raised[k] = max(n, raised.get(k, 0))
        db.state_set(f"rider_quota:{d_from}", json.dumps(raised))
    names = {k: [n for n, kd in db.name_pool_for(k[0]) if kd == k[1]]
             for k in (("2W", "Win"), ("2W", "Home"), ("4W", "Taxi"), ("4W", "Home"))}
    return distribute.Allocator(
        drive, week_id, names, log=log, styles=db.rider_styles(week_id), first=db.name_pool_first(),
        not_counted=free_dup_seats.dead_pictures(db.jobs_by_week().get((d_from, d_to), [])),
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
    """{rider: (trips held, quota, [rows to hand on])} for whoever is over. The rows that go are the
    ones the customer has no picture of yet, then those carried in from the week before, then the newest."""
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
            free = sorted((r for r in rows if r["status"] == "done"), reverse=True,
                          key=lambda r: (r["customer_image"] is None, mark in (r["note"] or ""), r["id"]))
            out[rider] = (len(rows), quota, free[:len(rows) - quota])
    return out


def even(drive, inbox_id, d_from, d_to, log=print):
    """Hand every trip above a rider's quota to somebody with room. Returns (moved, [why not])."""
    over = surplus(d_from, d_to)
    if not over:
        return 0, []
    import ingest
    from carry_excess import REPLACED_DIR
    from rebalance_quota import week_folder
    week = week_folder(drive, inbox_id, d_from, d_to)
    if week is None:
        return 0, [f"ไม่พบโฟลเดอร์สัปดาห์ที่เริ่ม {d_from} ใน Inbox"]
    alloc = allocator(drive, week["id"], d_from, d_to, log=log)
    exports = ingest.export_week_folder(drive, d_from)
    export_dir = {f["name"].strip(): f["id"] for f in drive.list_folders(exports)} if exports else {}
    pics = db.drive_ids_for_trips([r["id"] for _n, _q, rows in over.values() for r in rows])
    delivered, moved, stuck = {}, 0, []
    for rider, (held, quota, rows) in sorted(over.items()):
        for r in rows:
            group = GROUP_OF.get(car_is_standard((r["service_type"] or "").strip())) or r["category"].strip()
            fid, why = alloc.folder_for(group, wheel_of(group))
            if fid is None:
                stuck.append(f"{rider} มี {held} งาน เกินโควตา {quota} และไม่มีใครว่างรับ #{r['id']} — {why}")
                continue
            to = alloc.rider_at(fid)
            try:
                if pics.get(r["id"]):
                    drive.move_file(pics[r["id"]], fid)
                old = export_dir.get(r["category"].strip())
                if r["customer_image"] and old:
                    if old not in delivered:
                        delivered[old] = {i["name"]: i["id"] for i in drive.list_images(old)}
                    if r["customer_image"] in delivered[old]:
                        drive.move_file(delivered[old][r["customer_image"]],
                                        drive.ensure_folder(exports, REPLACED_DIR))
            except Exception as e:  # noqa: BLE001 — this trip waits for the next round; the rest go on
                stuck.append(f"{rider} มี {held} งาน เกินโควตา {quota} · Drive ไม่ยอมย้ายรูปของ #{r['id']}: {str(e)[:80]}")
                continue
            note = f"ย้ายจาก {rider} เพราะเกินโควตา {quota} งานต่อสัปดาห์ → {to} (เดิม job #{r['job_id']})"
            db.move_trips_to_job([r["id"]], job_of(fid, to, group, d_from, d_to, "committed", log), {r["id"]: {
                "customer_image": None, "note": f"{note} | {r['note']}" if r["note"] else note}})
            moved += 1
            log(f"  👤 #{r['id']} {rider} ({held}/{quota}) → {to} · {group}")
    return moved, stuck
