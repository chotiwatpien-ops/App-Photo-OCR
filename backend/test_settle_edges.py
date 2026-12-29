# -*- coding: utf-8 -*-
"""What settling a week does when something goes wrong halfway (the review of 2026-12-29):
Drive refuses a slip, somebody closes the week meanwhile, next week has no folder yet, and an
approved trip that came back finds no rider."""
import hashlib
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
WORK = tempfile.mkdtemp(prefix="pocr-settle-edges-")
os.environ["PHOTO_OCR_DATA"] = WORK
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert, select                            # noqa: E402

import accounting                                                # noqa: E402
import config                                                    # noqa: E402
import db                                                        # noqa: E402
import file_after_read as far                                    # noqa: E402
import free_dup_seats                                            # noqa: E402
import overview                                                  # noqa: E402
import settle_weeks                                              # noqa: E402
import week_phase3                                               # noqa: E402
from memory_drive import MemoryDrive                             # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
free_dup_seats.STALE_DAYS = 10 ** 5
T = config.WEEKLY_TARGET_PER_GROUP = 3
W51, W52 = ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27")
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


def world(approved, staged, next_folder=True):
    """W51 with this many approved and waiting Saver Bike trips. Returns the Drive."""
    with db.engine.begin() as c:
        for t in reversed(db.meta.sorted_tables):
            c.execute(t.delete())
    d = MemoryDrive()
    week = d.ensure_folder("inbox", "Week 14-20 Dec")
    if next_folder:
        d.ensure_folder("inbox", "Week 21-27 Dec")
    config.DRIVE_EXPORTS_FOLDER_ID = d.ensure_folder("exports", "Export Pic")
    db.name_pool_load([("ไรเดอร์ก", "2W", "Win")])
    folder = d.ensure_folder(d.ensure_folder(week, "2 W Saver"), "01 ไรเดอร์ก Win")
    hold = d.ensure_folder(week, far.HOLDING_DIR)
    jobs = ((db.create_job("ไรเดอร์ก Win", "Trips", *W51, category="2 W Saver", drive_folder_id=folder), folder, approved, 1),
            (db.create_job(far.HOLDING_RIDER, "Trips", *W51, drive_folder_id=hold), hold, staged, 0))
    n = 0
    with db.engine.begin() as c:
        for job, where, many, committed in jobs:
            for _ in range(many):
                n += 1
                tid = c.execute(insert(db.trips).values(
                    job_id=job, file_name=f"{n}.jpg", kind="full", status="done", committed=committed,
                    service_type="Saver Bike", base_fare=100 + n, net_earnings=100 + n, passenger_paid=120 + n,
                    check_status="pass", trip_date="2026-12-16", trip_time=f"{n:02d}:00",
                    booking_code=hashlib.sha1(str(n).encode()).hexdigest()[:14].upper())).inserted_primary_key[0]
                c.execute(insert(db.ingested_files).values(
                    drive_id=d.upload_file(where, f"{n}.jpg", b"", ""), name=f"{n}.jpg", job_id=job, trip_id=tid,
                    ingested_at="2026-12-29"))
    return d


def rows():
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(db.trips.c.id, db.trips.c.job_id, db.trips.c.trip_date, db.jobs.c.date_from, db.jobs.c.date_to,
                   db.jobs.c.driver_name, db.trips.c.committed, db.trips.c.note)
            .select_from(db.trips.join(db.jobs, db.jobs.c.id == db.trips.c.job_id)).order_by(db.trips.c.id)).mappings()]


def approve(jobs):
    for j in jobs:
        db.auto_approve_job(j)


def settle(drive, approve=approve):
    return settle_weeks.settle(drive, "inbox", approve, log=lambda *_: None)


def in_own_week(rs):
    return all(r["date_from"] <= r["trip_date"] <= r["date_to"] for r in rs)


# --- Drive refuses one slip ---------------------------------------------------------------------
d = world(approved=6, staged=0)
real, refused = d.move_file, next(i for i, (_p, n, _b) in d.files.items() if n == "5.jpg")


def refusing(fid, dest):
    if fid == refused:
        raise RuntimeError("Drive 500")
    real(fid, dest)


d.move_file = refusing
res = settle(d)
rs = rows()
check("Drive ไม่ยอมย้ายรูปหนึ่งใบ: อีกสองงานไปวีค 52 ได้ งานนั้นอยู่ที่เดิมพร้อมรูป",
      [r["date_from"] for r in rs] == [W51[0]] * 3 + [W52[0], W51[0], W52[0]], [r["date_from"] for r in rs])
check("❗ งานที่ย้ายไปแล้วมีวันที่ของวีค 52 แม้รอบนั้นไม่จบ", in_own_week(rs), [(r["date_from"], r["trip_date"]) for r in rs])
check("แจ้งเป็นปัญหา และทั้งสองวีคจะได้ Excel ใหม่", len(res["issues"]) == 1 and res["weeks"] == {W51, W52}, res)
d.move_file = real
settle(d)
check("❗ รอบถัดไป Drive ปกติ: วีค 51 เหลือพอดีเป้า", db.week_group_counts(*W51) == {"2 W Saver": T}
      and in_own_week(rows()), db.week_group_counts(*W51))

# --- somebody closes the week while the round is settling it --------------------------------------
d = world(approved=2, staged=4)


def close_meanwhile(jobs):
    approve(jobs)
    db.close_week(*W51, by="test")


settle(d, close_meanwhile)
check("❗ คนล็อกวีค 51 ระหว่างรอบ: ไม่มีงานไหนถูกย้ายออกหลังล็อก", all(r["date_from"] == W51[0] for r in rows()))

# --- next week has no folder yet ------------------------------------------------------------------
d = world(approved=4, staged=1, next_folder=False)
res = settle(d)
check("❗ วีคหน้ายังไม่มีโฟลเดอร์: ระบบสร้างให้ชื่อแบบเดียวกัน แล้วย้ายส่วนเกินไปครบ",
      not res["issues"] and db.week_group_counts(*W51) == {"2 W Saver": T}
      and [n for p, n in d.folders.values() if p == "inbox"] == ["Week 14-20 Dec", "Week 21-27 Dec"]
      and not far.staged_rows(*W51), (res, d.folders))

# --- an approved trip waiting for a rider is on no page and in no file -----------------------------
d = world(approved=2, staged=1)
with db.engine.begin() as c:
    c.execute(db.trips.update().where(db.trips.c.file_name == "3.jpg").values(committed=1))
groups, _u, _e = overview.progress(overview.week_rows(*W51), T)
report = accounting.weekly(accounting.build(*W51))["services"]["Saver Bike"]
card = db.week_scorecard(*W51)["by_service"]["Saver Bike"]
check("❗ งานที่อนุมัติแล้วแต่ยังรอไรเดอร์: ทุกหน้านับเท่ากัน และไม่อยู่ใน Excel ลูกค้า",
      (groups[0]["filed"], report, card, len(week_phase3.week_rows(*W51))) == (2, 2, 2, 2),
      (groups[0]["filed"], report, card, len(week_phase3.week_rows(*W51))))

shutil.rmtree(WORK, ignore_errors=True)
print("\nผ่านทั้งหมด ✅" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
