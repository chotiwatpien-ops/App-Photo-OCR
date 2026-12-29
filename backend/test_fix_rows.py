# -*- coding: utf-8 -*-
"""Fix rows can correct a booking code the reader got wrong, without ever printing one: the workflow
log of a public repo is public (Fiat 2026-12-30). The codes here are made up."""
import contextlib
import io
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-fix-rows-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert                                    # noqa: E402

import config                                                    # noqa: E402
import db                                                        # noqa: E402
import fix_rows                                                  # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
ok = True


def check(name, cond, got=None):
    global ok
    print("✅" if cond else "✗", name, "" if cond else f"→ {got}")
    ok = ok and cond


job = db.create_job("ไรเดอร์ก Win", "Trips", "2026-12-14", "2026-12-20", category="2 W Standard")
later = db.create_job("ไรเดอร์ข Win", "Trips", "2026-12-21", "2026-12-27", category="2 W Standard")


def row(code, job_id=job, **k):
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(
            **{**dict(job_id=job_id, file_name="x.jpg", status="done", committed=0, trip_date="2026-12-16",
                      base_fare=34.0, net_earnings=39.0, booking_code=code, note="เดิม"), **k})
        ).inserted_primary_key[0]


def run(fix, apply=True):
    """(exit code, what the log shows)"""
    out = io.StringIO()
    out.reconfigure = lambda **_k: None
    with contextlib.redirect_stdout(out):
        rc = fix_rows.main(["--fix", fix, "--why", "ดูจากรูป", *(["--apply"] if apply else [])])
    return rc, out.getvalue()


def code(tid):
    return db.get_trip(tid)["booking_code"]


SHORT, FULL = "A-TEST1SPGX2ZAV", "A-TEST1RSPGX2ZAV"        # the reader dropped the R
a = row(SHORT)
rc, log = run(f"{a} booking_code SPG RSPG", apply=False)
check("รายงานอย่างเดียวไม่เขียน", rc == 0 and code(a) == SHORT, (rc, code(a)))
rc, log2 = run(f"{a} booking_code SPG RSPG")
t = db.get_trip(a)
check("แก้เฉพาะตัวที่ผิด ได้รหัสครบ", rc == 0 and t["booking_code"] == FULL, (rc, t["booking_code"]))
check("ลงโน้ตว่าแก้อะไร และโน้ตเดิมอยู่", "SPG → RSPG" in t["note"] and t["note"].endswith("เดิม"), t["note"])
check("ช่องอื่นไม่เปลี่ยน", (t["base_fare"], t["net_earnings"], t["committed"]) == (34, 39, 0), t)
rc, log3 = run(f"{a} booking_code SPG RSPG")
check("รันซ้ำไม่แก้ซ้อน", rc == 1 and code(a) == FULL, (rc, code(a)))

b = row("A-TEST2SPGX2ZAV")
rc, log4 = run(f"{b} booking_code QQQ RSPG")
check("ไม่มีตัวเดิมในรหัส → ไม่แก้", rc == 1 and code(b) == "A-TEST2SPGX2ZAV", (rc, code(b)))
twice = row("A-SPGSPGX2ZAVVV")
rc, _ = run(f"{twice} booking_code SPG RSPG")
check("ตัวเดิมมีสองที่ → ไม่เดา", rc == 1 and code(twice) == "A-SPGSPGX2ZAVVV", (rc, code(twice)))
rc, _ = run(f"{b} booking_code SPG RRSPG")
check("รหัสใหม่ยาวผิด → ไม่แก้", rc == 1 and code(b) == "A-TEST2SPGX2ZAV", (rc, code(b)))
rc, _ = run(f"{b} booking_code SPG R-PG")
check("รหัสใหม่มีอักขระแปลก → ไม่แก้", rc == 1 and code(b) == "A-TEST2SPGX2ZAV", (rc, code(b)))
rc, _ = run(f"{b} booking_code T2S T2RS; {b} booking_code ZAV ZZAV")
check("สองจุดในแถวเดียวไม่ทับกัน", rc == 1 and code(b) == "A-TEST2SPGX2ZAV", (rc, code(b)))
empty = row(None)
rc, _ = run(f"{empty} booking_code SPG RSPG")
check("แถวที่ไม่มีรหัส → ไม่แก้ ไม่ล้ม", rc == 1 and code(empty) is None, (rc, code(empty)))

for name, there in (("สัปดาห์เดียวกัน", job), ("สัปดาห์อื่น", later)):
    n = 3 if there == job else 4
    counted = row(f"A-TEST{n}RSPGX2ZAV", job_id=there, committed=1)
    again = row(f"A-TEST{n}SPGX2ZAV")
    rc, seen = run(f"{again} booking_code SPG RSPG")
    check(f"รหัสที่แก้แล้วตรงกับงานที่มีอยู่ ({name}) → ไม่แก้ และบอกเลขแถว",
          rc == 1 and code(again) == f"A-TEST{n}SPGX2ZAV" and f"#{counted}" in seen, seen)

everything = log + log2 + log3 + log4 + seen
check("ไม่มีรหัสเต็มในรายงาน", not any(c in everything for c in ("TEST1", "TEST2", "TEST4")), everything)
two = row("A-TEST5SPGX2ZAV", bonus=None)
rc, _ = run(f"{two} booking_code SPG RSPG; {two} bonus None 5")
t = db.get_trip(two)
check("แก้รหัสกับยอดพร้อมกัน โน้ตครบทั้งสอง",
      rc == 0 and t["bonus"] == 5 and "RSPG" in t["note"] and "bonus" in t["note"], t["note"])
check("หน้าเว็บยังแก้รหัสตรงๆ ไม่ได้", "booking_code" not in db.TRIP_EDITABLE)

print("\nทั้งหมดผ่าน" if ok else "\nมีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
