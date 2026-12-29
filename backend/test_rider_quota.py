# -*- coding: utf-8 -*-
"""Nobody holds more than their weekly 21, whichever way a trip reaches them (Fiat 2026-12-30: a rider
with 21 trips in W52 was carried one more from W51 and stood at 22)."""
import hashlib
import os
import sys
import tempfile
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-rider-quota-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from sqlalchemy import insert, select                            # noqa: E402

import carry_back                                                # noqa: E402
import carry_excess                                              # noqa: E402
import close_week                                                # noqa: E402
import config                                                    # noqa: E402
import db                                                        # noqa: E402
import file_after_read as far                                    # noqa: E402
import free_dup_seats                                            # noqa: E402
import rider_quota                                               # noqa: E402
import settle_weeks                                              # noqa: E402
from memory_drive import MemoryDrive                             # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
free_dup_seats.STALE_DAYS = 10 ** 5
Q = config.EXPECTED_TRIPS_PER_WEEK
W51, W52 = ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27")
FOLDER = {W51: "Week 14-20 Dec", W52: "Week 21-27 Dec"}
SERVICE = {"2 W Saver": "Saver Bike", "2 W Standard": "Standard Bike"}
A, B, C = "ไรเดอร์ก Win", "ไรเดอร์ข Win", "ไรเดอร์ค Win"
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


def world(target, held, names=(A, B, C)):
    """held: [(week, group, rider, trips)] approved trips, each with its slip on Drive."""
    config.WEEKLY_TARGET_PER_GROUP = target
    with db.engine.begin() as c:
        for t in reversed(db.meta.sorted_tables):
            c.execute(t.delete())
    d = MemoryDrive()
    weeks = {w: d.ensure_folder("inbox", n) for w, n in FOLDER.items()}
    config.DRIVE_EXPORTS_FOLDER_ID = d.ensure_folder("exports", "Export Pic")
    db.name_pool_load([(n.rsplit(" ", 1)[0], "2W", "Win") for n in names])
    n = 0
    for week, group, rider, many in held:
        gdir = d.ensure_folder(weeks[week], group)
        folder = d.ensure_folder(gdir, f"{len(d.list_folders(gdir)) + 1:02d} {rider}")
        job = db.create_job(rider, "Trips", *week, category=group, drive_folder_id=folder)
        for i in range(many):
            n += 1
            add(d, job, folder, n, week, group, day=i % 7)
    return d


def add(d, job, folder, n, week, group, day=0, status="done", committed=1):
    with db.engine.begin() as c:
        tid = c.execute(insert(db.trips).values(
            job_id=job, file_name=f"{n}.jpg", kind="full", status=status, committed=committed,
            service_type=SERVICE[group], base_fare=100 + n, net_earnings=100 + n, passenger_paid=120 + n,
            check_status="pass", trip_date=f"{week[0][:8]}{int(week[0][8:]) + day:02d}", trip_time=f"{n % 24:02d}:00",
            booking_code=hashlib.sha1(str(n).encode()).hexdigest()[:14].upper())).inserted_primary_key[0]
        c.execute(insert(db.ingested_files).values(
            drive_id=d.upload_file(folder, f"{n}.jpg", b"", ""), name=f"{n}.jpg", job_id=job, trip_id=tid,
            ingested_at="2026-12-29"))
    return tid


def rows():
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(t.id, t.status, t.committed, t.trip_date, t.note, t.booking_code, j.date_from, j.date_to,
                   j.category, j.driver_name, j.drive_folder_id, db.ingested_files.c.drive_id)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id)
                         .join(db.ingested_files, db.ingested_files.c.trip_id == t.id))
            .order_by(t.id)).mappings()]


def held_by(week):
    return Counter(r["driver_name"] for r in rows() if r["date_from"] == week[0] and r["status"] == "done")


def sound(d, many):
    """Every trip still there once, dated in its week, its slip in its rider's folder."""
    rs = rows()
    return (len(rs) == many and len({r["booking_code"] for r in rs}) == many
            and all(r["date_from"] <= r["trip_date"] <= r["date_to"] for r in rs)
            and all(d.files[r["drive_id"]][0] == r["drive_folder_id"] for r in rs))


