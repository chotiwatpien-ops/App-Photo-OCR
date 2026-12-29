# -*- coding: utf-8 -*-
"""A slip a broken move left behind goes to the folder of the job its row belongs to, in a later round."""
import hashlib
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-picture-home-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert, select                            # noqa: E402

import config                                                    # noqa: E402
import db                                                        # noqa: E402
import file_after_read as far                                    # noqa: E402
import free_dup_seats                                            # noqa: E402
import settle_weeks                                              # noqa: E402
from memory_drive import MemoryDrive                             # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
free_dup_seats.STALE_DAYS = 10 ** 5
W51, W52 = ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27")
FOLDER = {W51: "Week 14-20 Dec", W52: "Week 21-27 Dec"}
SAVER = "2 W Saver"
A, B = "ไรเดอร์ก Win", "ไรเดอร์ข Win"
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


class Drive(MemoryDrive):
    """refuse: how many of the next moves fail. moves: every move that went through."""
    refuse, moves = 0, 0

    def move_file(self, fid, dest):
        if self.refuse:
            self.refuse -= 1
            raise RuntimeError("Drive ไม่ตอบ")
        self.moves += 1
        super().move_file(fid, dest)


n = 0


def world(target=100):
    config.WEEKLY_TARGET_PER_GROUP = target
    with db.engine.begin() as c:
        for t in reversed(db.meta.sorted_tables):
            c.execute(t.delete())
    d = Drive()
    d.week = {w: d.ensure_folder("inbox", name) for w, name in FOLDER.items()}
    config.DRIVE_EXPORTS_FOLDER_ID = d.ensure_folder("exports", "Export Pic")
    db.name_pool_load([(x.rsplit(" ", 1)[0], "2W", "Win") for x in (A, B)])
    d.hold = {}
    for w in FOLDER:
        folder = d.ensure_folder(d.week[w], far.HOLDING_DIR)
        d.hold[w] = (db.create_job(far.HOLDING_RIDER, "Trips", *w, drive_folder_id=folder), folder)
    return d


def rider(d, week, name):
    folder = d.ensure_folder(d.ensure_folder(d.week[week], SAVER), f"01 {name}")
    return db.create_job(name, "Trips", *week, category=SAVER, drive_folder_id=folder), folder


def add(d, place, week, many=1, committed=1, status="done"):
    global n
    job, folder = place
    ids = []
    for _ in range(many):
        n += 1
        with db.engine.begin() as c:
            ids.append(c.execute(insert(db.trips).values(
                job_id=job, file_name=f"{n}.jpg", kind="full", status=status, committed=committed,
                service_type="Saver Bike", base_fare=100 + n, net_earnings=100 + n, passenger_paid=120 + n,
                check_status="pass", trip_date=week[0], trip_time=f"{n % 24:02d}:00",
                booking_code=hashlib.sha1(str(n).encode()).hexdigest()[:14].upper())).inserted_primary_key[0])
            c.execute(insert(db.ingested_files).values(
                drive_id=d.upload_file(folder, f"{n}.jpg", b"", ""), name=f"{n}.jpg", job_id=job,
                trip_id=ids[-1], ingested_at="2026-12-29"))
    return ids


def rows():
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        return {r["id"]: dict(r) for r in c.execute(
            select(t.id, t.status, j.date_from, j.driver_name, j.drive_folder_id, db.ingested_files.c.drive_id)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id)
                         .join(db.ingested_files, db.ingested_files.c.trip_id == t.id))).mappings()}


def away(d):
    return [i for i, r in rows().items() if d.files[r["drive_id"]][0] != r["drive_folder_id"]]


def settle(d):
    return settle_weeks.settle(d, "inbox", lambda js: [db.auto_approve_job(j) for j in js], log=lambda *_: None)


def picture(trip):
    return rows()[trip]["drive_id"]


