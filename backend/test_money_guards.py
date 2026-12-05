# -*- coding: utf-8 -*-
"""Rows whose money was wrong yet passed the check and went to the customer (audit 2026-10-31).

Each case was reproduced on the code before this fix:
1. pair_fragments' third pass took bonus/turbo/tolls from a lower half whose own fare disagreed
   with the top: slip ฿35, Phase 3 Net ฿85.
2. No base fare + a bonus that already holds the tip: the tip was added again and the base
   was then derived to balance, so the row passed with the tip twice.
3. A net misread by up to 20% of base became "hidden turbo" and passed on its own say-so.
4. Ride Fare derived from what the passenger paid ignored the tip, the intl fee and the
   discount/insurance/toll lines: 196 for a 156 trip.
5. A lone lower half took the model's guessed car/bike over the rider's group.
"""
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-money-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

import config                                                   # noqa: E402
import db                                                       # noqa: E402
import excel_writer                                             # noqa: E402
import ingest                                                   # noqa: E402
import pipeline                                                 # noqa: E402

db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def read(job, name, **data):
    tid = db.create_trip(job, name, None, "image/jpeg")
    pipeline.apply_extraction(tid, job, {"kind": "full", **data})
    return db.get_trip(tid)


# --- 1. third pairing pass ------------------------------------------------------------------
job = db.create_job("สมชาย", "Trips", "2026-08-24", "2026-08-30", category="2 W Saver")
top = read(job, "1.jpg", kind="top", net_earnings=35, base_fare=35, booking_code="A-THIRDPASS0001",
           service_type="Saver Bike")
bot = read(job, "2.jpg", kind="bottom", net_earnings=120, base_fare=120, tolls=50,
           passenger_total=150)
pipeline.pair_fragments(job)
t = db.get_trip(top["id"])
check("รอบ 3 ยังรวมสองครึ่งเป็นแถวเดียว (กฎทีม: ส่งติดกันเสมอ)", t["kind"] == "full")
check("รอบ 3 ไม่เอาค่าทางด่วนจากครึ่งล่างที่ยอดขัดกัน", not t["tolls"], t["tolls"])
check("ครึ่งล่างที่ยอดขัดกับครึ่งบน ต้องรอคนดู ไม่ผ่านเอง", t["check_status"] != "pass", t["check_status"])

job3 = db.create_job("สมหญิง", "Trips", "2026-08-24", "2026-08-30", category="2 W Saver")
top = read(job3, "1.jpg", kind="top", net_earnings=35, base_fare=35, booking_code="A-THIRDPASS0002",
           service_type="Saver Bike")
read(job3, "2.jpg", kind="bottom", passenger_total=40, passenger_paid=41, app_fee=-1)
pipeline.pair_fragments(job3)
t = db.get_trip(top["id"])
check("ครึ่งล่างที่ไม่มียอดของคนขับ: รวมได้และผ่านตามเดิม",
      t["kind"] == "full" and t["passenger_total"] == 40 and t["check_status"] == "pass", t["check_status"])

# --- 2. tip counted twice -------------------------------------------------------------------
job2 = db.create_job("สมศักดิ์", "Trips", "2026-08-24", "2026-08-30", category="4 W Standard")
t = read(job2, "tip.jpg", net_earnings=100, base_fare=None, bonus=20, tip=20)
check("ไม่มีค่าโดยสารพื้นฐาน + โบนัสอาจรวมทิปแล้ว: ไม่ผ่านเอง", t["check_status"] != "pass",
      (t["base_fare"], t["bonus"], t["check_status"]))
check("ไม่คิดค่าโดยสารพื้นฐานจากโบนัสที่นับทิปซ้ำ (60)", t["base_fare"] != 60, t["base_fare"])
t = read(job2, "tip2.jpg", net_earnings=100, base_fare=None, bonus=5, tip=20)
check("โบนัสน้อยกว่าทิป (รวมทิปไม่ได้): ยังคิดค่าโดยสารพื้นฐานให้ได้",
      t["base_fare"] == 75 and t["check_status"] == "pass", (t["base_fare"], t["check_status"]))
t = read(job2, "nobase.jpg", net_earnings=90, base_fare=None, bonus=10)
check("ไม่มีทิป: คิดค่าโดยสารพื้นฐานจาก net−bonus ได้ตามเดิม", t["base_fare"] == 80 and t["check_status"] == "pass")