def settle(d):
    return settle_weeks.settle(d, "inbox", lambda js: [db.auto_approve_job(j) for j in js], log=lambda *_: None)


def where():
    return [(r["id"], r["date_from"], r["driver_name"], r["category"]) for r in rows()]


# --- carried out: the rider already has a full next week --------------------------------------------
d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q), (W52, "2 W Saver", B, 3)])
config.WEEKLY_TARGET_PER_GROUP = 5
excess = carry_excess.excess_rows(*W51, 5)[0]
moved = excess["2 W Saver"][0][0]["id"]
carry_excess.carry(d, "inbox", *W51, excess, log=lambda *_: None)
check(f"❗ ยกงานไปหาไรเดอร์ที่เต็ม {Q} แล้ว: ไม่มีใครเกิน", max(held_by(W52).values()) <= Q, dict(held_by(W52)))
check("งานนั้นไปอยู่กับคนที่ยังว่างในกลุ่มเดียวกัน", held_by(W52)[B] == 4, dict(held_by(W52)))
check("ไม่มีงานหายหรือซ้ำ วันที่อยู่ในวีค รูปอยู่กับเจ้าของใหม่", sound(d, 6 + Q + 3))
check("หมายเหตุบอกว่าเปลี่ยนชื่อจากใครเพราะอะไร",
      A in next(r["note"] for r in rows() if r["id"] == moved), [r["note"] for r in rows() if r["id"] == moved])

d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, 10), (W52, "2 W Standard", A, Q - 10)])
carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, 5)[0], log=lambda *_: None)
check("❗ นับ Saver กับ Standard รวมกัน", max(held_by(W52).values()) <= Q and sound(d, 6 + Q), dict(held_by(W52)))

d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q - 1)])
carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, 5)[0], log=lambda *_: None)
check("คนเดิมยังว่างหนึ่งที่: งานยังเป็นของคนเดิม", held_by(W52) == {A: Q}, dict(held_by(W52)))

# --- nobody left to take it -------------------------------------------------------------------------
d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q)], names=(A,))
config.WEEKLY_TARGET_PER_GROUP = 100      # next week has room for the work, not for the rider
real, carry_excess_target = carry_excess.excess_rows, 5
try:
    carry_excess.carry(d, "inbox", *W51, real(*W51, carry_excess_target)[0], log=lambda *_: None)
    said = ""
except RuntimeError as e:
    said = str(e)
check("❗ ไม่มีใครว่างเลย: งานอยู่ที่เดิมพร้อมรูป และบอกเหตุผล",
      held_by(W51)[A] == 6 and held_by(W52) == {A: Q} and "ไม่เหลือที่นั่ง" in said and sound(d, 6 + Q), said)

# --- brought back: the rider's own week filled up meanwhile -------------------------------------------
d = world(Q + 3, [(W51, "2 W Saver", A, Q), (W51, "2 W Saver", B, 4)])
carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, Q + 3)[0], log=lambda *_: None)
gone = next(r for r in rows() if r["date_from"] == W52[0])
left_job = next(j for j in db.jobs_by_week()[W51] if j["driver_name"] == gone["driver_name"])
for k in range(Q - held_by(W51)[gone["driver_name"]]):      # their seat is taken by new work
    add(d, left_job["id"], left_job["drive_folder_id"], 900 + k, W51, "2 W Saver")
many = len(rows())
week_id = next(f["id"] for f in d.list_folders("inbox") if f["name"] == FOLDER[W51])
carry_back.apply(d, week_id, None, *W51, "2 W Saver", carry_back.candidates(*W51, "2 W Saver"), log=lambda *_: None)
check(f"❗ ดึงงานกลับมาหาไรเดอร์ที่เต็ม {Q} แล้ว: ไม่มีใครเกิน", max(held_by(W51).values()) <= Q, dict(held_by(W51)))
check("งานกลับมาวีคเดิมครบ รูปและวันที่ถูก", not held_by(W52) and sound(d, many), (dict(held_by(W52)), len(rows())))

