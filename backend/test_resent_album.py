# -*- coding: utf-8 -*-
"""An album sent again in a later week waits for a person (Fiat 2026-12-14).

A slip counted in an earlier week is work again (customer, 2026-09-14), so the round approved two
albums of W50 that were W49 albums uploaded a second time: 51 trips on their way to a second bill.
A few repeated slips are still work. An album that is mostly repeats is held.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-resent-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import db                                                       # noqa: E402
import main                                                     # noqa: E402

db.init_db()
W49, W50 = ("2026-11-30", "2026-12-06"), ("2026-12-07", "2026-12-13")
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def trip(job, album, n, code=None, approve=False, **over):
    tid = db.create_trip(job, f"{album}_{n}_{job}.jpg", None, "image/jpeg", source_album=album)
    db.update_trip(tid, {"status": "done", "check_status": "pass", "kind": "full",
                         "booking_code": code or f"A-A5TRIP{n:04d}ZZAV", "base_fare": 100 + n,
                         "net_earnings": 100 + n, "distance_km": 5 + n / 10, "trip_time": f"18:{n % 60:02d}",
                         "pickup_text": f"จุดรับ {n}", "dropoff_text": f"จุดส่ง {n}",
                         "passenger_paid": 150 + n, "trip_date": db.get_job(job)["date_from"], **over})
    if approve:
        assert db.approve_trip(tid).get("ok")
    return tid


def state(ids):
    return [db.get_trip(i)["committed"] for i in ids]


old = db.create_job("สมชาย", "Trips", *W49, category="4 W Standard")
for n in range(1, 21):
    trip(old, "4W ก 20 9Dec", n, approve=True)

# --- the whole album again, under another name and over two riders -------------------------------
a = db.create_job("สมหญิง", "Trips", *W50, category="4 W Standard")
b = db.create_job("สมปอง", "Trips", *W50, category="4 W Standard")
again_a = [trip(a, "4W ก lotซ้ำ 12Dec", n) for n in range(1, 5)]
again_b = [trip(b, "4W ก lotซ้ำ 12Dec", n) for n in range(5, 8)]
cut = trip(b, "4W ก lotซ้ำ 12Dec", 8, code="A-A5TRIP0008...")
misread = trip(b, "4W ก lotซ้ำ 12Dec", 9, code="A-A5TR1P0OO9ZZAV")
new = trip(b, "4W ก lotซ้ำ 12Dec", 900)
db.auto_approve_job(a)
db.auto_approve_job(b)
check("อัลบั้มเดิมส่งซ้ำ: ไม่อนุมัติเอง แม้กระจายหลายไรเดอร์", state(again_a + again_b) == [0] * 7, state(again_a + again_b))
check("เลขจองถูกตัดหรืออ่านเพี้ยน ก็ยังรู้ว่าเป็นงานเดิม", state([cut, misread]) == [0, 0], state([cut, misread]))
check("งานใหม่ที่ปนมาในอัลบั้มเดียวกัน ยังอนุมัติเอง", state([new]) == [1])
note = db.get_trip(again_a[0])["note"] or ""
check("โน้ตบอกว่าซ้ำกับงานไหน สัปดาห์ไหน", "ส่งซ้ำ" in note and "4W ก 20 9Dec_1_" in note and "2026-11-30" in note, note)
before = [db.get_trip(i)["note"] for i in again_a]
db.auto_approve_job(a)
check("รอบถัดไปยังรอคนอยู่ ไม่อนุมัติ ไม่พักเอง และไม่เขียนโน้ตซ้ำ",
      state(again_a) == [0] * 4 and [db.get_trip(i)["status"] for i in again_a] == ["done"] * 4
      and [db.get_trip(i)["note"] for i in again_a] == before)
res = main.approve_passing()
check("ปุ่มอนุมัติทุกแถวที่ตัวเลขผ่าน ไม่อนุมัติอัลบั้มที่ส่งซ้ำ", state(again_a + again_b) == [0] * 7, res)
check("คนกดไม่ใช้งานนี้: นับเป็นงานซ้ำ", db.set_not_used(again_a[0]) == "duplicate")
check("คนดูแล้วเห็นว่าเป็นงาน: กดอนุมัติได้", db.approve_trip(again_a[1]).get("ok") is True)

# --- the customer's rule stays: a few repeated slips are work -------------------------------------
c = db.create_job("สมศรี", "Trips", *W50, category="4 W Standard")
few = [trip(c, "4W ข 20 งาน", n) for n in range(11, 17)]
rest = [trip(c, "4W ข 20 งาน", n) for n in range(300, 314)]
db.auto_approve_job(c)
check("สลิปซ้ำข้ามสัปดาห์ไม่ถึงครึ่งอัลบั้ม ยังนับเป็นงาน", state(few + rest) == [1] * 20, state(few + rest))
d = db.create_job("สมหมาย", "Trips", *W50, category="4 W Standard")
tiny = [trip(d, "4W ค 3 งาน", n) for n in range(17, 20)]
db.auto_approve_job(d)
check("อัลบั้มเล็กที่ซ้ำไม่กี่ใบ ยังนับเป็นงาน", state(tiny) == [1] * 3, state(tiny))
e = db.create_job("สมใจ", "Trips", *W50, category="4 W Standard")
commute = [trip(e, "4W ง 6 งาน", n, code=f"A-B7OTHER{n:03d}QQAV", trip_time="07:15") for n in range(1, 7)]
db.auto_approve_job(e)
check("เส้นทางและราคาเดิมแต่คนละเวลา คนละเลขจอง ไม่ใช่อัลบั้มเดิม", state(commute) == [1] * 6, state(commute))

sys.exit(0 if ok else 1)
