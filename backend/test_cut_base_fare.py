# -*- coding: utf-8 -*-
"""A slip whose base-fare line is cut off (W48, W49, W50: cars with a toll).

The reading form had no way to say "that line is not in the picture", so the model worked a base
out, and took the paid-back toll off it as well: 206 - 10 turbo - 50 toll = 146 for a 196 fare.
Read again with the line allowed to be empty, all six W50 slips came back empty, and the
arithmetic the app already does gives the right figure.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-cutbase-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import db                                                       # noqa: E402
import extractor                                                # noqa: E402
import pipeline                                                 # noqa: E402

db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


sent = extractor.read_request().config.response_schema.properties["base_fare"]
check("แบบฟอร์มให้ตอบว่าไม่เห็นค่าโดยสารพื้นฐานได้", sent.nullable is True)
check("และบอกว่าห้ามคำนวณเอง", "never" in (sent.description or "").lower(), sent.description)

job = db.create_job("ทดสอบ", "Trips", "2026-12-07", "2026-12-13", category="4 W Standard")
for net, turbo, toll, pt, want in ((206, 10, 50, 254, 196), (114, 5, 15, 135, 109), (227, 11, 60, 270, 216),
                                   (103, 5, 50, 127, 98), (433, 21, 30, 549, 412), (197, 9, 50, 251, 188)):
    tid = db.create_trip(job, f"ก_1+2_฿{net}.jpg", None, "image/jpeg")
    pipeline.apply_extraction(tid, job, {"kind": "full", "service_type": "Standard Car", "net_earnings": net,
                                         "base_fare": None, "turbo": turbo, "tolls": toll, "passenger_total": pt,
                                         "grab_commission": None, "booking_code": f"A-A5CUT{net}ZZZZAV"})
    r = db.get_trip(tid)
    check(f"คุณได้รับ {net} · Turbo {turbo} · ทางด่วน {toll}: ค่ารอบ {want}",
          (r["base_fare"], r["tolls"], r["check_status"]) == (want, toll, "pass"), (r["base_fare"], r["tolls"], r["check_status"]))

# W50, 2026-12-16: 36 rows went into the file with no base fare. Their passenger block balanced
# (fare - Grab's cut = net), so the reading passed without a base and nothing worked it out.
for net, turbo, pt, gc, svc in ((44, 0, 52, 8, "Saver Bike"), (125, 6, 169, 44, "Standard Car")):
    tid = db.create_trip(job, f"ก_3+4_฿{net}.jpg", None, "image/jpeg")
    pipeline.apply_extraction(tid, job, {"kind": "full", "service_type": svc, "net_earnings": net, "base_fare": None,
                                         "turbo": turbo, "passenger_total": pt, "grab_commission": gc,
                                         "booking_code": f"A-A5PASS{net}ZZZZAV"})
    r = db.get_trip(tid)
    check(f"ยอดผู้โดยสารลงตัวแต่ไม่มีค่ารอบ (คุณได้รับ {net}): ยังคิดค่ารอบให้", r["base_fare"] == net - turbo,
          (r["base_fare"], r["check_status"]))

# --- whatever the reading, a row with no base fare is never approved -------------------------------
bare = db.create_trip(job, "ก_9+10_฿60.jpg", None, "image/jpeg")
db.update_trip(bare, {"status": "done", "check_status": "pass", "kind": "full", "net_earnings": 60,
                      "base_fare": None, "passenger_paid": 70, "trip_date": "2026-12-08",
                      "booking_code": "A-A5NOBASE60ZZAV", "service_type": "Standard Car"})
db.auto_approve_job(job)
check("รอบอนุมัติไม่รับแถวที่ไม่มีค่ารอบ", db.get_trip(bare)["committed"] == 0)
check("ปุ่มอนุมัติบอกเหตุผล", db.approve_trip(bare).get("error") == db.NO_BASE, db.approve_trip(bare))
import week_audit                                               # noqa: E402
import close_week                                               # noqa: E402
check("ค่ารอบว่างในไฟล์ขวางการปิดสัปดาห์", "ค่ารอบเป็น0" in close_week.BLOCKING)

sys.exit(0 if ok else 1)