# --- there and back through another rider -------------------------------------------------------------
d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q), (W52, "2 W Saver", B, 3)])
carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, 5)[0], log=lambda *_: None)
week_id = next(f["id"] for f in d.list_folders("inbox") if f["name"] == FOLDER[W51])
carry_back.apply(d, week_id, None, *W51, "2 W Saver", carry_back.candidates(*W51, "2 W Saver"), log=lambda *_: None)
check("ยกไปแล้วเปลี่ยนชื่อ พอดึงกลับได้ชื่อเดิมคืน", held_by(W51) == {A: 6} and sound(d, 6 + Q + 3), dict(held_by(W51)))

# --- a whole round: whatever put them over, the round evens it out -------------------------------------
d = world(100, [(W52, "2 W Saver", A, Q + 1), (W52, "2 W Standard", B, 15)])
res = settle(d)
check("❗ ไรเดอร์ที่เกินอยู่ก่อนแล้ว: รอบถัดไปย้ายส่วนเกินไปคนที่ว่าง",
      held_by(W52) == {A: Q, B: 16} and sound(d, Q + 1 + 15) and not res["issues"], (dict(held_by(W52)), res["issues"]))
check("งานยังอยู่กลุ่มเดิม และสัปดาห์นั้นจะได้ Excel ใหม่",
      Counter(r["category"] for r in rows()) == {"2 W Saver": Q + 1, "2 W Standard": 15} and W52 in res["weeks"])
before = where()
res = settle(d)
check("❗ รันซ้ำ ไม่มีงานไหนขยับ", where() == before and not res["weeks"], res["weeks"])

d = world(5, [(W51, "2 W Saver", A, 7), (W52, "2 W Saver", A, Q), (W52, "2 W Saver", B, Q), (W52, "2 W Saver", C, 1)])
config.WEEKLY_TARGET_PER_GROUP = 5
excess_ids = {r["id"] for r, _j in carry_excess.excess_rows(*W51, 5)[0]["2 W Saver"]}
carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, 5)[0], log=lambda *_: None)
check("ยกสองงานพร้อมกัน ทั้งคู่ไปหาคนที่ว่าง", held_by(W52)[C] == 3 and held_by(W51) == {A: 5}, dict(held_by(W52)))

# --- a parked repeat put back after its seat was given away ---------------------------------------------
d = world(100, [(W52, "2 W Saver", A, Q), (W52, "2 W Saver", B, 2)])
job = next(j for j in db.jobs_by_week()[W52] if j["driver_name"] == A)
back = add(d, job["id"], job["drive_folder_id"], 990, W52, "2 W Saver", status="duplicate", committed=0)
db.restore_discarded(back)
settle(d)
check("❗ กดกู้คืนงานให้ไรเดอร์ที่เต็มแล้ว: รอบถัดไปหาคนว่างให้", max(held_by(W52).values()) <= Q
      and sum(held_by(W52).values()) == Q + 3 and sound(d, Q + 3), dict(held_by(W52)))

# --- nobody has room in the round either ----------------------------------------------------------------
d = world(100, [(W52, "2 W Saver", A, Q + 1)], names=(A,))
res = settle(d)
check("❗ เกินอยู่แล้วและไม่มีใครว่าง: ขึ้นเป็นปัญหาในหน้าเว็บ งานไม่ขยับ",
      any(k == f"quota:{W52[0]}" and A in msg for k, _kind, msg in res["issues"]) and held_by(W52) == {A: Q + 1},
      res["issues"])

# --- a closed week is left as delivered ------------------------------------------------------------------
d = world(100, [(W51, "2 W Saver", A, Q + 1), (W51, "2 W Saver", B, 1)])
db.close_week(*W51, by="test")
before = where()
settle(d)
check("❗ สัปดาห์ที่ปิดแล้ว ไม่แตะแม้มีคนเกิน", where() == before)

