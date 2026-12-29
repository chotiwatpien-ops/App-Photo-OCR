# -*- coding: utf-8 -*-
"""The ingest round itself stops a week at target: the surplus, its slips and its customer pictures
end in next week, and the round after changes nothing (Fiat 2026-12-29).

Runs the real ingest.run with a target of 2 on a Drive held in memory and a throwaway SQLite."""
import hashlib
import io
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")
WORK = tempfile.mkdtemp(prefix="pocr-settle-round-")
os.environ["PHOTO_OCR_DATA"] = WORK
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")

from openpyxl import load_workbook                              # noqa: E402
from PIL import Image                                            # noqa: E402
from sqlalchemy import insert, select                            # noqa: E402

import config                                                    # noqa: E402
import db                                                        # noqa: E402
import file_after_read as far                                    # noqa: E402
import free_dup_seats                                            # noqa: E402
import ingest                                                    # noqa: E402
import move_staged                                               # noqa: E402
import pipeline                                                  # noqa: E402
import settle_weeks                                              # noqa: E402

assert "sqlite" in config.DATABASE_URL, config.DATABASE_URL
db.init_db()
free_dup_seats.STALE_DAYS = 10 ** 4        # the test weeks stay open whatever today is
config.WEEKLY_TARGET_PER_GROUP = 2
config.POOL_STAGE = True
config.INGEST_BATCH = False
ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


class MemoryDrive:
    """A picture keeps its id when it moves, as on Google Drive (a LocalDrive id is its path)."""

    def __init__(self):
        self.folders, self.files, self.n = {}, {}, 0

    def _id(self):
        self.n += 1
        return f"id{self.n}"

    def list_folders(self, parent):
        now = datetime.now(timezone.utc).isoformat()
        return [{"id": i, "name": n, "mtime": now} for i, (p, n) in self.folders.items() if p == parent]

    def ensure_folder(self, parent, name):
        found = next((i for i, v in self.folders.items() if v == (parent, name)), None)
        if found is None:
            found = self._id()
            self.folders[found] = (parent, name)
        return found

    def list_images(self, parent):
        return [{"id": i, "name": n, "mime": "image/jpeg", "url": None}
                for i, (p, n, _b) in self.files.items() if p == parent]

    def upload_file(self, parent, name, data, _mime):
        """A second file of the same name takes the first one's place, as DriveClient's does."""
        i = next((f for f, (p, n, _b) in self.files.items() if (p, n) == (parent, name)), None) or self._id()
        self.files[i] = (parent, name, data)
        return i

    create_file = upload_file

    def upload_xlsx(self, parent, name, data):
        return self.upload_file(parent, name, data, "")

    def download(self, fid):
        return self.files[fid][2]

    def md5(self, fid):
        return hashlib.md5(self.files[fid][2]).hexdigest()

    def file_meta(self, fid):
        return {"id": fid, "parents": [(self.folders.get(fid) or self.files[fid])[0]]}

    def move_file(self, fid, dest):
        assert dest in self.folders, dest
        self.files[fid] = (dest, *self.files[fid][1:])

    def path(self, fid):
        node, parts = self.files[fid][0], []
        while node in self.folders:
            node, name = self.folders[node]
            parts.append(name)
        return "/".join(reversed(parts))


W51, W52 = ("2026-12-14", "2026-12-20"), ("2026-12-21", "2026-12-27")
drive = MemoryDrive()
inbox, exports = drive.ensure_folder("root", "Inbox"), drive.ensure_folder("root", "Exports")
config.DRIVE_INBOX_FOLDER_ID, config.DRIVE_EXPORTS_FOLDER_ID = inbox, exports
week = {w: drive.ensure_folder(inbox, n) for w, n in ((W51, "Week 14-20 Dec"), (W52, "Week 21-27 Dec"))}
db.name_pool_load([(n, "2W", "Win") for n in ("ไรเดอร์ก", "ไรเดอร์ข", "ไรเดอร์ค")])


def slip(i):
    out = io.BytesIO()
    Image.new("RGB", (720, 1560), (30 * i, 250 - 25 * i, 90 + 15 * i)).save(out, "JPEG")
    return out.getvalue()


def add(job, folder, i, svc, committed, day):
    with db.engine.begin() as c:
        tid = c.execute(insert(db.trips).values(
            job_id=job, file_name=f"{i}.jpg", kind="full", status="done", service_type=svc, committed=committed,
            net_earnings=100 + i, base_fare=100 + i, passenger_paid=120 + i, check_status="pass", trip_date=day,
            trip_time=f"0{i}:00", booking_code=hashlib.sha1(str(i).encode()).hexdigest()[:14].upper())).inserted_primary_key[0]
        c.execute(insert(db.ingested_files).values(
            drive_id=drive.upload_file(folder, f"{i}.jpg", slip(i), "image/jpeg"), name=f"{i}.jpg", job_id=job,
            trip_id=tid, ingested_at="2026-12-29"))
    return tid


rider_dir = drive.ensure_folder(drive.ensure_folder(week[W51], "2 W Saver"), "01 ไรเดอร์ก Win")
rider = db.create_job("ไรเดอร์ก Win", "Trips", *W51, category="2 W Saver", drive_folder_id=rider_dir)
hold_dir = drive.ensure_folder(week[W51], far.HOLDING_DIR)
hold = db.create_job(far.HOLDING_RIDER, "Trips", *W51, drive_folder_id=hold_dir)
for i in (1, 2):                                                    # the group is full
    add(rider, rider_dir, i, "Saver Bike", 1, "2026-12-15")
