# -*- coding: utf-8 -*-
"""A trip already counted in another week is not counted again (Fiat 2026-12-14).

From 2026-09-14 a slip counted in an earlier week was work again. W50 then approved 178 trips the
customer had already been sent: two whole albums uploaded again and slips mixed into five others.
The round now parks such a repeat by itself, as it does one inside the week, and a person can
still put it back.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-elsewhere-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import db                                                       # noqa: E402
import duplicate_report                                         # noqa: E402
import settle_doubles                                           # noqa: E402
import week_audit                                               # noqa: E402
from week_phase3 import week_rows                               # noqa: E402

db.init_db()
W49, W50, W51 = ("2026-11-30", "2026-12-06"), ("2026-12-07", "2026-12-13"), ("2026-12-14", "2026-12-20")
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def trip(job, n, code=None, approve=False, **over):
    tid = db.create_trip(job, f"ก_{n}_{job}.jpg", None, "image/jpeg", source_album=f"4W {job}")
    db.update_trip(tid, {"status": "done", "check_status": "pass", "kind": "full", "service_type": "Standard Car",
                         "booking_code": code or f"A-A5TRIP{n:04d}ZZAV", "base_fare": 100 + n,
                         "net_earnings": 100 + n, "distance_km": 5 + n / 10, "trip_time": f"18:{n % 60:02d}",
                         "pickup_text": f"จุดรับ {n}", "dropoff_text": f"จุดส่ง {n}",
                         "passenger_paid": 150 + n, "trip_date": db.get_job(job)["date_from"], **over})
    if approve:
        assert db.approve_trip(tid).get("ok")
    return tid


def job(name, week):
    return db.create_job(name, "Trips", *week, category="4 W Standard")


def st(tid):
    r = db.get_trip(tid)
    return r["status"], r["committed"]


old = job("สมชาย", W49)
first = {n: trip(old, n, approve=True) for n in range(1, 30)}

# --- the round ------------------------------------------------------------------------------------
a = job("สมหญิง", W50)
again, new = trip(a, 1), trip(a, 500)
failing = trip(a, 2, check_status="fail")
cut = trip(a, 3, code="A-A5TRIP0003...")
misread = trip(a, 4, code="A-A5TR1P0OO4ZZAV")
money = trip(a, 5, net_earnings=999, base_fare=999)
commute = trip(a, 6, code="A-B7OTHER006QQAV", trip_time="07:15")
res = db.auto_approve_job(a)
check("นับแล้วในสัปดาห์อื่น: พักเป็นงานซ้ำเอง", st(again) == ("duplicate", 0), st(again))
check("ชี้ไปที่งานที่นับแล้ว และบอกสัปดาห์", db.get_trip(again)["duplicate_of"] == first[1]
      and W49[0] in db.get_trip(again)["note"], db.get_trip(again)["note"])
check("ตัวเลขไม่ผ่านก็ไม่ต้องรอคน ถ้างานนั้นนับแล้ว", st(failing) == ("duplicate", 0), st(failing))
check("งานใหม่อนุมัติตามปกติ", st(new) == ("done", 1), st(new))
check("เลขจองถูกตัดหรืออ่านเพี้ยน: รอคนดู ไม่อนุมัติ ไม่พักเอง",
      [st(cut), st(misread)] == [("done", 0)] * 2 and db.SUSPECT in db.get_trip(misread)["note"], (st(cut), st(misread)))
check("เลขจองเดียวกันแต่ยอดไม่ตรง: รอคนดู", st(money) == ("done", 0) and db.get_trip(money)["duplicate_of"] == first[5], st(money))
check("เส้นทางและราคาเดิม คนละเลขจอง: เป็นงานใหม่", st(commute) == ("done", 1), st(commute))
before = db.get_trip(misread)["note"]
db.auto_approve_job(a)
check("รอบถัดไปไม่เขียนโน้ตซ้ำ", db.get_trip(misread)["note"] == before)

# --- a person corrects a code in the queue and presses "approve all that pass" ------------------------
import main                                                     # noqa: E402
typo = trip(a, 8, code="A-ZZMISREAD08QQAV", distance_km=99)
db.update_trip(typo, {"booking_code": db.get_trip(first[8])["booking_code"]})
main.approve_passing()
check("ปุ่มอนุมัติทุกแถวไม่อนุมัติงานที่นับแล้วในสัปดาห์อื่น", st(typo) == ("duplicate", 0), st(typo))
late_copy, early_copy = trip(job("สมคิด", W51), 9001), trip(old, 9001)
codeless = [trip(a, n, booking_code=None) for n in (700, 701)]
main.approve_passing()
check("สลิปใบเดียวรอคิวอยู่สองสัปดาห์: ปุ่มนับเฉพาะสัปดาห์แรก",
      (st(early_copy), st(late_copy)) == (("done", 1), ("done", 0)), (st(early_copy), st(late_copy)))
check("งานที่ไม่มีเลขจองไม่ถูกมองว่าเป็นใบเดียวกัน", [st(t) for t in codeless] == [("done", 1)] * 2)

# --- it shows in the duplicates tab, and a person can put it back ------------------------------------
cases, undecided = duplicate_report.build(*duplicate_report.load(*W50))
mine = next((c for c in cases if c["id"] == again), {})
check("แท็บงานซ้ำแสดงงานที่ซ้ำข้ามสัปดาห์ พร้อมสัปดาห์ของต้นฉบับ",
      (mine.get("ประเภทการซ้ำ"), mine.get("สัปดาห์ของต้นฉบับ")) == (duplicate_report.KIND_OTHER_WEEK, W49[0]), mine)
check("เก็บไว้ได้ ถ้าลูกค้าให้นับ", mine.get("restorable") is True and db.restore_refusal(again) is None)
db.restore_discarded(again)
db.auto_approve_job(a)
check("คนกดเก็บไว้แล้ว รอบไม่พักกลับไปอีก และคนอนุมัติได้",
      st(again) == ("done", 0) and db.approve_trip(again).get("ok") is True, st(again))

# --- the counted row turns out to be a wrong pair: its copy is not lost --------------------------------
b = job("สมปอง", W50)
copy = trip(b, 7)
db.auto_approve_job(b)
db.void_trips([first[7]], "คู่ผิด")
check("ต้นฉบับถูกเอาออก: ใบที่พักไว้ในสัปดาห์อื่นกลับเข้าคิว", st(copy) == ("done", 0), st(copy))

# --- a second copy of a parked repeat is put aside by hand: the first one stays parked -----------------
# W51, 2026-12-22: the slip was in the week twice. The round parked one copy as counted in W47, and the
# reader had tied the other to that copy. "ไม่ใช้งานนี้" looked for the counted trip in its own week only,
# called the row no trip at all, and let the parked copies back into the queue: 21 rows from 50 presses.
e = job("สมบัติ", W51)
one, two = trip(e, 15), trip(e, 15)
db.update_trip(two, {"duplicate_of": one})
db.auto_approve_job(e)
check("สำเนาแรกถูกพักว่านับแล้วในสัปดาห์อื่น สำเนาที่สองรอคน", (st(one), st(two)) == (("duplicate", 0), ("done", 0)),
      (st(one), st(two)))
db.set_not_used(two)
check("กดไม่ใช้งานนี้กับสำเนาที่สอง: พักเป็นงานซ้ำ และสำเนาแรกไม่กลับเข้าคิว",
      (st(one), st(two)) == (("duplicate", 0), ("duplicate", 0)), (st(one), st(two)))
check("โน้ตบอกว่าซ้ำกับงานที่นับแล้ว", db.get_trip(first[15])["file_name"] in db.get_trip(two)["note"].split("|")[0],
      db.get_trip(two)["note"])

lone = trip(e, 16)
db.set_not_used(lone)
db.void_trips([first[16]], "คู่ผิด")
check("งานที่นับแล้วถูกเอาออกทีหลัง: ใบที่คนกดไม่ใช้เพราะซ้ำกลับเข้าคิว งานไม่หาย", st(lone) == ("done", 0), st(lone))

# --- what was approved before the rule: settle_doubles takes it out of an open week --------------------
c = job("สมศรี", W51)
late = [trip(c, n, approve=True) for n in (10, 11)]
near = trip(c, 12, code="A-A5TR1P0O12ZZAV", approve=True)
fresh = trip(c, 600, approve=True)
kept = trip(c, 13)
db.update_trip(kept, {"note": db.KEPT})
db.approve_trip(kept)
park, _ = settle_doubles.plan(week_rows(*W51), W51)
check("รายงานงานที่อนุมัติไปแล้วแต่นับในสัปดาห์ก่อน", sorted(r["id"] for r, _t in park) == sorted(late + [near]),
      [r["id"] for r, _t in park])
check("ไม่แตะสัปดาห์ที่นับก่อน", settle_doubles.plan(week_rows(*W49), W49)[0] == [])
check("ตรวจตอนปิดสัปดาห์ก็เห็น", {g[0]["id"] for g in week_audit.audit(week_rows(*W51))["งานซ้ำ-ข้ามสัปดาห์"]} >= set(late))
for r, twin in park:
    settle_doubles.park(r, twin)
check("ถอดแล้วเหลือเฉพาะงานใหม่กับงานที่คนให้เก็บ", {r["id"] for r in week_rows(*W51)} == {fresh, kept})

sys.exit(0 if ok else 1)
