# -*- coding: utf-8 -*-
"""The weekly summary page (สรุปงาน, Fiat 2026-12-16): what each Admin sent this week, where it went,
and what the week's file holds by Service Type.

Built on the album report. A file row is counted under the Admin of the album it came from, so an
album placed in an earlier week still shows who it belongs to, and the three Service Types add up
to the rows the customer's file holds.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-weekly-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")
sys.modules["numpy"] = None                     # the web app runs without the OCR stack

from sqlalchemy import insert                                   # noqa: E402

import accounting                                               # noqa: E402
import db                                                       # noqa: E402
import main                                                     # noqa: E402
from week_phase3 import week_rows                               # noqa: E402

db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


for name, want in (("2W Parichart กล้าStd37 7Dec", "Parichat"), ("2W ParichartบูมSV 158 งาน", "Parichat"),
                   ("4W Phase3 26Jobs 9Dec", accounting.NO_ADMIN), ("4W Phase3 P'Bear41 9Dec", "P'Bear"),
                   ("4W Phase3 p.bear87 14Dec", "P'Bear"), ("2W Phase3 TaeStd6 11Dec", "Tae"),
                   ("2W TaeSave 48งาน 26Nov", "TaeSave"), ("2W Kanchana หนุ่มstd 78 งาน", "Kanchana"),
                   ("4W Phase3 ลุงวี57 9Dec", "ลุงวี"), ("4W Boom+Palm 84 7Dec", "Boom"), ("4W Meen2 136 งาน", "Meen"),
                   # Fiat 2026-12-16: one Admin each, however the album spells it
                   ("2W Winnn ขาว 720 งาน", "Win"), ("2W Wiinn ดำ 303 งาน", "Win"), ("2W Winn 200 งาน", "Win"),
                   ("4W Phase3 Win94 12Dec", "Win"), ("4W Win 79 งาน", "Win"), ("2W-Win Kanchanasave", "Kanchanasave"),
                   ("2W Parichartt เลิศ 89 งาน", "Parichat"), ("4W Phase3 Plam117 21Dec", "Palm"),
                   ("4W Plamm 45 งาน", "Palm"), ("4W Phase3 ปาล์ม51 14Dec", "Palm"), ("4W Phase3 Palm39 18Dec", "Palm"),
                   ("4W PloyPeeranut48 19Dec", "PloyPeeranut"), ("4W VEE  2 Dec", "Vee"), ("4W Phase3 Vee28 9Dec", "Vee")):
    check(f"Admin ของ {name!r} = {want}", accounting.admin_of(name) == want, accounting.admin_of(name))

PREV, W, NEXT = ("2026-11-30", "2026-12-06"), ("2026-12-07", "2026-12-13"), ("2026-12-14", "2026-12-20")
bike = db.create_job("สมชาย Win", "Trips", *W, category="2 W Standard")
saver = db.create_job("สมศรี Home", "Trips", *W, category="2 W Saver")
car = db.create_job("ดาว Taxi", "Trips", *W, category="4 W Standard")
later = db.create_job("สมชาย Win", "Trips", *NEXT, category="2 W Standard")
old = db.create_job("เก่า Home", "Trips", *PREV, category="2 W Saver")
n = 0


def trip(job, album, **kw):
    global n
    n += 1
    with db.engine.begin() as c:
        c.execute(insert(db.trips).values(job_id=job, file_name=f"{album}_{1000 + 2 * n}+{1001 + 2 * n}_฿30.jpg",
                                          source_album=album, **{"status": "done", "committed": 1, **kw}))


A, B, C, D, E = ("2W Parichart กล้าStd9 8Dec", "2W ParichartบูมSV 2 งาน", "4W Phase3 26Jobs 9Dec",
                 "4W Phase3 P'Bear1 9Dec", "4W Phase3 p.bear1 12Dec")
OLD, R = "2W เบิร์ด 218 งาน", "4W Phase3 ลุงวี6 lotซ้ำ 12Dec"
for _ in range(3):
    trip(bike, A, service_type="Standard Bike")
trip(later, A, service_type="Standard Bike")                       # the week was full: sent on
trip(bike, A, status="duplicate", committed=0, booking_code="A-DUP")
trip(bike, A, status="voided", committed=0)
trip(bike, A, committed=0, service_type="Standard Bike")         # waiting for a person
trip(saver, B, service_type="Saver Bike")
trip(saver, B, service_type="Saver Bike")
trip(car, C, service_type="Standard Car")
trip(car, C, service_type="Saver Car")                            # Saver Car counts as Standard Car
trip(car, D, service_type="Standard Car")
trip(car, E, service_type="Standard Car")
trip(old, OLD, service_type="Saver Bike")                         # the album came in last week
trip(saver, OLD, service_type="Saver Bike")
trip(saver, OLD, service_type="Saver Bike")
for _ in range(4):
    trip(car, R, status="duplicate", committed=0, booking_code="A-AGAIN")
trip(car, R, status="voided", committed=0)
db.record_pool_run("move", "Week 7-13 Dec", {}, "", {"started_at": "2026-12-10 00:00:00", "albums": [
    {"week": "Week 7-13 Dec", "album": A, "leftovers": [{"file": "a_0.jpg"}, {"file": "b_0.jpg"}, {"file": "c_0.jpg", "whole": True}]},
    {"week": "Week 7-13 Dec", "album": R, "leftovers": [{"file": "r_0.jpg"}, {"file": "s_0.jpg"}]}]})

rep = accounting.weekly(accounting.build(*W))
rows = {(g["wheel"], r["admin"]): r for g in rep["groups"] for r in g["rows"]}
p = rows.get(("2W", "Parichat"), {})
check("Admin เดียวกันที่ตั้งชื่ออัลบั้มสองแบบ รวมเป็นแถวเดียว", [a["album"] for a in p.get("albums", [])] == [A, B], p.get("albums"))
check("งานที่ส่งมา ใช้ได้ ลงสัปดาห์นี้ ยกไปสัปดาห์หน้า",
      (p.get("sent"), p.get("usable"), p.get("here"), p.get("later")) == (11, 6, 5, 1), p)
check("ซ้ำ · ใช้ไม่ได้ · รอดำเนินการ แยกกัน", (p.get("dup"), p.get("unusable"), p.get("waiting")) == (1, 1, 1), p)
check("จับคู่/อ่านไม่ได้นับเป็นงาน และบอกจำนวนรูป", (p.get("lone"), p.get("lone_pictures")) == (2, 3), p)
check("ไฟล์แยกชนิดรถ", p.get("file") == {"Saver Bike": 2, "Standard Bike": 3, "Standard Car": 0}, p.get("file"))
bird = rows.get(("2W", "เบิร์ด"), {})
check("อัลบั้มสัปดาห์ก่อน: ลงไฟล์สัปดาห์นี้ใต้ชื่อ Admin ของมัน ไม่นับเป็นงานที่ส่งมา",
      (bird.get("sent"), bird.get("earlier"), bird.get("total"), bird.get("file", {}).get("Saver Bike")) == (0, 2, 2, 2), bird)
check("อัลบั้ม Jobs ไม่มีชื่อ Admin · Saver Car นับเป็น Standard Car",
      rows.get(("4W", accounting.NO_ADMIN), {}).get("file", {}).get("Standard Car") == 2, rows.get(("4W", accounting.NO_ADMIN)))
check("P'Bear สองแบบการสะกดเป็นคนเดียว", rows.get(("4W", "P'Bear"), {}).get("total") == 2, sorted(rows))
uncle = rows.get(("4W", "ลุงวี"), {})
check("อัลบั้มที่ส่งซ้ำ: รูปที่จับคู่ไม่ได้นับเป็นซ้ำ ไม่ใช่งานที่ต้องตาม",
      (uncle.get("dup"), uncle.get("lone"), uncle.get("unusable")) == (5, 0, 1), uncle)
check("ทั้งไฟล์ตรงกับแถวที่ส่งลูกค้า", rep["total"]["total"] == len(week_rows(*W))
      and sum(rep["services"].values()) == len(week_rows(*W)), (rep["total"]["total"], rep["services"], len(week_rows(*W))))
check("ชนิดรถรวม", rep["services"] == {"Saver Bike": 4, "Standard Bike": 3, "Standard Car": 4}, rep["services"])
check("สองล้อก่อน แล้วสี่ล้อ", [g["wheel"] for g in rep["groups"]] == ["2W", "4W"], [g["wheel"] for g in rep["groups"]])
check("ยอดรวมกลุ่ม = ผลรวมแถว", all(g["total"]["sent"] == sum(r["sent"] for r in g["rows"]) for g in rep["groups"]))
check("เป้าต่อชนิดรถมากับรายงาน", rep["target"] == main.config.WEEKLY_TARGET_PER_GROUP)

api = main.weekly_report(week=W[0])
check("หน้าเว็บได้ข้อมูลเดียวกัน พร้อมรายการสัปดาห์ให้เลือก",
      api["total"] == rep["total"] and any(w["date_from"] == W[0] for w in api["weeks"]), api.get("weeks"))

check("❗ รูปค้างที่ข้อมูลครบทั้งเที่ยว ขึ้นเตือนพร้อมชื่ออัลบั้มและจำนวนรูป",
      api.get("whole_left") == [{"album": A, "pictures": 1}], api.get("whole_left"))

sys.exit(0 if ok else 1)