d = world()
add(d, d.hold[W51], W51, 3, committed=0)
d.refuse = 2
settle(d)
settle(d)
check("❗ Drive ไม่ยอมย้ายรูปตอนลงงานให้ไรเดอร์: รอบถัดไปรูปไปอยู่กับงาน", not away(d) and len(rows()) == 3, away(d))
check("งานเป็นของไรเดอร์แล้ว ไม่ได้ค้างในกองพัก", all(r["driver_name"] in (A, B) for r in rows().values()))
d.moves = 0
settle(d)
check("❗ รันซ้ำ: ไม่ย้ายรูปไหนอีก", d.moves == 0, d.moves)

d = world(2)
add(d, rider(d, W51, A), W51, 2)
add(d, d.hold[W51], W51, 2, committed=0)
d.refuse = 4            # the way into W52's waiting room, then the way to its rider
settle(d)
settle(d)
check("❗ Drive ไม่ยอมย้ายรูปที่รอไปวีคหน้า: รอบถัดไปตามไปถูกวีค", not away(d)
      and sum(r["date_from"] == W52[0] for r in rows().values()) == 2, away(d))

d = world()
a51, b51, a52 = rider(d, W51, A), rider(d, W51, B), rider(d, W52, A)
mine, other = add(d, a51, W51), add(d, b51, W51)
d.files[picture(mine[0])] = (a52[1], "x.jpg", b"")
d.files[picture(other[0])] = (a51[1], "y.jpg", b"")
res = settle(d)
check("❗ รูปค้างในวีคหน้า หรือในโฟลเดอร์ไรเดอร์คนอื่น: กลับมาอยู่กับงาน", not away(d), away(d))
check("ไฟล์ Excel ไม่ต้องทำใหม่ เพราะงานไม่ได้ขยับ", not res["weeks"], res["weeks"])

d = world()
a51 = rider(d, W51, A)
back, dead = add(d, a51, W51), add(d, a51, W51, status="duplicate", committed=0)
parked = d.ensure_folder(d.ensure_folder(d.week[W51], free_dup_seats.HOLD_DIR), A)
for i in back + dead:
    d.files[picture(i)] = (parked, f"{i}.jpg", b"")
settle(d)
check("❗ งานที่กู้คืนแล้วแต่รูปยังอยู่ใน _ซ้ำ: รูปกลับมา ส่วนรูปของงานซ้ำอยู่ที่เดิม", away(d) == dead, away(d))

d = world()
a51 = rider(d, W51, A)
trips = add(d, a51, W51, 2)
day = d.ensure_folder(a51[1], "14 Dec")
own = d.ensure_folder("inbox", "เก็บเอง")
for i, folder in zip(trips, (day, own)):
    d.files[picture(i)] = (folder, f"{i}.jpg", b"")
settle(d)
check("รูปในโฟลเดอร์ย่อยของไรเดอร์เอง หรือที่คนย้ายไปนอกระบบ ไม่ถูกแตะ",
      [d.files[picture(i)][0] for i in trips] == [day, own])

d = world()
a51, a52 = rider(d, W51, A), rider(d, W52, A)
shut, live = add(d, a51, W51)[0], add(d, a52, W52)[0]
d.files[picture(shut)] = (a52[1], "x.jpg", b"")
d.files[picture(live)] = (a51[1], "y.jpg", b"")
db.close_week(*W51, by="test")
settle(d)
check("❗ สัปดาห์ที่ปิดแล้ว ไม่ย้ายรูปเข้าและไม่ย้ายออก", len(away(d)) == 2, away(d))

d = world(1000)
a51, b51 = rider(d, W51, A), rider(d, W51, B)
many = add(d, a51, W51, 151)
config.EXPECTED_TRIPS_PER_WEEK = 200
for i in many:
    d.files[picture(i)] = (b51[1], f"{i}.jpg", b"")
res = settle(d)
check("รูปผิดที่เยอะผิดปกติ: ไม่ย้ายเอง ขึ้นในหน้าเว็บให้คนดู",
      len(away(d)) == 151 and any(k == "pictures-home" for k, _t, _m in res["issues"]), res["issues"])

print("\n" + ("ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗"))
sys.exit(0 if ok else 1)