# --- Ops allowed more than 21 for one round (W39): later rounds do not undo it ------------------------------
d = world(100, [(W52, "2 W Saver", A, Q + 1), (W52, "2 W Saver", B, 1)])
config.WEEK_QUOTA = {"2 W Saver": Q + 2}
settle(d)
config.WEEK_QUOTA = {}
before = where()
settle(d)
check("❗ โควตาพิเศษที่สั่งไว้หนึ่งรอบ รอบปกติถัดไปไม่รื้อ", where() == before and held_by(W52)[A] == Q + 1, dict(held_by(W52)))


# --- found by the review of 2026-12-30 ---------------------------------------------------------------------
def break_once(owner, name):
    """The next call fails, as a dropped connection does; the ones after it work."""
    real = getattr(owner, name)

    def once(*a, **k):
        setattr(owner, name, real)
        raise RuntimeError("หลุดกลางทาง")
    setattr(owner, name, once)


def attempt(fn, *a, **k):
    try:
        fn(*a, **k)
        return ""
    except RuntimeError as e:
        return str(e)


def carry_out(d, target):
    return attempt(lambda: carry_excess.carry(d, "inbox", *W51, carry_excess.excess_rows(*W51, target)[0],
                                              log=lambda *_: None))


def bring_back(d):
    wid = next(f["id"] for f in d.list_folders("inbox") if f["name"] == FOLDER[W51])
    return attempt(carry_back.apply, d, wid, None, *W51, "2 W Saver", carry_back.candidates(*W51, "2 W Saver"),
                   log=lambda *_: None)


def job_in(week, rider, group="2 W Saver"):
    return next(j for j in db.jobs_by_week()[week] if j["driver_name"] == rider and j["category"] == group)


def set_rows(ids, **fields):
    with db.engine.begin() as c:
        c.execute(db.trips.update().where(db.trips.c.id.in_(ids)).values(**fields))


d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q - 1)], names=(A,))
break_once(db, "move_trips_to_job")
first, second = carry_out(d, 5), carry_out(d, 5)
check("❗ ฐานข้อมูลหลุดหลังย้ายรูปไปแล้ว: รอบถัดไปลงได้ รูปของงานเองไม่กินที่นั่งตัวเอง",
      first and not second and held_by(W52) == {A: Q} and sound(d, 5 + Q), (first, second, dict(held_by(W52))))

d = world(Q, [(W51, "2 W Saver", A, Q), (W51, "2 W Saver", B, 1)])
carry_out(d, Q)
break_once(db, "move_trips_to_job")
bring_back(d)
bring_back(d)
check("❗ ขาดึงกลับหลุดกลางทาง: รอบถัดไปรูปกับแถวอยู่คนเดียวกัน", not held_by(W52) and sound(d, Q + 1)
      and max(held_by(W51).values()) <= Q, dict(held_by(W51)))

d = world(100, [(W52, "2 W Saver", A, Q + 1), (W52, "2 W Saver", B, Q - 1)], names=(A, B))
break_once(db, "move_trips_to_job")
res = settle(d)
check("เกลี่ยงานหลุดกลางทาง: รูปกลับไปอยู่กับแถว และบอกในหน้าเว็บ", res["issues"] and sound(d, 2 * Q), res["issues"])
res = settle(d)
check("❗ รอบถัดไปเกลี่ยต่อจนครบ", held_by(W52) == {A: Q, B: Q} and not res["issues"] and sound(d, 2 * Q),
      (dict(held_by(W52)), res["issues"]))

d = world(100, [(W52, "2 W Saver", A, Q - 1), (W52, "2 W Saver", B, 2)])
j = job_in(W52, A)
halves = [add(d, j["id"], j["drive_folder_id"], 991, W52, "2 W Saver", committed=0),
          add(d, j["id"], j["drive_folder_id"], 992, W52, "2 W Saver", status="pending", committed=0)]
set_rows(halves[:1], kind="top")
set_rows(halves[1:], kind="bottom")
settle(d)
check("❗ รูปครึ่งบน/ล่างที่ยังไม่จับคู่ ไม่ถูกแยกจากกัน",
      {r["driver_name"] for r in rows() if r["id"] in halves} == {A})

