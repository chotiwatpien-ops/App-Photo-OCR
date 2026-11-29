# -*- coding: utf-8 -*-
"""The special-event fee goes in the Bonus column (customer, 2026-11-29: no new column).

W48 held 51 rows in the queue for it and approved nine more with it as Turbo: the passenger pays the fee
inside the fare, so the hidden-turbo fill took it for a folded turbo, and the halves check took
the pair for two different trips.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-event-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import db                                                       # noqa: E402
import pipeline                                                 # noqa: E402

db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


job = db.create_job("ทดสอบ", "Trips", "2026-11-23", "2026-11-29", category="4 W Standard")


def read(name, **data):
    tid = db.create_trip(job, name, None, "image/jpeg")
    pipeline.apply_extraction(tid, job, {"kind": "full", "service_type": "Standard Car", **data})
    return db.get_trip(tid)


CAR = dict(net_earnings=81, base_fare=61, passenger_total=106, grab_commission=25)

t = read("1.jpg", event_fee=20, **CAR)
check("ค่าอีเวนท์ลงช่อง Bonus", (t["bonus"], t["turbo"]) == (20, 0), (t["bonus"], t["turbo"]))
check("ยอดลงตัว ผ่านเอง", t["check_status"] == "pass", t["check_status"])
check("โน้ตบอกยอดค่าอีเวนท์", pipeline.event_fee(t) == 20, t["note"])

t = read("2.jpg", event_fee=20, turbo=20, **CAR)
check("ตัวอ่านใส่ค่าอีเวนท์ใน Turbo ซ้ำ: ย้ายไป Bonus ไม่นับสองครั้ง",
      (t["bonus"], t["turbo"]) == (20, 0), (t["bonus"], t["turbo"]))

t = read("3.jpg", event_fee=0, net_earnings=49, base_fare=44, passenger_total=57,
         grab_commission=8, service_type="Standard Bike")
check("ตัวอ่านไม่เห็นค่าอีเวนท์ ส่วนต่างอยู่ในค่าโดยสาร: ไม่เติมเป็น Turbo", not t["turbo"], t["turbo"])
check("แถวนั้นรอคนดู", t["check_status"] != "pass", t["check_status"])
check("โน้ตบอกเหตุผล", "ไม่ใช่ Turbo" in (t["note"] or ""), t["note"])

t = read("4.jpg", net_earnings=105, base_fare=100, passenger_total=125, grab_commission=25)
check("Turbo ที่พับอยู่จริง (ค่าโดยสาร − ค่าบริการ = ค่ารอบ) ยังเติมเหมือนเดิม", t["turbo"] == 5, t["turbo"])

t = read("Album_5+6_฿81.jpg", event_fee=20, **CAR)
check("รูปสองครึ่งที่มีค่าอีเวนท์ ไม่ถูกพักว่าเป็นคนละเที่ยว",
      pipeline.halves_conflict(t) is None, pipeline.halves_conflict(t))
check("รูปสองครึ่งที่มีค่าอีเวนท์ ผ่านเอง", t["check_status"] == "pass", t["check_status"])

wrong = {"file_name": "Album_7+8_฿81.jpg", "note": None, "bonus": 20, **CAR}
check("ส่วนต่างที่ไม่ได้มาจากค่าอีเวนท์ ยังถูกพักว่าเป็นคนละเที่ยว", pipeline.halves_conflict(wrong) is not None)

stored = dict(wrong, note=f"ลงที่หลังอ่าน | {pipeline.EVENT_NOTE.format(20)}")
check("แถวที่เก็บแล้วอ่านค่าอีเวนท์จากโน้ต", pipeline.halves_conflict(stored) is None,
      pipeline.halves_conflict(stored))

sys.exit(0 if ok else 1)
