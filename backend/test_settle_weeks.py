# -*- coding: utf-8 -*-
"""A round leaves no open week above target and nothing waiting that belongs to next week.

The numbers are W51's on 2026-12-29: Saver Bike 1,472 approved + 185 read and waiting, Standard Bike
956 + 570, and the 2W rider folders full of parked repeats, more than one round may sweep. That
week the 570 could not be filed for five rounds, because the repeats' pictures held every seat."""
import hashlib
import os
import shutil
import sys
import tempfile
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")
WORK = tempfile.mkdtemp(prefix="pocr-settle-")
os.environ["PHOTO_OCR_DATA"] = WORK
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert, select, update                     # noqa: E402

import close_week                                                 # noqa: E402
import config                                                     # noqa: E402
import db                                                         # noqa: E402
import file_after_read as far                                     # noqa: E402
import free_dup_seats                                             # noqa: E402
import move_staged                                                # noqa: E402
import overview                                                   # noqa: E402
import settle_weeks                                               # noqa: E402

db.init_db()
free_dup_seats.STALE_DAYS = 100_000        # the weeks below are open whatever today is
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


T = config.WEEKLY_TARGET_PER_GROUP
W51, W52, W53 = ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27"), ("2026-12-28", "2027-01-03")
FOLDER = {W51: "Week 14-20 Dec", W52: "Week 21-27 Dec", W53: "Week 28 Dec-3 Jan"}


class MemoryDrive:
    """Folders and pictures in memory. A picture keeps its id when it moves, as on Google Drive
    (LocalDrive's ids are paths, so a second move would look for it where it used to be)."""

    def __init__(self):
        self.folders, self.files, self.n = {}, {}, 0

    def _id(self):
        self.n += 1
        return f"id{self.n}"

    def list_folders(self, parent):
        return [{"id": i, "name": n} for i, (p, n) in self.folders.items() if p == parent]

    def ensure_folder(self, parent, name):
        found = next((i for i, v in self.folders.items() if v == (parent, name)), None)
        if found is None:
            found = self._id()
            self.folders[found] = (parent, name)
        return found

    def list_images(self, parent):
        return [{"id": i, "name": n} for i, (p, n) in self.files.items() if p == parent]

    def file_meta(self, fid):
        return {"parents": [(self.folders.get(fid) or self.files[fid])[0]]}

    def move_file(self, fid, dest):
        assert dest in self.folders
        self.files[fid] = (dest, self.files[fid][1])


drive = MemoryDrive()
inbox = "inbox"
week_dir = {w: drive.ensure_folder(inbox, name) for w, name in FOLDER.items()}
hold_dir = {w: drive.ensure_folder(week_dir[w], far.HOLDING_DIR) for w in FOLDER}
config.DRIVE_EXPORTS_FOLDER_ID = drive.ensure_folder(inbox, "Export Pic")
NAMES = [f"ไรเดอร์{i:03d}" for i in range(145)]
db.name_pool_load([(n, "2W", "Win") for n in NAMES])
hold = {w: db.create_job(far.HOLDING_RIDER, "Trips", *w, drive_folder_id=hold_dir[w])
        for w in FOLDER}
serial = 0


def add_many(job, folder, svc, n, day, status="done", committed=0, codes=None, **kw):
    global serial
    ids = []
    with db.engine.begin() as c:
        for i in range(n):
            serial += 1
            name, pic = f"t{serial}.jpg", drive._id()
            drive.files[pic] = (folder, name)
            code = codes[i] if codes else "A-" + hashlib.sha1(name.encode()).hexdigest()[:14].upper()
            ids.append(c.execute(insert(db.trips).values(
                job_id=job, file_name=name, status=status, committed=committed, service_type=svc,
                trip_date=day, trip_time=f"{serial // 60 % 24:02d}:{serial % 60:02d}", net_earnings=50, base_fare=50,
                passenger_paid=60 + serial, check_status="pass", kind="full",
                booking_code=code, **kw)).inserted_primary_key[0])
            c.execute(insert(db.ingested_files).values(drive_id=pic, name=name, job_id=job,
                                                       trip_id=ids[-1], ingested_at="2026-12-29"))
    return ids


