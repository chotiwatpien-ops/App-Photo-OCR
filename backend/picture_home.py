# -*- coding: utf-8 -*-
"""Every slip of an open week in the Drive folder of the job its row belongs to.

A trip changes hands in two places, its picture on Drive and its row in the database, and a move cut
short changes one of them. Filing carries on when Drive refuses a picture (file_after_read,
move_staged), and a carry that lost the database left the picture in the other week. Nothing looked
again, so the slip stayed there for good. The round ends by comparing the two and moving the picture:
the row says whose trip it is.

Only a picture found where the system itself puts pictures is moved: a rider's folder, _พร้อมอ่าน or
_ซ้ำ of a week still open. One that somebody put elsewhere, or in a folder inside the rider's own, is
left alone, and so is everything of a closed week."""
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

import config
import db
import free_dup_seats
from file_after_read import HOLDING_DIR
from rider_quota import LIVE

# A broken round leaves a handful. More than this means folders were rearranged by hand or the
# database is wrong about them, and a person looks first.
CAP = 150


def _open_week_folders(drive, inbox_id):
    """Ids of every folder of the open weeks that holds a rider's slips."""
    import ingest
    shut = set(db.closed_weeks())
    weeks = [f["id"] for f in drive.list_folders(inbox_id)
             if f["name"].strip().lower().startswith("week") and (rng := ingest.parse_range(f["name"]))
             and free_dup_seats.week_is_open(rng[0].isoformat(), rng[1].isoformat(), closed=shut)]
    tops = [f for f in drive.folders_in(weeks)
            if f["name"].strip() in (HOLDING_DIR, free_dup_seats.HOLD_DIR)
            or not (f["name"].startswith("_") or f["name"].strip().lower() in ("pool", "กอง"))]
    return {f["id"] for f in tops} | {f["id"] for f in drive.folders_in([f["id"] for f in tops])}


def astray(drive, inbox_id):
    """[(picture id, folder it belongs in)] of the live rows whose picture is in another one."""
    folders = _open_week_folders(drive, inbox_id)
    at = {p["id"]: p["parent"] for p in drive.images_in(sorted(folders))}
    t, j, f = db.trips.c, db.jobs.c, db.ingested_files.c
    with db.engine.begin() as c:
        rows = c.execute(select(f.drive_id, j.drive_folder_id)
                         .select_from(db.trips.join(db.jobs, j.id == t.job_id)
                                      .join(db.ingested_files, f.trip_id == t.id))
                         .where(t.status.in_(LIVE), j.drive_folder_id.in_(sorted(folders)))).all()
    return [(pic, home) for pic, home in rows if pic in at and at[pic] != home]


def bring_home(drive, inbox_id, log=print):
    """Move them. Returns [(key, kind, message)] for the page when a person has to look."""
    todo = astray(drive, inbox_id)
    if not todo:
        return []
    if len(todo) > CAP:
        return [("pictures-home", "folder", f"รูป {len(todo)} ใบอยู่คนละโฟลเดอร์กับงานของมัน เกินเพดาน {CAP} ใบ "
                                            f"ต่อรอบ จึงไม่ย้ายเอง ให้คนดูก่อน")]

    def move(m):
        try:
            drive.move_file(*m)
            return None
        except Exception as e:  # noqa: BLE001 — the next round finds it again
            return str(e)[:80]
    with ThreadPoolExecutor(max_workers=max(1, config.DRIVE_PARALLEL)) as ex:
        failed = [why for why in ex.map(move, todo) if why]
    log(f"🏠 รูปที่อยู่คนละโฟลเดอร์กับงาน {len(todo)} ใบ · ย้ายกลับ {len(todo) - len(failed)}")
    return [("pictures-home", "folder", f"ย้ายรูปไปอยู่กับงานไม่สำเร็จ {len(failed)} ใบ รอบหน้าลองใหม่: "
                                        f"{failed[0]}")] if failed else []
