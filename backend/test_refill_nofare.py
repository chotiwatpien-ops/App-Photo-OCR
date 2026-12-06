# -*- coding: utf-8 -*-
"""Trips without Passenger Fare leave two delivered weeks, and a later week's trips take their place
under the same rider: same Service Type, same day, a new picture numbered after the rider's last —
never a repeat of the weeks, never a row that itself lacks the fare, and nothing deleted
(Fiat 2026-12-06, W47 and W48 from W49)."""
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
WORK = tempfile.mkdtemp(prefix="pocr-nofare-")
os.environ["PHOTO_OCR_DATA"] = WORK
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import openpyxl                                                 # noqa: E402
from sqlalchemy import insert, select                           # noqa: E402

import db                                                       # noqa: E402
import refill_weeks as rw                                       # noqa: E402
from drive_client import LocalDrive                             # noqa: E402

db.init_db()
ok = True


def check(name, cond):
    global ok
    print(("✅" if cond else "✗"), name)
    ok = ok and cond


A, B, S = "2026-11-16", "2026-11-23", "2026-11-30"          # W47 and W48 delivered, W49 open
end = rw.week_end
root = Path(WORK) / "drive"
exp = root / "exports"
exp.mkdir(parents=True)
drive = LocalDrive(root)
db.name_pool_load([("สมชาย", "4W", "Win", "0056"), ("ใหญ่", "4W", "Home", "0077"), ("กลาง", "4W", "Home", "0078")])

car = db.create_job("สมชาย Win", "Trips", A, end(A), category="4 W Standard")
bike = db.create_job("บี", "Trips", A, end(A), category="2 W Standard")      # no driver id: WK names
saver = db.create_job("ซี", "Trips", B, end(B), category="2 W Saver")
big = db.create_job("ใหญ่ Home", "Trips", S, end(S), category="4 W Standard")
mid = db.create_job("กลาง Home", "Trips", S, end(S), category="4 W Standard")
zed = db.create_job("แซด", "Trips", S, end(S), category="2 W Standard")
ess = db.create_job("เอส", "Trips", S, end(S), category="2 W Saver")
CAR, BIKE, SAVER = ("Standard Car", "4 W Standard"), ("Standard Bike", "2 W Standard"), ("Saver Bike", "2 W Saver")


def row(job, week, kind, pic, day, code, fare=99.0, base=80.0, **kw):
    folder = exp / rw.week_label(week) / kind[1]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / pic).write_bytes(b"pic " + pic.encode())
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(**{
            "job_id": job, "status": "done", "committed": 1, "check_status": "pass", "file_name": pic,
            "service_type": kind[0], "trip_date": day, "trip_time": "10:15", "booking_code": code,
            "base_fare": base, "net_earnings": base, "distance_km": base / 10, "passenger_paid": fare,
            "customer_image": pic, **kw})).inserted_primary_key[0]


a1 = row(car, A, CAR, "005616112601.jpg", "2026-11-16", "A-9O3NIXKAAAA01")
a2 = row(car, A, CAR, "005616112602.jpg", "2026-11-16", "A-CAR0000000002", fare=None, base=81.0)
a3 = row(car, A, CAR, "005617112601.jpg", "2026-11-17", "A-CAR0000000003", fare=None, base=82.0)
b1 = row(bike, A, BIKE, "WK47-บี1.jpg", "2026-11-16", "A-BIKE00000001Y", base=40.0)
b2 = row(bike, A, BIKE, "WK47-บี2.jpg", "2026-11-18", "A-BIKE00000002Y", fare=None, base=41.0)
c1 = row(saver, B, SAVER, "WK48-ซี2.jpg", "2026-11-24", "A-SAV0000000001", fare=None, base=20.0)  # her last number
c2 = row(saver, B, SAVER, "WK48-ซี1.jpg", "2026-11-25", "A-SAV0000000002", base=21.0)
x1 = row(big, S, CAR, "007703122601.jpg", "2026-12-03", "A-903NIXKAAAA01")      # a1 again, O read as 0
x2 = row(big, S, CAR, "007704122601.jpg", "2026-12-04", "A-CAR0000000012", fare=None, base=90.0)  # first in line
x3 = row(big, S, CAR, "007701122601.jpg", "2026-12-01", "A-CAR0000000013", base=91.0)
x4 = row(big, S, CAR, "007702122601.jpg", "2026-12-02", "A-CAR0000000014", base=92.0)
x5 = row(big, S, CAR, "007730112601.jpg", "2026-11-30", "A-CAR0000000015", base=95.0)
y1 = row(mid, S, CAR, "007830112601.jpg", "2026-11-30", "A-CAR0000000021", base=93.0)
y2 = row(mid, S, CAR, "007801122601.jpg", "2026-12-01", "A-CAR0000000022", base=94.0)
z1 = row(zed, S, BIKE, "WK49-แซด2.jpg", "2026-12-02", "A-BIKE00000001X", base=40.0)  # b1, code misread
z2 = row(zed, S, BIKE, "WK49-แซด1.jpg", "2026-12-01", "A-BIKE00000009Y", base=45.0)
s1 = row(ess, S, SAVER, "WK49-เอส1.jpg", "2026-12-01", "A-SAV0000000011", fare=None, base=25.0)
db.close_week(A, end(A))
db.close_week(B, end(B))
phase3 = exp / "2026-W47" / "Rider Trips 2026-W47 Phase 3.xlsx"
phase3.write_bytes(b"the file the customer was sent")


