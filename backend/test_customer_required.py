# -*- coding: utf-8 -*-
"""A trip without Passenger Fare never reaches the customer (Fiat 2026-12-06).

The file's Passenger Fare (THB) is the slip's ยอดที่ผู้โดยสารชำระ, and a slip taken with
'ค่าโดยสารของผู้โดยสารทั้งหมด' folded shut does not print it. Nobody approves such a row: not the
round, not อนุมัติทุกแถวที่ตัวเลขผ่าน, not a person's อนุมัติ until the figure is typed. One approved
before the rule goes back to the queue while its week is open; a closed week is never touched. The
close does not lock a week whose file holds one, and the queue takes a week's worth out in one press.

Runs the real round on LocalDrive and a throwaway SQLite."""
import os
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
WORK = tempfile.mkdtemp(prefix="pocr-custreq-")
os.environ["PHOTO_OCR_DATA"] = WORK
os.environ.pop("DATABASE_URL", None)
os.environ["PHOTO_OCR_EXCEL_APPEND"] = "0"          # the cloud app
# the local app's whole-job button writes here if it ever lets a row through: never into the repo
os.environ["PHOTO_OCR_EXCEL"] = os.path.join(WORK, "Rider Trips.xlsx")
sys.path.insert(0, "backend")

from fastapi.testclient import TestClient                       # noqa: E402
from sqlalchemy import insert                                   # noqa: E402

import config                                                   # noqa: E402
import db                                                       # noqa: E402
import free_dup_seats                                           # noqa: E402
import main                                                     # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
config.APP_PASSWORD = ""
config.INGEST_BATCH = False
free_dup_seats.STALE_DAYS = 10 ** 4       # the test weeks must stay open whatever today is
web = TestClient(main.app)
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


W = ("2026-11-30", "2026-12-06")          # open
OLD = ("2026-11-23", "2026-11-29")        # closed below
F = ("2026-12-07", "2026-12-13")          # the bulk 'not used' week
G = ("2026-12-14", "2026-12-20")
n = 0


def rider(name, week=W):
    return db.create_job(name, "Trips", *week, category="2 W Saver")


def trip(jid, **kw):
    """A read slip whose numbers pass and that carries every column; kw takes one away."""
    global n
    n += 1
    row = dict(job_id=jid, file_name=f"{n}.jpg", status="done", committed=0, check_status="pass",
               service_type="Saver Bike", trip_date="2026-12-01", trip_time=f"10:{n:02d}",
               booking_code=f"A-TESTCUSTREQ{n:04d}", base_fare=40 + n, net_earnings=40 + n,
               passenger_total=50 + n, passenger_paid=50 + n, customer_image=f"WK49-{n}.jpg")
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(**{**row, **kw})).inserted_primary_key[0]


def t(tid):
    return db.get_trip(tid)


def queue():
    return {r["id"]: r for r in web.get("/api/review-queue").json()["rows"]}


# --- a. the round ----------------------------------------------------------------------------------
j = rider("สมชาย Win")
folded = trip(j, passenger_paid=None)
paid = trip(j)
zero = trip(j, passenger_paid=0)
db.auto_approve_job(j)
check("❗ a. รอบไม่อนุมัติแถวที่ไม่มี Passenger Fare", t(folded)["committed"] == 0, t(folded)["committed"])
check("a. แถวที่มี Passenger Fare รอบอนุมัติตามปกติ", t(paid)["committed"] == 1)
check("a. ยอด 0 คือมียอด (ผู้โดยสารจ่าย 0) ไม่ใช่ไม่มี", t(zero)["committed"] == 1)
check("a. งานของไรเดอร์ยังรอตรวจ", db.get_job(j)["status"] == "review", db.get_job(j)["status"])

# --- the queue says why ----------------------------------------------------------------------------
q = queue()
check("❗ คิวตรวจบอกเหตุผลของแถวที่ไม่มี Passenger Fare", "Passenger Fare" in (q[folded]["customer_gap"] or ""),
      q[folded].get("customer_gap"))

# --- b. a person's อนุมัติ ------------------------------------------------------------------------
res = web.post(f"/api/trips/{folded}/approve")
check("❗ b. ปุ่มอนุมัติปฏิเสธ พร้อมบอกว่าขาด Passenger Fare",
      res.status_code == 400 and "Passenger Fare" in res.json()["detail"] and t(folded)["committed"] == 0,
      (res.status_code, res.text))
edited = web.patch(f"/api/trips/{folded}", json={"passenger_paid": 61}).json()
check("b. กรอกยอดแล้ว แถวไม่ติดเหตุผลนี้อีก", edited["customer_gap"] is None, edited.get("customer_gap"))
res = web.post(f"/api/trips/{folded}/approve")
check("❗ b. กรอกยอดแล้ว คนอนุมัติได้", res.status_code == 200 and t(folded)["committed"] == 1, res.text)