# --- 3. hidden turbo needs a second witness -------------------------------------------------
t = read(job2, "misread.jpg", net_earnings=57, base_fare=48)
check("เติม turbo จากส่วนต่าง (ยอดลงตัวบนชีต)", t["turbo"] == 9, t["turbo"])
check("ส่วนต่างที่ไม่มีพยานที่สอง ต้องรอคนดู", t["check_status"] != "pass", t["check_status"])
t = read(job2, "witness-left.jpg", net_earnings=57, base_fare=48, net_earnings_left_panel=57)
check("จอซ้ายพิมพ์ net เท่ากัน: เติมแล้วผ่านเองได้", t["turbo"] == 9 and t["check_status"] == "pass", t["check_status"])
t = read(job2, "witness-fare.jpg", net_earnings=57, base_fare=48, passenger_total=71, grab_commission=14)
# W46–W48: 51 of 51 real folded turbos had fare − Grab's cut = base; fare − cut = net was only ever
# an event fee or a taxi booking fee paid inside the fare, so it no longer stands witness
check("ค่าโดยสาร − ส่วนแบ่ง Grab = net (ส่วนต่างอยู่ในค่าโดยสาร): ไม่เติม Turbo และรอคนดู",
      not t["turbo"] and t["check_status"] != "pass", (t["turbo"], t["check_status"]))

tid = db.create_trip(job2, "old.jpg", None, "image/jpeg")
db.update_trip(tid, {"status": "done", "check_status": "fail", "net_earnings": 57, "base_fare": 48,
                     "bonus": 0, "turbo": 0, "kind": "full"})
ingest.fix_hidden_turbo()
t = db.get_trip(tid)
check("รอบเก็บตก: เติม turbo ให้แถวที่รออยู่", t["turbo"] == 9, t["turbo"])
check("รอบเก็บตก: แถวที่ไม่มีพยานที่สองยังรอคน ไม่กลายเป็นผ่าน", t["check_status"] != "pass", t["check_status"])

# --- 4. Ride Fare from what the passenger paid ---------------------------------------------
config.PASSENGER_FARE_SOURCE = "total"
fare = excel_writer.passenger_fare({"passenger_paid": 206, "app_fee": -20, "other_adj": 10, "tip": 40,
                                    "base_fare": 130, "service_type": "Standard Car"})
check("ยอดที่ชำระ 206 แอป −20 อื่น +10 ทิป 40 → ค่าโดยสาร 156", fare == 156, fare)
fare = excel_writer.passenger_fare({"passenger_paid": 458, "app_fee": -20, "intl_fee": 13,
                                    "passenger_tolls": -140, "base_fare": 230})
check("ยอดที่ชำระ 458 แอป −20 ต่างประเทศ 13 ทางด่วน −140 → 285", fare == 285, fare)
fare = excel_writer.passenger_fare({"passenger_paid": 60, "discount": 20, "insurance_fee": -5})
check("ส่วนลด +20 ประกัน −5 → 75", fare == 75, fare)
config.PASSENGER_FARE_SOURCE = "paid"
paid = excel_writer.passenger_fare({"passenger_total": 156, "app_fee": -20, "other_adj": 10, "tip": 40})
check("โหมดยอดที่ชำระ: กลับทางได้ 206", paid == 206, paid)
config.PASSENGER_FARE_SOURCE = "total"

# --- 5. a lone lower half takes the rider's group -------------------------------------------
t = read(job, "3.jpg", kind="bottom", net_earnings=44, base_fare=44, service_type="Standard Car")
check("ครึ่งล่างลำพังในกลุ่ม 2 W Saver ได้ Saver Bike ไม่ใช่รถที่โมเดลเดา",
      t["service_type"] == "Saver Bike", t["service_type"])

# --- 6. the guards hold when two halves are merged (how-review 2026-11-05) ------------------
j6 = db.create_job("สมปอง", "Trips", "2026-08-24", "2026-08-30", category="4 W Standard")
top = read(j6, "1.jpg", kind="top", net_earnings=57, base_fare=48, booking_code="A-MERGEFILL0001")
check("ครึ่งบนที่เติม turbo เองถูกกักไว้ก่อน", top["check_status"] == "no_data" and top["turbo"] == 9)
read(j6, "2.jpg", kind="bottom", net_earnings=48, base_fare=48)
pipeline.pair_fragments(j6)
t = db.get_trip(top["id"])
check("รวมกับครึ่งล่างที่ค่ารอบเท่ากัน: turbo ที่เติมไว้ยังต้องมีตัวเลขยืนยัน ไม่ผ่านเอง",
      t["kind"] == "full" and t["check_status"] != "pass", (t["kind"], t["check_status"]))
