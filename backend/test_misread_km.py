# -*- coding: utf-8 -*-
"""A misread code beside a guessed distance is still the trip already counted.

W51 (2026-12-31) counted 17 trips twice, 12 of them against delivered weeks. On a scrolled slip the
phone's clock covers the distance, so the reader guesses it, and the rule asked two near codes for
the same distance to 0.01 km. The places are printed in the clear on both pictures. Codes alone
cannot decide it: since W46, over a hundred pairs of different trips have codes two letters apart.

Every code, place and rider here is made up.

    python test_misread_km.py
"""
import os
import random
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-misreadkm-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import insert                                   # noqa: E402

import close_week                                               # noqa: E402
import db                                                       # noqa: E402
import duplicate_report                                         # noqa: E402
import main                                                     # noqa: E402
import same_trip                                                # noqa: E402
import week_audit                                               # noqa: E402
from week_phase3 import week_rows                               # noqa: E402

db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


SLIP = dict(base_fare=45, net_earnings=45, passenger_paid=54, distance_km=5.6, trip_time="13:20",
            pickup_text="ตลาดตัวอย่าง ประตู 2\nซอยสมมติ 18, แขวงทดสอบ", dropoff_text="อาคารสมมุติ ทางเข้าหลัก ถนนทดลอง")
CODE = "A-AXTEST4VJWWD09AV"
MISREAD = "A-AXTEST4VJWD09AV"


def same(a, b):
    return same_trip.kind(dict(SLIP, **a), dict(SLIP, **b)) == same_trip.CODE


# --- the rule
check("❗ รหัสตกหนึ่งตัว ระยะที่อ่านต่างกัน สถานที่ตรง: เที่ยวเดียวกัน",
      same(dict(booking_code=CODE), dict(booking_code=MISREAD, distance_km=0.44, trip_time="12:11")))
check("❗ รหัสเดียวกันที่ขาดท้ายทั้งสองใบ แคปคนละเวลา: เที่ยวเดียวกัน",
      same(dict(booking_code="A-AXTEST4VJ"), dict(booking_code="A-AXTEST4VJ", distance_km=0, trip_time="17:04")))
check("❗ รหัสขาดท้าย เทียบกับรหัสเต็ม ระยะต่างกัน สถานที่ตรง: เที่ยวเดียวกัน",
      same(dict(booking_code="A-AXTEST4VJ"), dict(booking_code=CODE, distance_km=0, trip_time="17:04")))
check("❗ รหัสเพี้ยนสามตัว สถานที่ตรงทั้งสองจุด: เที่ยวเดียวกัน",
      same(dict(booking_code=CODE), dict(booking_code="A-AXTEST4VWD9AV", trip_time="17:04")))
check("ชื่อสถานที่อ่านเพี้ยนสระหรือเครื่องหมาย หรือถูกตัดท้าย ยังนับว่าที่เดียวกัน",
      same(dict(booking_code=CODE), dict(booking_code=MISREAD, distance_km=1.3, pickup_text="ตลาดตัวอย่าง ประตู 2",
                                         dropoff_text="อาคารสมมุติ, ทางเข้าหลัก ถนนทดลอง")))
check("❗ เส้นทางเดิม ค่ารอบเดิม แต่รหัสคนละตัวจริง ระยะต่างกัน: คนละเที่ยว",
      not same(dict(booking_code=CODE), dict(booking_code="A-AXQ7KM2ZGWR5CAV", distance_km=5.7, trip_time="17:04")))
check("❗ รหัสต่างกันสองตัวโดยบังเอิญ คนละสถานที่: คนละเที่ยว",
      not same(dict(booking_code=CODE), dict(booking_code=MISREAD, distance_km=3.1, pickup_text="สนามกีฬาทดสอบ",
                                             dropoff_text="โรงเรียนตัวอย่างวิทยา")))
check("❗ จุดรับเดียวกัน แต่จุดส่งคนละที่: คนละเที่ยว",
      not same(dict(booking_code=CODE), dict(booking_code=MISREAD, distance_km=3.1, dropoff_text="โรงเรียนตัวอย่างวิทยา")))
check("ค่ารอบต่างกัน: คนละเที่ยว",
      not same(dict(booking_code=CODE), dict(booking_code=MISREAD, distance_km=3.1, base_fare=52)))
check("อ่านสถานที่ไม่ได้: ระยะต่างกันก็ไม่เดา",
      not same(dict(booking_code=CODE, pickup_text=None, dropoff_text=None),
               dict(booking_code=MISREAD, distance_km=3.1, pickup_text=None, dropoff_text=None)))

# --- the round and the buttons
OLD, W, NEXT = ("2026-12-07", "2026-12-13"), ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27")


def job(rider, week):
    return db.create_job(rider, "Trips", *week, category="2 W Standard")


n = 0


def trip(j, code, day, **kw):
    global n
    n += 1
    row = dict(SLIP, job_id=j, file_name=f"{n}.jpg", booking_code=code, status="done", committed=0,
               check_status="pass", trip_date=day, kind="full", service_type="Standard Bike", customer_image=f"{n}.jpg")
    row.update(kw)
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(**row)).inserted_primary_key[0]


def waits(tid):
    r = db.get_trip(tid)
    return r["status"] == "done" and not r["committed"] and same_trip.SUSPECT in (r["note"] or "") and r["duplicate_of"]