# --- c. อนุมัติทุกแถวที่ตัวเลขผ่าน --------------------------------------------------------------------
j = rider("สมหญิง Win")
c_folded = trip(j, passenger_paid=None)
c_paid = trip(j)
res = web.post(f"/api/review-queue/approve-passing?job_id={j}").json()
check("❗ c. อนุมัติทุกแถวที่ตัวเลขผ่าน ข้ามแถวที่ไม่มี Passenger Fare",
      t(c_paid)["committed"] == 1 and t(c_folded)["committed"] == 0 and res["ids"] == [c_paid], res)
check("c. บอกว่าเหลือเพราะไม่มี Passenger Fare", res["reasons"] == {"nofare": 1}, res["reasons"])

# the whole-job button of the local app, which writes the workbook
j = rider("สมปอง Win")
l_folded = trip(j, passenger_paid=None)
l_paid = trip(j)
main.config.EXCEL_APPEND = True
res = web.post(f"/api/jobs/{j}/commit")
main.config.EXCEL_APPEND = False
check("❗ ปุ่มอนุมัติทั้งงาน (แอปในเครื่อง) ไม่บันทึก ถ้ามีแถวที่ไม่มี Passenger Fare",
      res.status_code == 400 and "Passenger Fare" in res.json()["detail"]
      and t(l_folded)["committed"] == 0 and t(l_paid)["committed"] == 0, (res.status_code, res.text))

# --- d. rows approved before the rule go back to the queue -----------------------------------------
j = rider("สมศรี Win")
old_j = rider("สมศรี Win", OLD)
back = trip(j, passenger_paid=None, committed=1, auto_approved=1, note="เดิม")
stays = trip(j, committed=1, auto_approved=1)
shut = trip(old_j, passenger_paid=None, committed=1, trip_date="2026-11-24")
db.set_job_status(j, "committed")
db.close_week(*OLD, by="test")
got = db.release_without_customer_fields([W[0], OLD[0]])
check("❗ d. แถวที่อนุมัติไปแล้วแต่ไม่มี Passenger Fare กลับเข้าคิว", got == [(back, j)] and t(back)["committed"] == 0, got)
check("d. โน้ตเดิมยังอยู่ และบอกว่ากลับเข้าคิวเพราะอะไร",
      t(back)["note"].startswith("เดิม | กลับเข้าคิว: ไม่มี Passenger Fare"), t(back)["note"])
check("d. แถวที่มี Passenger Fare ไม่ขยับ", t(stays)["committed"] == 1)
check("❗ d. สัปดาห์ที่ปิดแล้วไม่ถูกแตะ แม้ส่งชื่อสัปดาห์มา", t(shut)["committed"] == 1)
check("d. งานของไรเดอร์กลับมารอตรวจ", db.get_job(j)["status"] == "review", db.get_job(j)["status"])
check("d. แถวนั้นอยู่ในคิวตรวจ", back in queue())
again = db.release_without_customer_fields([W[0], OLD[0]])
check("❗ d. รันซ้ำไม่ทำอะไรเพิ่ม", again == [] and t(back)["note"].count("กลับเข้าคิว") == 1, (again, t(back)["note"]))
db.auto_approve_job(j)
check("d. รอบถัดไปไม่อนุมัติกลับ", t(back)["committed"] == 0)

# the real round does it on its own, for every open week
import ingest                                                   # noqa: E402
from drive_client import LocalDrive                             # noqa: E402

inbox, exports = Path(WORK) / "Inbox", Path(WORK) / "Exports"
inbox.mkdir()
exports.mkdir()
j = rider("สมทรง Win")
in_round = trip(j, passenger_paid=None, committed=1, auto_approved=1)
shut_round = trip(old_j, passenger_paid=None, committed=1, trip_date="2026-11-25")
errs = ingest.run(LocalDrive(inbox), str(inbox), str(exports))
check("❗ d. รอบอ่านรูปดึงแถวที่ไม่มี Passenger Fare กลับเข้าคิวเอง และไม่อนุมัติกลับ",
      t(in_round)["committed"] == 0 and "กลับเข้าคิว" in (t(in_round)["note"] or ""), (errs, t(in_round)))
check("❗ d. รอบอ่านรูปไม่แตะสัปดาห์ที่ปิดแล้ว", t(shut_round)["committed"] == 1)

# --- e. the close does not lock a week whose file holds one ----------------------------------------
import carry_back, carry_excess, close_week as cw, move_staged, rehome_by_service, roster, week_audit, week_phase3  # noqa: E401,E402

C = ("2026-12-21", "2026-12-27")
cj = db.create_job("สมใจ Win", "Trips", *C, category="2 W Saver")
filed = [trip(cj, committed=1, trip_date="2026-12-22", customer_image=f"WK52-{i}.jpg") for i in (1, 2)]
filed_folded = trip(cj, committed=1, trip_date="2026-12-23", passenger_paid=None, customer_image="WK52-3.jpg")