check("โน้ตยังขึ้นต้นด้วย 'รวม 2 รูป' (หน้าเว็บใช้แสดงรูปครึ่งที่สอง)", (t["note"] or "").startswith("รวม 2 รูป"))

j7 = db.create_job("สมใจ", "Trips", "2026-08-24", "2026-08-30", category="4 W Standard")
top = read(j7, "1.jpg", kind="top", net_earnings=57, base_fare=48, booking_code="A-MERGEFILL0002")
read(j7, "2.jpg", kind="bottom", net_earnings=48, base_fare=48, passenger_total=71, grab_commission=14)
pipeline.pair_fragments(j7)
t = db.get_trip(top["id"])
check("รวมแล้วมีค่าโดยสาร − ส่วนแบ่ง Grab ยืนยัน net: ผ่านเองได้", t["check_status"] == "pass", t["check_status"])

j8 = db.create_job("สมหมาย", "Trips", "2026-08-24", "2026-08-30", category="2 W Saver")
top = read(j8, "1.jpg", kind="top", net_earnings=100, base_fare=None, booking_code="A-MERGETIP00001",
           service_type="Saver Bike")
read(j8, "2.jpg", kind="bottom", bonus=20, tip=20)
pipeline.pair_fragments(j8)
t = db.get_trip(top["id"])
check("รวมรอบ 2 (ครึ่งล่างไม่มีค่ารอบ) + โบนัสอาจรวมทิป: ไม่ผ่านเอง",
      t["kind"] == "full" and t["check_status"] != "pass", (t["kind"], t["base_fare"], t["check_status"]))
check("รวมรอบ 2: โน้ตบอกเรื่องทิป", "รวมทิป" in (t["note"] or ""))

j9 = db.create_job("สมนึก", "Trips", "2026-08-24", "2026-08-30", category="2 W Saver")
top = read(j9, "1.jpg", kind="top", net_earnings=100, base_fare=None, booking_code="A-MERGETIP00002",
           service_type="Saver Bike")
read(j9, "2.jpg", kind="bottom", net_earnings=100, base_fare=None, bonus=20, tip=20)
pipeline.pair_fragments(j9)
t = db.get_trip(top["id"])
check("รวมรอบ 1 ครึ่งล่างไม่มีค่ารอบ + โบนัสอาจรวมทิป: ไม่ผ่านเอง",
      t["kind"] == "full" and t["check_status"] != "pass", (t["base_fare"], t["check_status"]))

j10 = db.create_job("สมพร", "Trips", "2026-08-24", "2026-08-30", category="4 W Standard")
tid = db.create_trip(j10, "m.jpg", None, "image/jpeg")
db.update_trip(tid, {"status": "done", "check_status": "fail", "net_earnings": 57, "base_fare": 48,
                     "bonus": 0, "turbo": 0, "kind": "full", "note": "รวม 2 รูป: a.jpg + b.jpg | เดิม"})
ingest.fix_hidden_turbo()
t = db.get_trip(tid)
check("รอบเก็บตกเติม turbo แล้ว โน้ตยังขึ้นต้นด้วย 'รวม 2 รูป'",
      (t["note"] or "").startswith("รวม 2 รูป") and "เติม Turbo" in t["note"] and t["note"].endswith("เดิม"),
      t["note"])

# --- 7. a stitched pair whose halves disagree on money waits for a person (W47, 2026-11-24) ---
# The pool stitched one trip's top to the neighbour's bottom; the top balanced on its own and the
# row was approved unseen. On a true pair the bottom's fare less Grab's cut is the top's base fare.
j11 = db.create_job("สมศรี", "Trips", "2026-11-16", "2026-11-22", category="2 W Saver")
seq = iter(range(1, 99))


def stitched(**data):
    n = next(seq)
    t = read(j11, f"2W-Win สมศรี = 12_{2 * n}+{2 * n + 1}_฿{data['net_earnings']:g}.jpg",
             booking_code="A-" + "BCDEFGHJKM"[n] * 14, service_type="Saver Bike",
             **{"passenger_paid": data.get("passenger_total"), **data})
    db.update_trip(t["id"], {"trip_date": "2026-11-17"})
    return t