# the riders of W51: 1,472 Saver and 956 Standard approved, every seat left holding a repeat
left = {"Saver Bike": 1472, "Standard Bike": 956}
approved = []
for n in NAMES:
    room = 21
    for svc in left:
        take = min(room, left[svc])
        dead = room - take if svc == "Standard Bike" else 0
        if not take and not dead:
            continue
        group = far.GROUP_OF[svc]
        folder = drive.ensure_folder(drive.ensure_folder(week_dir[W51], group), f"{n} Win")
        job = db.create_job(f"{n} Win", "Trips", *W51, category=group, drive_folder_id=folder)
        approved += add_many(job, folder, svc, take, "2026-12-16", committed=1)
        add_many(job, folder, svc, dead, "2026-12-16", status="duplicate")
        left[svc] -= take
        room -= take + dead
with db.engine.begin() as c:
    std_codes = [r[0] for r in c.execute(select(db.trips.c.booking_code).where(
        db.trips.c.committed == 1, db.trips.c.service_type == "Standard Bike").limit(4))]
add_many(hold[W51], hold_dir[W51], "Saver Bike", 185, "2026-12-18")
# four of the waiting ones repeat a trip the week already counts: found only when they are approved
add_many(hold[W51], hold_dir[W51], "Standard Bike", 4, "2026-12-14", codes=std_codes)
add_many(hold[W51], hold_dir[W51], "Standard Bike", 566, "2026-12-15")


def rows():
    with db.engine.begin() as c:
        return {r["id"]: dict(r) for r in c.execute(
            select(db.trips, db.jobs.c.date_from, db.jobs.c.date_to, db.jobs.c.driver_name,
                   db.jobs.c.drive_folder_id)
            .select_from(db.trips.join(db.jobs, db.jobs.c.id == db.trips.c.job_id))).mappings().all()}


def pages(week):
    """The figure each page shows per service: ภาพรวม, สรุปงาน, ปิดสัปดาห์."""
    import accounting
    groups, _unplaced, _errors = overview.progress(overview.week_rows(*week), T)
    svc = accounting.weekly(accounting.build(*week))["services"]
    card = close_week.preflight(*week)["card"]["by_service"]
    return [{g["service"]: g["filed"] for g in groups}, svc, card]


def approve(job_ids):
    for j in job_ids:
        db.auto_approve_job(j)


def counts(week):
    return db.week_group_counts(*week), len(far.staged_rows(*week))


def round_():
    open_weeks = [w for w in db.jobs_by_week() if free_dup_seats.week_is_open(*w)]
    filled = move_staged.fill_earlier(drive, inbox, open_weeks, log=lambda *_: None)
    return filled, settle_weeks.settle(drive, inbox, approve, log=lambda *_: None)


before = rows()
dead = sum(r["status"] == "duplicate" for r in before.values())
check(f"ตั้งต้นเหมือนวีค 51: ที่นั่ง 2W เต็มด้วยรูปซ้ำ {dead} ใบ เกินเพดานเก็บกวาด", dead > config.CLEAN_DUP_SEATS_MAX)
check("ตั้งต้น Saver 1,472 + ค้าง 185 · Standard 956 + ค้าง 570", counts(W51) == ({"2 W Saver": 1472, "2 W Standard": 956}, 755), counts(W51))

_filled, res = round_()
have51, wait51 = counts(W51)
have52, wait52 = counts(W52)
check("ไม่มีข้อผิดพลาด", not res["issues"], res["issues"])
check("❗ วีค 51 ทุกกลุ่มหยุดที่ 1,470 พอดี", have51 == {"2 W Saver": T, "2 W Standard": T}, have51)
check("❗ ไม่มีงานค้างในกองพักของวีค 51", wait51 == 0, wait51)
check("❗ ส่วนเกินไปอยู่วีค 52 ครบ: Saver 187 · Standard 52 (งานซ้ำ 4 ถูกคัดออก แล้วเติมด้วยงานถัดไป)",
      have52 == {"2 W Saver": 187, "2 W Standard": 52} and wait52 == 0, (have52, wait52))
after = rows()
check("❗ จำนวนงานรวมเท่าเดิม ไม่มีแถวหาย", after.keys() == before.keys())
check("ค่าที่อ่านมาไม่เปลี่ยน", all(after[i][f] == before[i][f] for i in before for f in
                                ("booking_code", "base_fare", "net_earnings", "service_type", "file_name")))