d = world(100, [(W52, "2 W Saver", A, Q - 1), (W52, "2 W Saver", B, 2)])
j = job_in(W52, A)
for k in range(3):
    add(d, j["id"], j["drive_folder_id"], 993 + k, W52, "2 W Saver", status="error", committed=0)
set_rows([r["id"] for r in rows() if r["driver_name"] == A and r["status"] == "done"][1:], status="error", committed=0)
res = settle(d)
check("เกินเพราะรูปที่อ่านไม่สำเร็จ: ไม่เงียบ", any(k == f"quota:{W52[0]}" for k, _t, _m in res["issues"]), res["issues"])

d = world(5, [(W51, "2 W Saver", B, 6), (W52, "2 W Saver", A, Q), (W52, "2 W Saver", B, Q)], names=(A, B))
fid = job_in(W52, A)["drive_folder_id"]
group_dir, label = d.folders[fid]
d.folders[fid] = (d.ensure_folder(group_dir, "Admin X"), label)
said = carry_out(d, 5)
check("❗ ชื่อที่เต็มแล้วแต่โฟลเดอร์อยู่ผิดที่ ไม่ถูกจับมาใช้เป็นชื่อใหม่", max(held_by(W52).values()) <= Q and said,
      dict(held_by(W52)))

d = world(100, [(W52, "2 W Saver", A, Q + 1), (W52, "2 W Saver", B, 1)])
set_rows([r["id"] for r in rows()], customer_image="x.jpg")
config.WEEK_QUOTA = {"2 W Saver": Q + 2}
settle(d)
config.WEEK_QUOTA = {}
check("รอบแรกที่สั่งโควตาพิเศษ ไม่เขียนทับแถวใคร", not any(r["note"] for r in rows()))
config.WEEK_QUOTA = {"2 W Saver": Q}
settle(d)
config.WEEK_QUOTA = {}
check("สั่งรอบใหม่ด้วยโควตาปกติ แก้ค่าที่เคยใส่ผิดได้", max(held_by(W52).values()) <= Q, dict(held_by(W52)))

d = world(5, [(W51, "2 W Saver", A, 6), (W52, "2 W Saver", A, Q - 1), (W52, "2 W Saver", B, 3)])
carry_out(d, 5)
carried = max(r["id"] for r in rows() if carry_back.carried_note(*W52) in (r["note"] or ""))
j = job_in(W52, A)
extra = add(d, j["id"], j["drive_folder_id"], 995, W52, "2 W Saver")
set_rows([r["id"] for r in rows() if r["id"] != carried and r["driver_name"] == A], customer_image="y.jpg")
settle_target, config.WEEKLY_TARGET_PER_GROUP = config.WEEKLY_TARGET_PER_GROUP, 100
rider_quota.even(d, "inbox", *W52, log=lambda *_: None)
bring_back(d)
config.WEEKLY_TARGET_PER_GROUP = settle_target
check("งานที่ยกไปแล้วถูกเกลี่ยต่อ พอดึงกลับยังได้เจ้าของเดิม", held_by(W51) == {A: 6}, dict(held_by(W51)))

d = world(100, [(W51, "2 W Saver", A, Q + 1), (W51, "2 W Saver", B, 1)])
quota = next(c for c in close_week.preflight(*W51)["checks"] if c["key"] == "quota")
check("❗ ปิดสัปดาห์: มีคนเกินโควตา ปุ่มปิดไม่ให้ผ่าน และบอกว่าใคร", quota["level"] == "block" and not quota["ok"]
      and A in quota["detail"], quota)
settle(d)
quota = next(c for c in close_week.preflight(*W51)["checks"] if c["key"] == "quota")
check("หลังรอบถัดไปเกลี่ยแล้ว ข้อนี้ผ่าน", quota["ok"], quota)

print("\n" + ("ผ่านทั้งหมด ✅" if ok else "มีข้อที่ไม่ผ่าน ✗"))
sys.exit(0 if ok else 1)