class FakeDrive:
    def ensure_folder(self, *_a):
        return "audit-folder"

    def upload_xlsx(self, *_a):
        return "audit-file"


def done(argv=None, *a, **k):
    return 0


rehome_by_service.main = carry_excess.main = carry_back.main = move_staged.main = week_phase3.main = done
ingest.export_only = lambda *a, **k: (0, [])
week_audit.pictures_on_drive = lambda *a: {"2 W Saver": {"WK52-1.jpg", "WK52-2.jpg", "WK52-3.jpg"}}
week_audit.build_xlsx = lambda *a: b"xlsx"
roster._drive = lambda: FakeDrive()
cw.week_folder = lambda *a: "Week 21-27 Dec"

run = db.create_close_run(*C, "apply")
cw.Runner(run, *C, "apply").go()
r = db.get_close_run(run)
lock = next(s for s in r["steps"] if s["key"] == "lock")
check("❗ e. ไฟล์มีแถวที่ไม่มี Passenger Fare → ทำครบแต่ไม่ติดป้ายปิด",
      not db.week_closed(C[0]) and lock["status"] == "skipped" and "ไม่มี Passenger Fare 1" in lock["summary"],
      (r["status"], lock, r.get("message")))
rows = week_audit.week_rows(*C)
check("e. รายงานตรวจสัปดาห์ลิสต์แถวนั้นในชีตของมัน",
      [x["id"] for x in week_audit.audit(rows)["ไม่มี Passenger Fare"]] == [filed_folded])
db.update_trip(filed_folded, {"passenger_paid": 70})
run = db.create_close_run(*C, "apply")
cw.Runner(run, *C, "apply").go()
check("e. ได้ยอดครบแล้ว ปิดสัปดาห์ได้", db.week_closed(C[0]), db.get_close_run(run).get("message"))

# --- f. the bulk 'not used' for one week -----------------------------------------------------------
fj = rider("สมพร Win", F)
gj = rider("สมพร Win", G)
f1 = trip(fj, passenger_paid=None, trip_date="2026-12-08", note="เดิม")
f2 = trip(fj, passenger_paid=None, trip_date=None)                  # no date either: still this chip
f3 = trip(fj, passenger_paid=None, trip_date="2026-12-09", check_status="fail")   # numbers first
f4 = trip(fj, trip_date="2026-12-10")
g1 = trip(gj, passenger_paid=None, trip_date="2026-12-15")
res = web.post(f"/api/review-queue/not-used-nofare?week={F[0]}")
body = res.json()
check("❗ f. กดครั้งเดียว เอาออกทุกแถวของสัปดาห์ที่รอแค่ Passenger Fare",
      res.status_code == 200 and sorted(body["ids"]) == sorted([f1, f2])
      and t(f1)["status"] == t(f2)["status"] == "voided", (res.status_code, body))
check("f. แถวยังอยู่ และโน้ตบอกว่าเอาออกเพราะไม่มี Passenger Fare",
      t(f1)["note"] == f"{db.NOT_USED}: ไม่มี Passenger Fare | เดิม", t(f1)["note"])
check("f. แถวที่ตัวเลขไม่ลงตัวยังรอคนแก้ตัวเลขก่อน", t(f3)["status"] == "done")
check("f. แถวที่มียอดครบไม่ถูกแตะ", t(f4)["status"] == "done" and t(f4)["committed"] == 0)
check("❗ f. สัปดาห์อื่นไม่ถูกแตะ", t(g1)["status"] == "done")
check("f. เอากลับเข้าคิวได้จากงานที่ไม่ได้ใช้", db.restore_discarded(f1) and t(f1)["status"] == "done")
waiting_old = trip(old_j, passenger_paid=None, trip_date="2026-11-26")
res = web.post(f"/api/review-queue/not-used-nofare?week={OLD[0]}")
check("❗ f. สัปดาห์ที่ปิดแล้ว ปุ่มนี้ไม่แตะ", res.status_code == 409 and t(waiting_old)["status"] == "done",
      (res.status_code, t(waiting_old)["status"]))

# --- the refill from earlier weeks never copies one ------------------------------------------------
import fill_from_past                                           # noqa: E402

past = db.create_job("สมบัติ Win", "Trips", "2026-11-02", "2026-11-08", category="2 W Saver")
p_paid = trip(past, committed=1, trip_date="2026-11-03")
p_folded = trip(past, committed=1, trip_date="2026-11-04", passenger_paid=None)
cands = fill_from_past.candidates(W[0], "2 W Saver")
check("❗ เติมจากสัปดาห์เก่าไม่หยิบแถวที่ไม่มี Passenger Fare (สำเนาจะถูกอนุมัติ)",
      p_paid in cands and p_folded not in cands)

print("\nผ่านทั้งหมด ✅" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
