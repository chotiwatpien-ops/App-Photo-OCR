# -*- coding: utf-8 -*-
"""The 'งานซ้ำ' tab's week view and report: a checked verdict, the rows a person must decide, each repeat beside
the picture it repeats, and the workbook straight from the page (redesign 2026-11)."""
import io
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-duptab-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert                                   # noqa: E402

import config                                                   # noqa: E402
import db                                                       # noqa: E402
import main                                                     # noqa: E402
from fastapi.testclient import TestClient                       # noqa: E402

db.init_db()
config.APP_PASSWORD = ""
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


W = ("2026-09-28", "2026-10-04")
job = db.create_job("มานพ จ.", "Trips", *W, category="4 W Standard")


def trip(**kw):
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(job_id=job, **{"passenger_paid": 90, "base_fare": kw.get("net_earnings"), **kw})).inserted_primary_key[0]


first = trip(file_name="4W-Taxi Meen ชุด 1_1+2_฿80.jpg", status="done", committed=1, booking_code="A-5KX19P",
             source_url="https://drive.google.com/file/d/ORIG1/view",
             source_album="4W-Taxi Meen ชุด 1", net_earnings=80, trip_date="2026-09-29")
again = trip(file_name="4W-Taxi Meen ชุด 2_5+6_฿80.jpg", status="duplicate", committed=0, booking_code="A-5KX19P",
             source_album="4W-Taxi Meen ชุด 2", net_earnings=80, trip_date="2026-09-29", duplicate_of=first)
db.record_skipped_copies([{"ref": "pool:x/4W-Taxi Meen ชุด 2/a.jpg", "week_from": W[0], "album": "4W-Taxi Meen ชุด 2",
                           "file_name": "a.jpg", "drive_id": "D1", "same_as": "4W-Taxi Meen ชุด 1/a.jpg",
                           "same_as_album": "4W-Taxi Meen ชุด 1", "kind": "สำเนาจากอัลบั้มอื่น"}])

web = TestClient(main.app)
albums = web.get(f"/api/duplicates/albums?week={W[0]}").json()["albums"]
a2 = next(a for a in albums if a["album"] == "4W-Taxi Meen ชุด 2")
check("อัลบั้มบอกซ้ำก่อนอ่าน 1 · หลังอ่าน 1", (a2["pre"], a2["post"], a2["dup"]) == (1, 1, 2))

wk = web.get(f"/api/duplicates/week?week={W[0]}").json()
read = [p for p in wk["removed"] if p["album"] == "4W-Taxi Meen ชุด 2"]
pre = [c for c in wk["copies"] if c["album"] == "4W-Taxi Meen ชุด 2"]
check("หน้างานซ้ำได้ทั้งสัปดาห์ในคำขอเดียว: ตัดออกหลังอ่าน 1 · ไฟล์เดิมส่งซ้ำ 1", len(read) == 1 and len(pre) == 1)
check("❗ ใบที่ตัดออกรู้ว่าซ้ำกับแถวไหน (ไว้โชว์รูปคู่กัน)", read[0]["trip_id"] == again and read[0]["twin_id"] == first)
check("❗ มีลิงก์ Drive ของใบเดิม ให้เบราว์เซอร์ดึงรูปเองโดยไม่แตะฐานข้อมูล",
      read[0]["twin_url"] == "https://drive.google.com/file/d/ORIG1/view")
check("บอกเลขจองและอัลบั้มของใบเดิม", read[0]["code"] == "A-5KX19P" and read[0]["twin_album"] == "4W-Taxi Meen ชุด 1")
check("ไฟล์เดิมส่งซ้ำมีลิงก์ไป Drive", pre[0]["link"] == "https://drive.google.com/file/d/D1/view")
check("❗ ผลตรวจ: อนุมัติ 1 เที่ยว ไม่มีเที่ยวไหนนับสองครั้ง", wk["approved"] == 1 and wk["twice"] == [])
check("ไม่มีแถวรอคนตัดสิน", wk["decide"] == [])

waiting = trip(file_name="4W-Taxi Meen ชุด 2_7+8_฿80.jpg", status="done", committed=0, booking_code="A-5KX19P",
               source_album="4W-Taxi Meen ชุด 2", net_earnings=80, trip_date="2026-09-29", duplicate_of=first)