a, b, before = job("ก ทดสอบ Win", W), job("ข ทดสอบ Win", W), job("ก ทดสอบ Win", OLD)
counted = trip(a, CODE, "2026-12-15", committed=1)
again = trip(b, MISREAD, "2026-12-16", distance_km=0.44, trip_time="12:11")
db.auto_approve_job(b)
check("❗ ซ้ำในวีคเดียวกัน: รอบอ่านไม่อนุมัติเอง ค้างในคิวตรวจพร้อมชี้คู่ซ้ำ", waits(again) == counted, db.get_trip(again))
check("แถวนั้นอยู่ในคิวตรวจให้คนดู", again in {r["id"] for r in db.review_queue()})
main.approve_passing()
check("❗ ปุ่มอนุมัติทุกแถวที่ตัวเลขผ่าน ก็ไม่นับแถวนี้", not db.get_trip(again)["committed"])
db.auto_approve_job(b)
check("รอบถัดไปยังรอคน ไม่ตัดทิ้งเองและไม่อนุมัติเอง", waits(again) == counted)

two = [trip(b, c, "2026-12-16", base_fare=71, net_earnings=71, distance_km=km)
       for c, km in (("A-AXPAIR7KJWWQ2RAV", 4.1), ("A-AXPAIR7KJWWQ2AV", 9.9))]
db.auto_approve_job(b)
check("❗ สองรูปของเที่ยวเดียวมาในรอบเดียวกัน: นับใบแรก ใบที่สองรอคน",
      db.get_trip(two[0])["committed"] == 1 and waits(two[1]) == two[0])

delivered = trip(before, "A-AXOLDW8MGWNP3AV", "2026-12-08", base_fare=63, net_earnings=63, distance_km=8.4, committed=1)
repeat = trip(b, "A-AXOLDW8MGNP3AV", "2026-12-16", base_fare=63, net_earnings=63, distance_km=6.4, trip_time="20:01")
db.auto_approve_job(b)
check("❗ ซ้ำกับวีคก่อน: รอบอ่านไม่อนุมัติเอง ค้างในคิวตรวจพร้อมชี้คู่ซ้ำ", waits(repeat) == delivered, db.get_trip(repeat))

commute = trip(b, "A-AXQ7KM2ZGWR5CAV", "2026-12-16", distance_km=5.7, trip_time="17:04")
db.auto_approve_job(b)
check("❗ วิ่งเส้นทางเดิมซ้ำ รหัสต่างกันจริง: อนุมัติตามปกติ", db.get_trip(commute)["committed"] == 1, db.get_trip(commute)["note"])

# --- a week that already counts such a pair can still be closed
late = trip(b, "A-AXTEST4VJWWD9AV", "2026-12-17", distance_km=2.2, trip_time="18:00", committed=1)
found = week_audit.audit(week_rows(*W))
block = {r["id"] for s in close_week.BLOCKING for g in found.get(s, []) for r in (g if isinstance(g, list) else [g])}
warned = [s for s, v in found.items() if s not in close_week.BLOCKING
          and any(isinstance(g, list) and {counted, late} <= {r["id"] for r in g} for g in v)]
check("❗ คู่ที่อนุมัติไปแล้วและระยะไม่ตรง: ขึ้นเป็นคำเตือน ไม่ขวางการปิดสัปดาห์", warned and not {counted, late} & block, (warned, block))
_, twice, suspect = duplicate_report.counted_twice(*W)
check("หน้างานซ้ำให้คนเปิดรูปดูคู่นี้ ไม่ขึ้นว่าห้ามส่งไฟล์", twice == [] and [counted, late] in suspect, (twice, suspect))
sure = trip(b, "A-AXTEST4VJWWD0AV", "2026-12-17", committed=1)
found = week_audit.audit(week_rows(*W))
check("คู่ที่ระยะตรงกันด้วย ยังขวางการปิดสัปดาห์เหมือนเดิม",
      any({counted, sure} <= {r["id"] for r in g} for g in found["งานซ้ำ-เลขจองอ่านเพี้ยน"]))

# --- a whole week against the weeks before it, on Render's one slow core
rng = random.Random(51)
PLACES = ["".join(rng.choice("กขคงจชซดตถทนบปผพมยรลวสหอ") for _ in range(14)) for _ in range(3000)]


def random_rows(count, start):
    return [{"id": start + i, "booking_code": "A-AX" + "".join(rng.choice("ABCDEFGHJKMNPRSTUVWXYZ0123456789") for _ in range(12)),
             "base_fare": rng.choice(range(20, 90)), "distance_km": round(rng.uniform(0.5, 20), 2), "trip_time": None,
             "pickup_text": rng.choice(PLACES), "dropoff_text": rng.choice(PLACES)} for i in range(count)]


many = random_rows(40000, 1)
week = [dict(t, id=90000 + i, booking_code=t["booking_code"][:-3] + t["booking_code"][-2:], distance_km=0.1)
        for i, t in enumerate(rng.sample(many, 400))] + random_rows(4000, 100000)
t0 = time.perf_counter()
hit = db.match_counted(week, many)
took = time.perf_counter() - t0
check("งานซ้ำทั้ง 400 ใบในวีคใหญ่ถูกพบครบ ไม่มีใบอื่นติดมา", set(hit) == {90000 + i for i in range(400)}, len(hit))
check(f"เทียบทั้งวีคกับงานเก่า 40,000 แถว ใช้ {took:.1f} วินาที (ไม่เกิน 20)", took < 20)

print("\nสรุป:", "ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
