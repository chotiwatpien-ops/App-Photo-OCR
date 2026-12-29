# -*- coding: utf-8 -*-
"""The overview tab: progress by Service Type, what to do next, when the next reading round is."""
import os
import sys
import tempfile
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-overview-")
os.environ.pop("DATABASE_URL", None)
os.environ["WEEKLY_TARGET_PER_GROUP"] = "5"
sys.path.insert(0, "backend")

from sqlalchemy import insert                                   # noqa: E402

import config                                                   # noqa: E402
import db                                                       # noqa: E402
import overview                                                 # noqa: E402

db.init_db()
ok = True


def check(name, cond):
    global ok
    print(("✅" if cond else "✗"), name)
    ok = ok and cond


W = ("2026-09-28", "2026-10-04")
saver = db.create_job("ธีรพล Win", "Trips", *W, category="2 W Saver")
std = db.create_job("กิตติ Win", "Trips", *W, category="2 W Standard")
car = db.create_job("สมหมาย Taxi", "Trips", *W, category="4 W Standard")
hold = db.create_job(db.HOLDING_RIDER, "Trips", *W)


def add(job, **kw):
    with db.engine.begin() as c:
        c.execute(insert(db.trips).values(job_id=job, file_name="x.jpg", **kw))


for _ in range(5):
    add(saver, status="done", committed=1, service_type="Saver Bike", trip_date="2026-09-29", check_status="pass")
add(saver, status="done", committed=1, service_type="Standard Bike", trip_date="2026-09-29")     # chip says Standard
add(std, status="done", committed=0, service_type="Standard Bike", trip_date="2026-09-30", check_status="fail")
add(std, status="done", committed=0, service_type="Standard Bike", trip_date=None, check_status="pass")
add(std, status="pending", committed=0)                                                          # by its folder
add(car, status="done", committed=0, service_type="Standard | Women driver", trip_date="2026-09-30", check_status="pass")
add(car, status="duplicate", committed=0, service_type="Standard Car")
add(hold, status="done", committed=0, service_type="Standard Car", trip_date="2026-10-01")       # waiting to be filed
add(hold, status="pending", committed=0)                                                         # in the pool, no group yet
add(car, status="error", committed=0)

ov = overview.build(*W, now=datetime(2026, 10, 2, 14, 0))
g = {x["service"]: x for x in ov["groups"]}
check("นับตาม Service Type ไม่ใช่โฟลเดอร์: ชิป Standard ในโฟลเดอร์ Saver ไปอยู่ Standard Bike",
      g["Saver Bike"]["filed"] == 5 and g["Standard Bike"]["filed"] == 1)
check("แถวรอตรวจนับเป็น 'รอตรวจ'", g["Standard Bike"]["review"] == 2)
check("รูปที่ยังไม่อ่านนับตามกลุ่มของโฟลเดอร์", g["Standard Bike"]["reading"] == 1)
check("'Standard | Women driver' เป็นรถยนต์", g["Standard Car"]["review"] == 1)
check("❗ งานที่อ่านแล้วไม่ขึ้นว่า 'รออ่าน' (เฟียส 2026-12-29)",
      g["Standard Car"]["staged"] == 1 and g["Standard Car"]["reading"] == 0)
check("❗ นับเข้าเป้าเฉพาะที่อนุมัติแล้ว: งานรอลงไฟล์ รอตรวจ และงานซ้ำไม่นับ", g["Standard Car"]["filed"] == 0)
check("ขาดเท่าไหร่ต่อ Service Type นับจากงานที่อนุมัติแล้ว",
      g["Standard Bike"]["short"] == 4 and g["Standard Car"]["short"] == 5 and g["Saver Bike"]["short"] == 0)
check("ขอรูปเพิ่มเท่าที่ขาดจริง หักงานที่กำลังเข้ามา", g["Standard Bike"]["ask"] == 3 and g["Standard Car"]["ask"] == 4)
check("รูปในกองที่ยังไม่รู้กลุ่มนับรวมในรออ่านทั้งหมด", ov["reading"]["total"] == 2)
check("รูปอ่านไม่สำเร็จนับแยก", ov["errors"] == 1)

r = ov["review"]
check("เหตุผลในคิว: ตัวเลข 1 · ไม่มีวันที่ 1 · ผ่านรอกด 1", (r["money"], r["date"], r["ready"], r["total"]) == (1, 1, 1, 3))
kinds = [t["kind"] for t in ov["todos"]]
check("❗ สิ่งที่ต้องทำเรียง: ตรวจคิว → ขอรูปเพิ่ม → รอผลอ่าน → รอลงไฟล์ → รูปอ่านไม่ได้",
      kinds == ["review", "short", "reading", "staged", "errors"])
