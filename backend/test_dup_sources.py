# -*- coding: utf-8 -*-
"""The งานซ้ำ tab says which week and which album each album's repeats came from, and the parts
always add up to the album's own ซ้ำ in the report above."""
import json
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
os.environ["PHOTO_OCR_DATA"] = tempfile.mkdtemp(prefix="pocr-dupsrc-")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, "backend")
sys.modules["numpy"] = None                                     # Render has no OCR stack

from sqlalchemy import insert                                   # noqa: E402

import accounting                                               # noqa: E402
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


W49, W50, W51, W52 = "2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"
ENDS = {W49: "2026-12-06", W50: "2026-12-13", W51: "2026-12-20", W52: "2026-12-27"}
RIDER = "ไรเดอร์ห้ามหลุด"
JOB = {w: db.create_job(RIDER, "Trips", w, end, category="4 W Standard") for w, end in ENDS.items()}

PLOY, TAE, MEEN = "4W Ploy 5งาน 1Dec", "4W Tae 12 งาน 15Dec", "4W Meen 7 งาน 15Dec"
COPIED, CARRIED, ONLY_COPIES = "4W Aun 3งาน 16Dec", "4W Loli 9 งาน 8Dec", "4W Vee ส่งใหม่ 17Dec"
seq = iter(range(1000, 9000))


def trip(week, album, code=None, **kw):
    name = kw.pop("name", None) or f"{album}_{next(seq)}+{next(seq)}_฿80.jpg"
    row = {"status": "done", "committed": 1, "base_fare": 80, "net_earnings": 80, "service_type": "Standard Car", **kw}
    with db.engine.begin() as c:
        return c.execute(insert(db.trips).values(job_id=JOB[week], file_name=name, source_album=album,
                                                 booking_code=code, **row)).inserted_primary_key[0]


def repeat(week, album, of=None, code=None, **kw):
    return trip(week, album, code, status="duplicate", committed=0, duplicate_of=of, **kw)


def copies(album, of_album, n, name="{}.jpg", same_as="x{}.jpg", week=W51):
    db.record_skipped_copies([
        {"ref": f"{album}|{of_album}|{week}|{i}", "week_from": week, "album": album, "file_name": name.format(i),
         "drive_id": f"d{i}", "same_as": f"{of_album}/{same_as.format(i)}" if of_album else same_as.format(i),
         "same_as_album": of_album, "kind": "สำเนา"} for i in range(n)])


# the trips already counted
ploy = [trip(W49, PLOY, f"A-TESTPLOY00000{i}") for i in range(3)]
nameless = trip(W50, None, "A-TESTNONE000001", name="S__900_0.jpg")      # an old row: only a rider's folder
tae = trip(W51, TAE, "A-TESTTAE0000001")
meen = trip(W51, MEEN, "A-TESTMEEN000001")
loli = trip(W50, CARRIED, "A-TESTLOLI000001", name="S__700_0.jpg")

# Tae's album of WK51 repeats every way there is
repeat(W51, TAE, ploy[0])
repeat(W51, TAE, code="A-TESTPLOY000001")                       # found by its code, not by duplicate_of
repeat(W51, TAE, meen)
repeat(W51, TAE, tae)
repeat(W51, TAE, nameless)
repeat(W51, TAE, code="A-TESTGONE000001")                       # no such trip anywhere
trip(W51, None, "A-TESTNONE000002", name="S__901_0.jpg")
for i, code in enumerate(("A-TESTMEEN000001", "A-TESTNONE000002")):
    db.log_action(action="trip.delete", target=f"trip:{900 + i}", status=200, detail={"row": {
        "job_id": JOB[W51], "file_name": f"{TAE}_{i}+{i + 5}_฿80.jpg", "source_album": TAE, "booking_code": code,
        "base_fare": 80}})
trip(W52, TAE, "A-TESTTAE0000002")                              # the part the pool sent on to WK52
repeat(W52, TAE, ploy[2])
copies(TAE, TAE, 4)

# Aun's copies: five halves from two albums are three trips
trip(W51, COPIED, "A-TESTAUN0000001")
copies(COPIED, COPIED, 2)
copies(COPIED, TAE, 3)

# Loli's album was first filed in WK50, so that week's report holds what repeats in WK51
for i in range(2):
    repeat(W51, CARRIED, ploy[i])
copies(CARRIED, CARRIED, 1, name="S__700_{}.jpg", same_as="S__700_0.jpg")   # of a whole slip: one trip
copies(ONLY_COPIES, TAE, 2)                                     # nothing of it was ever filed

web = TestClient(main.app)
res = web.get(f"/api/accounting/albums?week={W51}")
rep = res.json()
albums = {x["album"]: x for g in rep["admins"] for x in g["albums"]}


def sources(album):
    return {(s["week"], s["album"], s["same"], s["copy"]): s["trips"] for s in albums[album].get("sources", [])}


t = sources(TAE)
check("❗ ซ้ำข้ามสัปดาห์ บอกวีคและอัลบั้มของใบเดิม (2 แถวของ WK51 + 1 แถวที่ไปลง WK52)",
      t.get((W49, PLOY, False, False)) == 3, t)