twice = trip(file_name="4W-Taxi Meen ชุด 3_9+10_฿80.jpg", status="done", committed=1, booking_code="A-5KX19P",
             source_album="4W-Taxi Meen ชุด 3", net_earnings=80, trip_date="2026-09-29")
main._dup_cache.clear()
wk = web.get(f"/api/duplicates/week?week={W[0]}").json()
check("❗ แถวที่เลขจองตรงแต่ยังไม่ถูกตัด ขึ้นเป็น 'รอคนตัดสิน'", [p["trip_id"] for p in wk["decide"]] == [waiting])
check("❗ ถ้าเที่ยวเดียวกันถูกอนุมัติสองแถว ผลตรวจจับได้", wk["approved"] == 2 and wk["twice"] == [sorted([first, twice])])
with db.engine.begin() as c:
    c.execute(db.trips.delete().where(db.trips.c.id.in_([waiting, twice])))
main._dup_cache.clear()

res = web.get(f"/api/duplicates/report.xlsx?week={W[0]}")
from openpyxl import load_workbook                              # noqa: E402
wb = load_workbook(io.BytesIO(res.content))
check("ดาวน์โหลดรายงาน Excel ได้ ชีทแรกเป็นรายอัลบั้ม", res.status_code == 200 and wb.sheetnames[0] == "รายอัลบั้ม")
check("ชื่อไฟล์เป็นภาษาคน (งานซ้ำ 2026 WK40)", "WK40" in res.headers["content-disposition"])
check("❗ คอลัมน์ภายใน twin_id ไม่หลุดไปในไฟล์", all("twin_id" not in [c.value for c in ws[1]] for ws in wb.worksheets))

r = web.post(f"/api/trips/{again}/restore")
check("❗ เลขจองเดียวกับใบที่นับแล้ว กดเก็บไม่ได้ และบอกว่าทำไม (ไม่วนกลับมาค้างในคิว)",
      r.status_code == 409 and "นับไปแล้ว" in r.json()["detail"], r.text)
check("ปุ่มเก็บไว้ไม่ขึ้นสำหรับแถวเลขจองเดียวกัน", not read[0]["restorable"])
half = trip(file_name="4W-Taxi Meen ชุด 2_7+8_฿80.jpg", status="duplicate", committed=0, kind="bottom",
            source_album="4W-Taxi Meen ชุด 2", net_earnings=80, trip_date="2026-09-29", duplicate_of=first,
            note="ครึ่งล่างของงานที่อนุมัติแล้ว (x) — รูปเกิน ลบได้")
main._dup_cache.clear()
a2 = next(a for a in web.get(f"/api/duplicates/albums?week={W[0]}").json()["albums"] if a["album"] == "4W-Taxi Meen ชุด 2")
r = web.post(f"/api/trips/{half}/restore")
a3 = next(a for a in web.get(f"/api/duplicates/albums?week={W[0]}").json()["albums"] if a["album"] == "4W-Taxi Meen ชุด 2")
check("❗ ครึ่งล่างที่ถูกจับด้วยยอดเงินอย่างเดียว กดเก็บไว้ได้ ตัวเลขซ้ำอัปเดตทันที",
      r.status_code == 200 and a3["post"] == a2["post"] - 1, (r.text, a2["post"], a3["post"]))
db.auto_approve_job(job)
with db.engine.begin() as c:
    kept = dict(c.execute(db.trips.select().where(db.trips.c.id == half)).mappings().first())
check("❗ แถวที่คนเก็บไว้ รอบถัดไปไม่ตัดซ้ำอีก และไม่อนุมัติแทนคน",
      kept["status"] == "done" and kept["duplicate_of"] is None and kept["committed"] == 0, kept["status"])
r = db.approve_trip(half)
check("คนกดอนุมัติแถวที่เก็บไว้ได้", "error" not in r, r)
check("สัปดาห์ที่ไม่มีอยู่ → เปิดสัปดาห์ล่าสุดแทน", web.get("/api/duplicates/week?week=2020-01-06").json()["week"] == W[0])

print("\nผ่านทั้งหมด" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