check("ข้อความขอรูปบอกจำนวนต่อ Service Type", "Standard Bike 3" in ov["todos"][1]["title"] and "Standard Car 4" in ov["todos"][1]["title"])
rr = {x["name"]: x for x in ov["riders"]}
check("ไรเดอร์ที่ยังรับได้: เฉพาะคนที่รถตรงกับกลุ่มที่ขาด", set(rr) == {"กิตติ Win", "ธีรพล Win", "สมหมาย Taxi"})
check("❗ โควตา 21 ต่อคนรวม Saver กับ Standard: คนในโฟลเดอร์ Saver รับงาน Standard Bike ที่ขาดได้ด้วย",
      rr["ธีรพล Win"]["service"] == "Standard Bike" and rr["ธีรพล Win"]["room"] == 15)
check("รับได้อีก = 21 − ที่มี (แถวซ้ำไม่นับ)",
      {k: x["room"] for k, x in rr.items()} == {"กิตติ Win": 18, "ธีรพล Win": 15, "สมหมาย Taxi": 19})

r46 = [{"driver_name": "จิณณวัตร Win", "status": "done", "category": "2 W Saver"}] + \
      [{"driver_name": "จิณณวัตร Win", "status": "done", "category": "2 W Standard"}] * 20 + \
      [{"driver_name": "สาธร Home", "status": "done", "category": "2 W Saver"}] * 5 + \
      [{"driver_name": "เพ็ชร์ Taxi", "status": "done", "category": "4 W Standard"}] * 10
got = {x["name"]: (x["have"], x["room"]) for x in overview.riders_with_room(r46, {"Saver Bike"})}
check("❗ W46: Saver 1 + Standard 20 = เต็ม 21 แล้ว ไม่ขึ้นว่า 'รับได้อีก 20'", "จิณณวัตร Win" not in got)
check("คนที่ยังไม่ครบขึ้นด้วยยอดรวมจริง และคนรถยนต์ไม่ขึ้นเมื่อขาดแค่งานมอเตอร์ไซค์",
      got == {"สาธร Home": (5, 16)})
both = overview.riders_with_room(r46[-15:-10], {"Saver Bike", "Standard Bike"})
check("กลุ่มมอเตอร์ไซค์ขาดทั้งสองกลุ่ม: คนเดียวขึ้นแถวเดียว", len(both) == 1
      and both[0]["service"] == "Saver Bike · Standard Bike")

roster = [("2W", "สาธร Home"), ("2W", "ใหม่ Win"), ("4W", "ใหม่ Taxi"), ("2W", "จิณณวัตร WIN")]
w47 = overview.riders_with_room(r46, {"Saver Bike"}, roster)
check("❗ W47 วันแรก: คนในรายชื่อที่ยังไม่มีงานนับด้วย (เดิมขึ้นแค่ 1 คน ทั้งที่รอบนั้นเปิดคนใหม่ 5 คน)",
      [(x["name"], x["have"], x["room"]) for x in w47] == [("สาธร Home", 5, 16), ("ใหม่ Win", 0, 21)])
check("คนในรายชื่อที่มีงานแล้วไม่ขึ้นซ้ำเป็นคนใหม่ ถึงพิมพ์ตัวใหญ่เล็กต่างกัน และคนรถยนต์ไม่ขึ้นตอนขาดแค่มอเตอร์ไซค์",
      not any(x["name"] in ("จิณณวัตร WIN", "ใหม่ Taxi") for x in w47))

n = overview.next_round
check("ตารางถามทุกชั่วโมงที่ xx:23", n(datetime(2026, 10, 2, 14, 0)) == datetime(2026, 10, 2, 14, 23))
check("รอบที่เพิ่งจบไม่ถึง 2.5 ชม. ทำให้ช่องก่อนหน้านั้นถูกข้าม",
      n(datetime(2026, 10, 2, 14, 0), datetime(2026, 10, 2, 14, 30)) == datetime(2026, 10, 2, 17, 23))
check("มีผลอ่านรอเก็บเกิน 45 นาที: รอบถัดไปมาเร็วกว่า 2.5 ชม.",
      n(datetime(2026, 10, 2, 14, 40), datetime(2026, 10, 2, 14, 30),
        {"created_at": "2026-10-02T14:20:00"}) == datetime(2026, 10, 2, 15, 23))

with db.engine.begin() as c:
    c.execute(db.trips.delete())
empty = overview.build(*W, now=datetime(2026, 10, 2, 14, 0))
check("สัปดาห์ว่างก็มีสิ่งที่ต้องทำ (ขอรูปทุกกลุ่ม) ไม่พัง", empty["todos"][0]["kind"] == "short")

import main                                                     # noqa: E402
from fastapi.testclient import TestClient                       # noqa: E402

config.APP_PASSWORD = ""
res = TestClient(main.app).get(f"/api/overview?week={W[0]}")
check("endpoint ตอบได้", res.status_code == 200 and res.json()["week"] == W[0] and len(res.json()["groups"]) == 3)

print("\nผ่านทั้งหมด" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