def trips():
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(select(db.trips).order_by(db.trips.c.id)).mappings().all()]


def pictures():
    return sorted(str(p.relative_to(exp)) for p in exp.rglob("*.jpg"))


# --- the plan changes nothing -------------------------------------------------------------------
before, pics_before = trips(), pictures()
lines = []
code = rw.replace_no_fare(drive, str(exp), [A, B], S, log=lines.append)
check("แผน: ไม่แก้แถวและไม่ย้ายรูป", code == 0 and trips() == before and pictures() == pics_before)
plan_file = exp / "งานแก้ WK47-WK48" / "แผนงานแก้ ไม่มี Passenger Fare W47-W48.xlsx"
wb = openpyxl.load_workbook(plan_file)
check("แผน: ไฟล์แผนใน Exports/งานแก้ WK47-WK48 มีชีต สรุป/รายการ/ซ้ำ-ไม่ใช้ รายการละช่อง 4 ช่อง",
      wb.sheetnames == ["สรุป", "รายการ", "ซ้ำ-ไม่ใช้"] and wb["รายการ"].max_row - 1 == 4)
names = ("สมชาย", "บี", "ซี", "ใหญ่", "กลาง", "แซด", "เอส")
check("❗ log ไม่มีชื่อไรเดอร์ (repo เป็น public)", not any(n in line for line in lines for n in names))

slots, skipped, repeats = rw.plan_no_fare([A, B], S, rw.delivered(drive, str(exp), S))
by = {s.out["id"]: s for s in slots}
check("ช่องว่าง = แถวที่ยังส่งลูกค้าแต่ไม่มี Passenger Fare (W47 3 · W48 1)", sorted(by) == sorted([a2, a3, b2, c1]))
check("❗ เริ่มจากไรเดอร์ W49 ที่มีงานมากที่สุด และงานที่ซ้ำกับ W47 (O/0) ถูกข้าม",
      by[a2].into["id"] == x4 and x1 in [r["id"] for r, _o in repeats])
check("❗ เลขจองอ่านเพี้ยนหนึ่งตัวของงานใน W47 ก็คืองานเดิม — ข้าม", z1 in [r["id"] for r, _o in repeats]
      and by[b2].into["id"] == z2)
check("❗ งาน W49 ที่ไม่มี Passenger Fare ไม่ถูกเอามาแทน", x2 not in [s.into["id"] for s in slots if s.into]
      and skipped["ไม่มี Passenger Fare"] == 2)
check("ไม่มีงาน Saver Bike ที่ใช้ได้ → ช่องว่าง บอกเหตุผล", by[c1].into is None and "Saver Bike" in by[c1].why)
check("❗ ชื่อรูปใหม่ต่อจากเลขสุดท้ายของวันนั้น (รวมเลขของแถวที่เอาออก) ไม่ใช้เลขของแถวที่เอาออก",
      by[a2].name == "005616112603.jpg" and by[a3].name == "005617112602.jpg" and by[b2].name == "WK47-บี3.jpg")