money = ("net_earnings", "base_fare", "bonus", "turbo", "passenger_total", "grab_commission")
wrong = stitched(net_earnings=105, base_fare=100, turbo=5, passenger_total=130, grab_commission=25)
check("❗ คู่ที่ครึ่งล่างเป็นของอีกเที่ยว (ค่าโดยสาร − ค่าบริการ Grab = 105 แต่ค่ารอบ 100): ไม่ผ่านเอง",
      wrong["check_status"] != "pass", wrong["check_status"])
check("โน้ตบอกเหตุเป็นตัวเลขของแถวเอง และชวนให้ดูว่าเป็นเที่ยวเดียวกันไหม",
      pipeline.HALVES_DISAGREE in (wrong["note"] or "") and "105" in wrong["note"] and "100" in wrong["note"],
      wrong["note"])
check("ไม่มีตัวเลขไหนที่อ่านมาถูกแก้", [wrong[k] for k in money] == [105, 100, 0, 5, 130, 25],
      [wrong[k] for k in money])
rounded = stitched(net_earnings=46, base_fare=46, passenger_total=182, grab_commission=137)
check("❗ คู่ที่ถูก ต่างกัน 1 บาทเพราะ Grab ปัดเศษบนสลิป (182 − 137 พิมพ์เป็น 46): ผ่านตามเดิม",
      rounded["check_status"] == "pass" and pipeline.HALVES_DISAGREE not in (rounded["note"] or ""),
      (rounded["check_status"], rounded["note"]))
turbo_ok = stitched(net_earnings=105, base_fare=100, turbo=5, passenger_total=125, grab_commission=25)
check("❗ คู่ที่ถูกและมี turbo (ค่าโดยสาร − ค่าบริการ Grab = ค่ารอบ): ผ่านตามเดิม",
      turbo_ok["check_status"] == "pass", (turbo_ok["check_status"], turbo_ok["note"]))
no_cut = stitched(net_earnings=105, base_fare=100, turbo=5, passenger_total=130)
check("ขาดค่าบริการ Grab ไปหนึ่งตัว: ไม่มีอะไรให้เทียบ ผ่านตามเดิม", no_cut["check_status"] == "pass",
      (no_cut["check_status"], no_cut["note"]))
whole = read(j11, "S__40010001_0.jpg", net_earnings=105, base_fare=100, turbo=5, passenger_total=130,
             grab_commission=25, booking_code="A-HALVESWHOLE001", service_type="Saver Bike")
check("❗ สลิปเต็มใบรูปเดียว ตัวเลขชุดเดียวกัน: ไม่ถูกแตะ",
      whole["check_status"] == "pass" and pipeline.HALVES_DISAGREE not in (whole["note"] or ""),
      (whole["check_status"], whole["note"]))
same_as_base = stitched(net_earnings=105, base_fare=105, turbo=5, passenger_total=130, grab_commission=25)
check("คุณได้รับเท่ากับค่ารอบทั้งที่มี turbo: ไม่ผ่าน และโน้ตบอกว่าครึ่งล่างอาจเป็นของอีกเที่ยว",
      same_as_base["check_status"] != "pass" and pipeline.HALVES_DISAGREE in (same_as_base["note"] or ""),
      (same_as_base["check_status"], same_as_base["note"]))
hidden = stitched(net_earnings=57, base_fare=48, passenger_total=71, grab_commission=14)
check("ส่วนต่างที่อยู่ในค่าโดยสารของครึ่งล่าง (57 แต่ค่ารอบ 48): บนรูปที่ต่อมา ไม่เติม Turbo และไม่ผ่านเอง",
      not hidden["turbo"] and hidden["check_status"] != "pass"
      and pipeline.HALVES_DISAGREE in (hidden["note"] or "") and "ไม่ใช่ Turbo" in hidden["note"],
      (hidden["turbo"], hidden["check_status"], hidden["note"]))

db.auto_approve_job(j11)
after = {k: db.get_trip(t["id"]) for k, t in (("wrong", wrong), ("rounded", rounded), ("turbo_ok", turbo_ok))}
check("❗ รอบอนุมัติอัตโนมัติ: คู่ที่ถูกเข้าไฟล์ คู่ที่สองครึ่งไม่ตรงกันรอคน",
      [after[k]["committed"] for k in ("rounded", "turbo_ok", "wrong")] == [1, 1, 0],
      {k: v["committed"] for k, v in after.items()})
check("คนดูรูปแล้วกดอนุมัติแถวนั้นเองได้",
      "error" not in db.approve_trip(wrong["id"]) and db.get_trip(wrong["id"])["committed"] == 1)

print("\nสรุป:", "ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