live = Counter(r["booking_code"] for r in after.values() if r["committed"] and r["status"] == "done")
check("❗ ไม่มีงานไหนถูกนับซ้ำ", max(live.values()) == 1)
check("วันที่ของทุกงานอยู่ในวีคของตัวเอง", all(r["date_from"] <= r["trip_date"] <= r["date_to"] for r in after.values()))
in_folder = set(drive.files.values())
misplaced = [r["file_name"] for r in after.values()
             if (r["drive_folder_id"], r["file_name"]) not in in_folder]
check("❗ รูปอยู่ในโฟลเดอร์เดียวกับงาน", not misplaced, misplaced[:5])
by_rider = Counter((r["date_from"], r["driver_name"]) for r in after.values() if r["status"] == "done")
check("ไม่มีไรเดอร์คนไหนเกิน 21 งาน", max(by_rider.values()) <= 21, by_rider.most_common(3))
one, two, three = pages(W51)
check("❗ ภาพรวม · สรุปงาน · ปิดสัปดาห์ ขึ้นยอดเดียวกัน",
      all(p.get(s, 0) == T for p in (one, two, three) for s in ("Saver Bike", "Standard Bike")), (one, two, three))
pre = close_week.preflight(*W51, today="2026-12-29")
check("❗ การตรวจก่อนปิดสัปดาห์ผ่านครบ", pre["ok"], [c for c in pre["checks"] if not c["ok"]])

filled2, res2 = round_()
check("❗ รันซ้ำ: ไม่มีงานเด้งไปมา", rows() == after and not filled2 and not res2["weeks"], (filled2, res2))

# --- somebody approves by hand past the target, then a trip drops out ---------------------------
job = next(r["job_id"] for r in after.values() if r["date_from"] == W51[0] and r["service_type"] == "Saver Bike"
           and r["status"] == "done")
folder = db.get_job(job)["drive_folder_id"]
waiting = add_many(job, folder, "Saver Bike", 2, "2026-12-15")
_f, res3 = round_()
check("แถวในคิวตรวจไม่ถูกนับ และไม่ดันงานอื่นออก", counts(W51)[0]["2 W Saver"] == T and not res3["weeks"], counts(W51))
with db.engine.begin() as c:
    c.execute(update(db.trips).where(db.trips.c.id.in_(waiting)).values(committed=1))
round_()
check("❗ คนกดอนุมัติจนเกิน 2: รอบถัดไปยกไปวีค 52 เอง",
      counts(W51)[0]["2 W Saver"] == T and counts(W52)[0]["2 W Saver"] == 189, (counts(W51), counts(W52)))

with db.engine.begin() as c:
    gone = [r[0] for r in c.execute(select(db.trips.c.id).select_from(db.trips.join(db.jobs, db.jobs.c.id == db.trips.c.job_id))
                                    .where(db.jobs.c.date_from == W51[0], db.trips.c.committed == 1,
                                           db.trips.c.service_type == "Standard Bike").limit(3))]
    c.execute(update(db.trips).where(db.trips.c.id.in_(gone)).values(status="voided", committed=0))
round_()
check("❗ วีค 51 ขาดทีหลัง 3 งาน: ดึงจากวีค 52 กลับมาเติมจนครบ",
      counts(W51) == ({"2 W Saver": T, "2 W Standard": T}, 0) and counts(W52)[0]["2 W Standard"] == 49,
      (counts(W51), counts(W52)))

# --- a closed week is never touched --------------------------------------------------------------
db.close_week(*W51, by="test")
db.close_week(*W52, by="test")
extra = add_many(hold[W51], hold_dir[W51], "Saver Bike", 1, "2026-12-15")
frozen = rows()
round_()
check("❗ วีคที่ปิดแล้วไม่ถูกแตะ", rows() == frozen)
db.reopen_week(W51[0])
_f, res5 = round_()
check("วีคหน้าปิดแล้ว: ไม่ยัดงานเข้าไป แจ้งเป็นปัญหาแทน", rows() == frozen and len(res5["issues"]) == 1, res5["issues"])

shutil.rmtree(WORK, ignore_errors=True)
print("\nสรุป:", "ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