# --- apply ----------------------------------------------------------------------------------------
days_before = Counter(r["trip_date"] for r in rw.week_rows(A, end(A)))
lines = []
code = rw.replace_no_fare(drive, str(exp), [A, B], S, apply=True, log=lines.append)
check("ทำจริง: ตรวจหลังทำผ่าน (ไม่มี Passenger Fare 0 · รหัสซ้ำ 0 · ชื่อรูปชนในกลุ่ม 0 · รูปไม่หาย)", code == 0)
check("❗ log ตอนทำจริงก็ไม่มีชื่อไรเดอร์", not any(n in line for line in lines for n in names))
t = {r["id"]: r for r in trips()}
check("❗ แถวที่เอาออกยังอยู่ (ไม่ลบ) เป็น voided ไม่อยู่ในไฟล์ โน้ตขึ้นต้นด้วย งานแก้",
      all(t[i]["status"] == "voided" and t[i]["committed"] == 0
          and t[i]["note"].startswith(f"งานแก้ {rw.week_label(t[i]['trip_date'])}: ไม่มี Passenger Fare")
          for i in (a2, a3, b2, c1)))
check("❗ งานที่มาแทนอยู่กับไรเดอร์คนเดิม บริการเดียวกัน วันเดียวกับแถวที่ออก ชื่อรูปใหม่",
      (t[x4]["job_id"], t[x4]["trip_date"], t[x4]["customer_image"]) == (car, "2026-11-16", "005616112603.jpg")
      and (t[y2]["job_id"], t[y2]["trip_date"], t[y2]["customer_image"]) == (car, "2026-11-17", "005617112602.jpg")
      and (t[z2]["job_id"], t[z2]["trip_date"], t[z2]["customer_image"]) == (bike, "2026-11-18", "WK47-บี3.jpg")
      and t[x4]["service_type"] == "Standard Car" and t[z2]["service_type"] == "Standard Bike"
      and all(t[i]["committed"] == 1 for i in (x4, y2, z2)))
check("❗ จำนวนงานต่อวันของ W47 เท่าที่ส่งไป", Counter(r["trip_date"] for r in rw.week_rows(A, end(A))) == days_before)
check("งาน W49 ที่ซ้ำ/ไม่มีค่าโดยสาร/ไม่ได้ใช้ ยังอยู่ W49 ที่เดิม",
      all(t[i]["job_id"] == j for i, j in ((x1, big), (x2, big), (x3, big), (x5, big), (y1, mid), (z1, zed), (s1, ess))))
g47 = exp / "2026-W47" / "4 W Standard"
check("❗ รูปใหม่คือรูปที่ส่งใน W49 ไปแล้ว ส่วนรูปเดิมใน W49 ย้ายไป _โยกไปงานแก้",
      (g47 / "005616112603.jpg").read_bytes() == b"pic 007702122601.jpg"
      and not (exp / "2026-W49" / "4 W Standard" / "007702122601.jpg").exists()
      and (exp / "2026-W49" / rw.TAKEN_DIR / "007702122601.jpg").exists()
      and (exp / "2026-W49" / "4 W Standard" / "007703122601.jpg").exists())
check("❗ รูปของแถวที่เอาออกย้ายไป _ไม่อยู่ในไฟล์ (ไม่ลบ)",
      not (g47 / "005616112602.jpg").exists() and (g47 / "_ไม่อยู่ในไฟล์" / "005616112602.jpg").exists()
      and (exp / "2026-W48" / "2 W Saver" / "_ไม่อยู่ในไฟล์" / "WK48-ซี2.jpg").exists())


def sheet(path, title):
    ws = openpyxl.load_workbook(path)[title]
    head = [c.value for c in ws[1]]
    return [dict(zip(head, (c.value for c in r))) for r in ws.iter_rows(min_row=2)]


loc = sheet(phase3, "Location")
fix = sheet(phase3, "งานแก้")
check("❗ ไฟล์ W47 เขียนทับที่เดิม: ครบทุกแถวที่เหลือ มี Order ID ใหม่ ไม่มีแถวที่เอาออก",
      len(loc) == 5 and {"005616112603", "005617112602"} <= {r["Order ID"] for r in loc}
      and "005616112602" not in {r["Order ID"] for r in loc})
check("❗ ชีต งานแก้: สิ่งที่ออกและสิ่งที่เข้าแทน ไม่บอกลูกค้าว่างานมาจากสัปดาห์ไหน",
      len(fix) == 3 and {(r["Order ID ที่เอาออก"], r["Order ID ที่ใส่แทน"]) for r in fix} >= {("005616112602", "005616112603")}
      and all("Order ID เดิม" not in r and not any("2026-W49" in str(v) for v in r.values()) for r in fix))