staged = [add(hold, hold_dir, 4, "Saver Bike", 0, "2026-12-16")]    # read, and no room for it
standard = [add(hold, hold_dir, i, "Standard Bike", 0, "2026-12-15") for i in (5, 6, 7)]


def no_reading(*_a, **_k):
    raise AssertionError("ห้ามอ่านรูปใหม่")


pipeline.extractor.extract_image = no_reading


def rows():
    with db.engine.begin() as c:
        out = {r["id"]: dict(r) for r in c.execute(
            select(db.trips.c.id, db.trips.c.file_name, db.trips.c.status, db.trips.c.committed, db.trips.c.trip_date,
                   db.trips.c.customer_image, db.jobs.c.date_from, db.jobs.c.driver_name)
            .select_from(db.trips.join(db.jobs, db.jobs.c.id == db.trips.c.job_id))).mappings()}
        pic = dict(c.execute(select(db.ingested_files.c.trip_id, db.ingested_files.c.drive_id)).all())
    for i, r in out.items():
        r["folder"] = drive.path(pic[i])
    return out


def shown(label):
    return sorted(n for f, (_p, n, _b) in drive.files.items()
                  if drive.path(f).startswith(f"Exports/{label}/") and "/_" not in drive.path(f))


errs = ingest.run(drive, inbox, exports)
r = rows()
check("รอบวิ่งจบ ไม่มีข้อผิดพลาด", errs == 0, errs)
check("❗ วีค 51: Saver 2 · Standard 2 พอดีเป้า ไม่มีงานค้าง",
      db.week_group_counts(*W51) == {"2 W Saver": 2, "2 W Standard": 2} and not far.staged_rows(*W51),
      (db.week_group_counts(*W51), far.staged_rows(*W51)))
check("❗ วีค 52 ได้ Saver 1 · Standard 1 และอนุมัติในรอบเดียวกัน",
      db.week_group_counts(*W52) == {"2 W Saver": 1, "2 W Standard": 1}, db.week_group_counts(*W52))
check("งาน Standard ที่อยู่ต่อคืองานที่วิ่งก่อน", [r[i]["date_from"] for i in standard] == [W51[0], W51[0], W52[0]])
check("❗ สลิปของงานที่ย้ายอยู่ในโฟลเดอร์วีค 52",
      all(r[i]["folder"].startswith("Inbox/Week 21-27 Dec/2 W ") for i in (staged[0], standard[2])),
      [r[i]["folder"] for i in (staged[0], standard[2])])
check("รูปส่งลูกค้าครบทุกงาน อยู่วีคเดียวกับงาน",
      all(shown(lb) == sorted(x["customer_image"] or "?" for x in r.values() if x["date_from"] == w[0])
          for lb, w in (("2026-W51", W51), ("2026-W52", W52))), (shown("2026-W51"), shown("2026-W52")))

# a person approved one more, and a round before this rule already delivered it: its picture and its
# line in the week's Excel are W51's (the two Saver trips over target on 2026-12-29)
def excel_rows(label):
    data = next(b for p, n, b in drive.files.values() if n == f"Rider Trips {label} Phase 3.xlsx")
    return sum(any(v not in (None, "") for v in row) for row in load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True))


def phase3():
    return {lb: excel_rows(lb) for lb in ("2026-W51", "2026-W52")}


config.WEEKLY_TARGET_PER_GROUP = 3
extra = add(rider, rider_dir, 3, "Saver Bike", 1, "2026-12-17")
_real = settle_weeks.settle, move_staged.fill_earlier
settle_weeks.settle = lambda *_a, **_k: {"weeks": set(), "jobs": set(), "stuck": {}, "issues": []}
move_staged.fill_earlier = lambda *_a, **_k: set()
ingest.run(drive, inbox, exports)
settle_weeks.settle, move_staged.fill_earlier = _real
config.WEEKLY_TARGET_PER_GROUP = 2
old_pic, before = rows()[extra]["customer_image"], phase3()
check("ตั้งต้น: งานที่เกินมีรูปส่งลูกค้าและอยู่ใน Excel ของวีค 51 แล้ว", old_pic in shown("2026-W51"), shown("2026-W51"))
errs = ingest.run(drive, inbox, exports)
r = rows()
after = phase3()
check("❗ Excel วีค 51 ลดลง 1 แถว วีค 52 เพิ่ม 1 แถว",
      (after["2026-W51"] - before["2026-W51"], after["2026-W52"] - before["2026-W52"]) == (-1, 1), (before, after))
check("❗ รูปส่งลูกค้าเดิมไม่ค้างในโฟลเดอร์วีค 51", old_pic not in shown("2026-W51"), shown("2026-W51"))
check("❗ คนกดอนุมัติเกินเป้า: รอบถัดไปยกงานไปวีค 52 พร้อมสลิปและรูปส่งลูกค้า",
      errs == 0 and r[extra]["date_from"] == W52[0] and r[extra]["folder"].startswith("Inbox/Week 21-27 Dec/")
      and r[extra]["customer_image"] in shown("2026-W52") and db.week_group_counts(*W51)["2 W Saver"] == 2,
      (errs, r[extra]))
errs = ingest.run(drive, inbox, exports)
check("❗ รอบถัดไปไม่มีอะไรขยับ", errs == 0 and rows() == r)
left = [i["key"] for i in db.list_ingest_issues() if not i.get("resolved_at")]
check("ไม่มีเรื่องค้างในรายการปัญหา", not [k for k in left if k.split(":")[0] in ("staged", "target", "settle")], left)

shutil.rmtree(WORK, ignore_errors=True)
print("\nผ่านทั้งหมด ✅" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