check("❗ ซ้ำกับอัลบั้มอื่นในวีคเดียวกัน รวมแถวที่คนเคยกดลบ", t.get((W51, MEEN, False, False)) == 2, t)
check("ซ้ำในอัลบั้มเดียวกัน", t.get((W51, TAE, True, False)) == 1, t)
check("❗ ใบเดิมไม่มีชื่ออัลบั้ม → รู้วีค แต่อัลบั้มเป็น null (แถวซ้ำ และแถวที่คนเคยกดลบ)",
      (t.get((W50, None, False, False)), t.get((W51, None, False, False))) == (1, 1), t)
check("❗ หาใบเดิมไม่เจอ → null ทั้งคู่", t.get((None, None, False, False)) == 1, t)
check("รูปไฟล์เดียวกันเป็นรูปครึ่ง 4 รูป = 2 งาน", t.get((W51, TAE, True, True)) == 2, t)
check("มีแค่เจ็ดที่มานี้", len(t) == 7 and albums[TAE]["dup"] == 11, (albums[TAE]["dup"], t))
check("❗ เรียงวีคที่ซ้ำมากสุดก่อน แล้วอัลบั้มที่มากสุดก่อน",
      [(s["week"], s["trips"]) for s in albums[TAE].get("sources", [])]
      == [(W51, 2), (W51, 2), (W51, 1), (W51, 1), (W49, 3), (W50, 1), (None, 1)], albums[TAE].get("sources"))

a = sources(COPIED)
check("❗ รูปไฟล์เดียวกันจากสองอัลบั้ม จำนวนคี่ แบ่งแล้วยังรวมได้เท่าเดิม (5 รูปครึ่ง = 3 งาน)",
      a == {(None, TAE, False, True): 2, (W51, COPIED, True, True): 1} and albums[COPIED]["dup"] == 3, a)
check("อัลบั้มที่ไม่มีงานซ้ำ ไม่มีที่มา", albums[MEEN]["dup"] == 0 and albums[MEEN].get("sources") == [], albums[MEEN])
check("❗ ทุกอัลบั้ม ที่มารวมกันเท่ากับช่องซ้ำ", all(sum(s["trips"] for s in x.get("sources", [])) == x["dup"]
                                                      for x in albums.values()), albums)

carried = {c["album"]: c for c in rep.get("carried", [])}
c = carried.get(CARRIED, {})
check("❗ อัลบั้มที่รายงานวีคก่อนถือไว้ แยกบอกใน carried พร้อมวีคนั้น",
      (c.get("dup"), c.get("first_week"), c.get("admin")) == (3, W50, "Loli") and CARRIED not in albums, carried)
check("ที่มาของอัลบั้มที่ยกมา รวมกันเท่ากับยอดซ้ำของมัน",
      {(s["week"], s["album"], s["copy"]): s["trips"] for s in c.get("sources", [])}
      == {(W49, PLOY, False): 2, (W51, CARRIED, True): 1}, c)
check("อัลบั้มที่มีแต่รูปไฟล์ซ้ำ ไม่เคยลงงาน → ไม่มีวีคของรายงาน",
      (carried.get(ONLY_COPIES, {}).get("dup"), carried.get(ONLY_COPIES, {"first_week": 0})["first_week"]) == (1, None), carried)
check("❗ ยอดรวมของรายงานไม่นับอัลบั้มที่ยกมา", rep["total"]["dup"] == sum(x["dup"] for x in albums.values()) == 14,
      rep["total"])
check("❗ ชื่อไรเดอร์ไม่หลุดไปในที่มา", RIDER not in json.dumps(
    [x["sources"] for x in [*albums.values(), *rep["carried"]]], ensure_ascii=False))

plain = accounting.album_report(accounting.build(W51, ENDS[W51]))
stripped = {k: v for k, v in rep.items() if k != "carried"}
stripped["admins"] = [{**g, "albums": [{k: v for k, v in x.items() if k != "sources"} for x in g["albums"]]}
                      for g in rep["admins"]]
check("❗ ช่องเดิมทั้งหมดของรายงานไม่เปลี่ยน", {**stripped, "made_at": ""} == {**plain, "made_at": ""})
w50 = web.get(f"/api/accounting/albums?week={W50}").json()
held = next(x for g in w50["admins"] for x in g["albums"] if x["album"] == CARRIED)
check("❗ รายงานวีคก่อนนับยอดเดียวกันนั้นไว้แล้ว", held["dup"] == 3 and w50.get("carried") == [], (held, w50.get("carried")))

wk = web.get(f"/api/duplicates/week?week={W51}").json()
weeks = {p["code"]: p.get("twin_week") for p in wk["removed"] if p["album"] == TAE and p["code"]}
check("❗ การ์ดคู่บอกวีคของใบเดิม", weeks == {"A-TESTPLOY000001": W49, "A-TESTGONE000001": None}, weeks)

print("\nผ่านทั้งหมด" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