fix48 = sheet(exp / "2026-W48" / "Rider Trips 2026-W48 Phase 3.xlsx", "งานแก้")
check("ไฟล์ W48: ช่อง Saver ที่ไม่มีงานแทน ลงชีตว่าออกไปและยังว่าง",
      len(fix48) == 1 and fix48[0]["Order ID ที่เอาออก"] == "WK48-ซี2.jpg" and fix48[0]["Order ID ที่ใส่แทน"] is None)
check("ไฟล์ W49 เขียนใหม่ ไม่มีงานที่โยกออกไปแล้ว",
      len(sheet(exp / "2026-W49" / "Rider Trips 2026-W49 Phase 3.xlsx", "Location")) == len(rw.week_rows(S, end(S))))

# --- a second apply has nothing to do --------------------------------------------------------------
before, pics_before = trips(), pictures()
lines = []
code = rw.replace_no_fare(drive, str(exp), [A, B], S, apply=True, log=lines.append)
check("❗ ทำซ้ำ: ไม่มีอะไรเปลี่ยน", code == 0 and trips() == before and pictures() == pics_before
      and any("เอาออก 0 เที่ยว · ใส่แทน 0 เที่ยว" in line for line in lines))

# --- a usable Saver trip turns up in W49 later: the empty slot fills, nothing else moves --------
s2 = row(ess, S, SAVER, "WK49-เอส2.jpg", "2026-12-02", "A-SAV0000000012", base=26.0)
code = rw.replace_no_fare(drive, str(exp), [A, B], S, apply=True, log=lambda *_: None)
t = {r["id"]: r for r in trips()}
check("❗ ช่องที่ว่างอยู่ได้งานแทนรอบหลัง: ไรเดอร์เดิม วันเดิม เลขต่อจากเลขสุดท้าย ไม่ใช้เลขของแถวที่ออกไปแล้ว",
      code == 0 and (t[s2]["job_id"], t[s2]["trip_date"], t[s2]["customer_image"]) == (saver, "2026-11-24", "WK48-ซี3.jpg")
      and f"แทนด้วย #{s2}" in t[c1]["note"] and t[c1]["status"] == "voided"
      and sheet(exp / "2026-W48" / "Rider Trips 2026-W48 Phase 3.xlsx", "งานแก้")[0]["Order ID ที่ใส่แทน"] == "WK48-ซี3.jpg")
check("รอบหลังไม่แตะช่องที่ทำไปแล้ว", all(t[i] == before_i for i, before_i in
                                          ((r["id"], r) for r in before if r["id"] in (a2, a3, b2, x4, y2, z2))))

# --- a source row someone changes between the plan and the apply stays put, and so does its slot -
a4 = row(car, A, CAR, "005619112601.jpg", "2026-11-19", "A-CAR0000000004", fare=None, base=83.0)
x6 = row(big, S, CAR, "007705122601.jpg", "2026-12-05", "A-CAR0000000016", base=96.0)
slots, _sk, _rp = rw.plan_no_fare([A, B], S, rw.delivered(drive, str(exp), S))
check("แผนรอบใหม่: แถวใหม่ที่ไม่มีค่าโดยสารได้งานล่าสุดของไรเดอร์ที่มีงานมากที่สุด",
      [(s.out["id"], s.into["id"]) for s in slots if not s.done] == [(a4, x6)])
db.void_trips([x6], "คนกดออกจากงานระหว่างนั้น")
gone, put = rw.apply_no_fare(drive, str(exp), slots, S, rw.delivered(drive, str(exp), S), log=lambda *_: None)
t = {r["id"]: r for r in trips()}
check("❗ แถวต้นทางเปลี่ยนหลังอ่านแผน → ไม่โยก และแถวที่จะออกยังอยู่ในไฟล์รอรอบหน้า",
      (gone, put) == (0, 0) and t[x6]["job_id"] == big and t[a4]["status"] == "done" and t[a4]["committed"] == 1)
code = rw.replace_no_fare(drive, str(exp), [A, B], S, apply=True, log=lambda *_: None)
t = {r["id"]: r for r in trips()}
took = [r for r in t.values() if f"แทน #{a4}" in (r["note"] or "")]
check("รอบหน้าเติมช่องนั้นด้วยงานอื่น", code == 0 and t[a4]["status"] == "voided" and len(took) == 1
      and took[0]["id"] != x6 and took[0]["job_id"] == car and took[0]["trip_date"] == "2026-11-19")

shutil.rmtree(WORK, ignore_errors=True)
print("\nสรุป:", "ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
