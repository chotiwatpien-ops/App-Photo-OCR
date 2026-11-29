# -*- coding: utf-8 -*-
"""Take back the trips a pool run built out of two halves that do not belong together.

Run 7 paired an album Ops had only uploaded a third of. With most partners missing, the matcher
reached for whatever half carried the same fare and glued halves 8 to 52 pictures apart. Riders
send the two shots back to back, so the distance between them is the tell — and it is written
into the stitched file's own name ('…_8+29_฿56.jpg').

These rows cannot be repaired by hand. The picture is two different trips, so the booking code,
date and distance come from one and the passenger fare from the other; correcting the numbers
would invent a trip that never happened. And the real trip behind each half is already in the
database from the later run over the complete upload.

Nothing is deleted. The stitched picture moves to a holding folder beside the week, and the row
is parked as 'voided' with its note saying why — db.restore_voided() puts one back.

    python void_pool_pairs.py --run 7                 # report only
    python void_pool_pairs.py --run 7 --apply         # do it
    python void_pool_pairs.py --scan-week 'Week 7-13 Sep' --files 'a.jpg|b.jpg' --apply
"""
import argparse
import re
import sys
from collections import defaultdict

import audit_pool_run as audit
import config
import db

HOLD_DIR = "_ทิ้ง-จับคู่ผิด"


def drive_id(source_url):
    """'https://drive.google.com/file/d/<id>/view?usp=…' -> '<id>'."""
    m = re.search(r"/d/([^/?]+)", source_url or "")
    return m.group(1) if m else ((source_url or "").rstrip("/").split("/")[-1] or None)


def scan_week(week_name, min_distance, apply_it):
    """Judge the stitched pictures already sitting in a week's rider folders, by name alone.

    Backfill moved 150 of them out of the group folders and into riders, where the next round
    will read them — and they were made by pool runs older than every pairing fix. The distance
    between the two halves is in the file's own name, so a bad pair can be found and pulled
    before it is ever read, without OCR, a model call or a database row to undo."""
    import roster
    drive = roster._drive()
    inbox = config.DRIVE_INBOX_FOLDER_ID
    week = next((f for f in drive.list_folders(inbox) if f["name"].strip() == week_name.strip()), None)
    if week is None:
        print(f"✗ ไม่พบสัปดาห์ {week_name!r} ใน Inbox")
        return 1
    found, far = 0, []
    for cat in drive.list_folders(week["id"]):
        if cat["name"].strip().lower() in ("pool", "กอง") or cat["name"].lstrip().startswith("_"):
            continue
        for rider in drive.list_folders(cat["id"]):
            for img in drive.list_images(rider["id"]):
                d = audit.digits(img["name"])
                if d is None:
                    continue
                found += 1
                gap = abs(d[0] - d[1])
                if gap >= min_distance:
                    far.append((gap, cat["name"], rider["name"], img["name"], img["id"]))
    print(f"{week_name}: รูปที่ต่อแล้วในโฟลเดอร์ไรเดอร์ {found} ใบ")
    print(f"  ครึ่งบน/ครึ่งล่างห่างกันตั้งแต่ {min_distance} ใบ: {len(far)} ใบ"
          + ("  ← น่าสงสัยว่าจับผิดคู่" if far else "  ✓ ติดกันหมด"))
    for gap, cat, rider, name, _ in sorted(far, reverse=True)[:40]:
        print(f"    ห่าง {gap:>3}  {cat}/{rider}/{name}")
    if not far:
        return 0
    if not apply_it:
        print("\n(รายงานอย่างเดียว — ใส่ --apply เพื่อย้ายออกไปพักไว้)")
        return 0
    hold = drive.ensure_folder(week["id"], HOLD_DIR)
    n = 0
    for _gap, _cat, _rider, name, fid in far:
        try:
            drive.move_file(fid, hold)
            n += 1
        except Exception as e:                                    # noqa: BLE001
            print(f"  ⚠ ย้ายไม่สำเร็จ {name}: {str(e)[:80]}")
    print(f"\nย้ายไป {week_name}/{HOLD_DIR}/ แล้ว {n} ใบ (ไม่ได้ลบ) — "
          f"รอบถัดไปจะไม่อ่านมันเข้าฐานข้อมูล")
    from sqlalchemy import select
    with db.engine.begin() as c:                      # any of them already read? park those too
        ids = [r[0] for r in c.execute(select(db.trips.c.id).where(
            db.trips.c.file_name.in_([f[3] for f in far]),
            db.trips.c.status != "voided")).all()]
    if ids:
        db.void_trips(ids, "ทิ้ง: คู่ผิด (ตรวจจากระยะห่างในชื่อไฟล์)")
        print(f"และพักแถวที่เคยอ่านไปแล้ว {len(ids)} แถว")
    return 0


STITCHED = re.compile(r"^(?P<album>.+)_(?P<top>[^_+]+)\+(?P<bottom>[^_+]+)_฿[\d.]+\.\w+$")


def return_halves(drive, week_id, names, apply_it):
    """Put the two originals behind each named stitched picture back into their album's pool.

    Joining a pair moves both originals to Pool/_ใช้แล้ว/<album>/, and the pool's forced pairs
    take only halves still sitting in the album, so a wrong pair could be voided but its halves
    never paired again. Each name carries its album and both half tags; a half is found by the
    same tag the name was built from. Returns how many halves were (or would be) moved back."""
    from pool_names import half_tag
    pool = next((f for f in drive.list_folders(week_id)
                 if f["name"].strip().lower() in ("pool", "กอง")), None)
    if pool is None:
        print("  ⚠ ไม่พบโฟลเดอร์ Pool ของสัปดาห์นี้ คืนครึ่งรูปไม่ได้")
        return 0
    groups = [g for g in drive.list_folders(pool["id"]) if not g["name"].startswith("_")]
    used = next((f for f in drive.list_folders(pool["id"]) if f["name"] == "_ใช้แล้ว"), None)
    back = 0
    for n in names:
        m = STITCHED.match(n)
        if not m:
            print(f"  ⚠ {n}: อ่านชื่ออัลบั้มกับครึ่งรูปจากชื่อไฟล์ไม่ได้")
            continue
        album = m["album"]
        home = next((a for g in groups for a in drive.list_folders(g["id"]) if a["name"] == album), None)
        kept = next((a for a in drive.list_folders(used["id"]) if a["name"] == album), None) if used else None
        if home is None or kept is None:
            print(f"  ⚠ {n}: ไม่พบอัลบั้ม {album!r} ในกอง หรือใน _ใช้แล้ว")
            continue
        originals = {half_tag(img["name"]): img for img in drive.list_images(kept["id"])}
        for tag in (m["top"], m["bottom"]):
            img = originals.get(tag)
            if img is None:
                print(f"    ครึ่ง {tag}: ไม่อยู่ใน _ใช้แล้ว/{album} (อาจคืนไปแล้ว)")
                continue
            print(f"    ครึ่ง {tag}: {img['name']} → คืนเข้า {album}")
            if apply_it:
                drive.move_file(img["id"], home["id"])
            back += 1
    return back


def void_files(week_name, names, why, apply_it, halves_back=False):
    """Take back exactly the stitched pictures named, and nothing a rule would add to them.

    A distance cannot pick a wrong pair out on its own. W37 held three wrong pairs at 29 million,
    52 and 50 pictures apart, and a correct ฿90 pair at 75, both halves shot at 21:51 — any line
    drawn through the distance voids a real trip or keeps a wrong one. Someone opened the pictures
    and knows which ones; this takes those names, and only inside the week they belong to, because
    a stitched name can come round again in another week's album."""
    import ingest
    import roster
    from sqlalchemy import select
    names = [n.strip() for n in names if n and n.strip()]
    rng = ingest.parse_range(week_name)
    if not names or not rng:
        print(f"✗ ต้องมีชื่อไฟล์ และชื่อสัปดาห์ที่อ่านวันที่ได้ (ได้ {week_name!r})")
        return 1
    d1, d2 = (d.isoformat() for d in rng)
    drive = roster._drive()
    week = next((f for f in drive.list_folders(config.DRIVE_INBOX_FOLDER_ID)
                 if f["name"].strip() == week_name.strip()), None)
    if week is None:
        print(f"✗ ไม่พบสัปดาห์ {week_name!r} ใน Inbox")
        return 1
    pictures = []
    for cat in drive.list_folders(week["id"]):
        if cat["name"].strip().lower() in ("pool", "กอง") or cat["name"].lstrip().startswith("_"):
            continue
        for rider in drive.list_folders(cat["id"]):
            pictures += [(cat["name"], rider["name"], img) for img in drive.list_images(rider["id"])
                         if img["name"] in names]
    with db.engine.begin() as c:
        rows = [dict(r) for r in c.execute(
            select(db.trips.c.id, db.trips.c.file_name, db.trips.c.status, db.trips.c.committed,
                   db.jobs.c.driver_name)
            .select_from(db.trips.join(db.jobs, db.trips.c.job_id == db.jobs.c.id))
            .where(db.trips.c.file_name.in_(names), db.trips.c.status != "voided",
                   db.jobs.c.date_from == d1, db.jobs.c.date_to == d2)).mappings().all()]
    print(f"{week_name}: สั่งเอาออก {len(names)} ไฟล์ · เหตุผล: {why}")
    for n in names:
        here = [p for p in pictures if p[2]["name"] == n]
        mine = [r for r in rows if r["file_name"] == n]
        print(f"  {n}")
        print("    รูป: " + (", ".join(f"{cat}/{rider}" for cat, rider, _ in here) or "ไม่เจอในโฟลเดอร์ไรเดอร์"))
        print("    แถว: " + (", ".join(f"#{r['id']} {r['driver_name']} {r['status']}"
                                     + (" ลงไฟล์แล้ว" if r["committed"] else "") for r in mine)
                            or "ไม่เจอแถวที่ยังไม่ถูกพักในสัปดาห์นี้"))
    if halves_back:
        print("\nคืนครึ่งรูปเข้าอัลบั้มในกอง ให้จับคู่ใหม่ได้:")
        return_halves(drive, week["id"], names, False)
    if not apply_it:
        print("\n(รายงานอย่างเดียว — ยังไม่ได้แตะอะไร · ติ๊กทำจริงเพื่อย้ายรูปและพักแถว)")
        return 0
    if halves_back:
        print(f"\nคืนครึ่งรูปแล้ว {return_halves(drive, week['id'], names, True)} ใบ")
    moved = 0
    if pictures:
        hold = drive.ensure_folder(week["id"], HOLD_DIR)
        for _cat, _rider, img in pictures:
            try:
                drive.move_file(img["id"], hold)
                moved += 1
            except Exception as e:                                # noqa: BLE001
                print(f"  ⚠ ย้ายไม่สำเร็จ {img['name']}: {str(e)[:80]}")
    n = db.void_trips([r["id"] for r in rows], f"ทิ้ง: สั่งเอาออกรายไฟล์ — {why}")
    print(f"\nย้ายรูปไป {week_name}/{HOLD_DIR}/ แล้ว {moved} ใบ (ไม่ได้ลบ) · พักแถว {n} แถว "
          f"— ไฟล์ส่งงานเขียนใหม่เองรอบหน้า · กู้คืนได้ด้วย db.restore_voided(id)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="เอาแถวที่เกิดจากคู่ผิดของ pool run ออก (ไม่ลบ)")
    ap.add_argument("--run", type=int, help="เลข pool run (ไม่ต้องใส่ถ้า --release-only)")
    ap.add_argument("--min-distance", type=int, default=audit.FAR + 1,
                    help=f"ห่างกันตั้งแต่กี่ใบถึงถือว่าผิดคู่ (ค่าเริ่มต้น {audit.FAR + 1})")
    ap.add_argument("--apply", action="store_true", help="ทำจริง (ไม่ใส่ = รายงานอย่างเดียว)")
    ap.add_argument("--keep-images", action="store_true", help="ไม่ต้องย้ายรูปบน Drive")
    ap.add_argument("--release-only", action="store_true",
                    help="ไม่พักแถวใหม่ แค่ปลดธงซ้ำของแถวที่ชี้ไปหาแถวที่พักไปแล้ว")
    ap.add_argument("--scan-week", default="",
                    help="ตรวจไฟล์ที่ต่อแล้วในโฟลเดอร์ไรเดอร์ของสัปดาห์นี้ จากชื่อไฟล์ (ยังไม่ต้องอ่าน)")
    ap.add_argument("--files", default="",
                    help="ชื่อไฟล์ที่ต่อแล้วที่จะเอาออก คั่นด้วย | (ต้องใส่ --scan-week ด้วย)")
    ap.add_argument("--why", default="คู่ผิด (เปิดดูรูปแล้ว)", help="เหตุผลที่บันทึกลงโน้ตของแถว")
    ap.add_argument("--return-halves", action="store_true",
                    help="คืนครึ่งรูปทั้งสองใบของแต่ละไฟล์จาก Pool/_ใช้แล้ว กลับเข้าอัลบั้ม (ใช้กับ --files)")
    a = ap.parse_args(argv)
    db.init_db()

    if a.files:
        return void_files(a.scan_week, a.files.split("|"), a.why, a.apply, a.return_halves)

    if a.release_only:
        n = db.release_dup_flags_pointing_at_voided()
        print(f"ปลดธงซ้ำให้ {n} แถวที่ชี้ไปหาแถวที่ถูกพักไว้แล้ว — กลับไปเข้าเส้นทางอนุมัติปกติ")
        return 0
    if a.scan_week:
        return scan_week(a.scan_week, a.min_distance, a.apply)
    if not a.run:
        ap.error("ต้องระบุ --run, --scan-week หรือ --release-only")

    r = audit.resolve(a.run, far=a.min_distance - 1)
    if r is None:
        print(f"✗ ไม่พบ pool run #{a.run}")
        return 1
    rows = r["far_rows"]
    print(f"pool run #{a.run} · {r['run']['week']} · {r['run']['started_at']}")
    print(f"  คู่ที่ห่างกันตั้งแต่ {a.min_distance} ใบขึ้นไป: {len(r['far'])} ไฟล์ → {len(rows)} แถว")
    if not rows:
        print("  ไม่มีอะไรต้องทำ")
        return 0

    st = defaultdict(int)
    for t in rows:
        st[(t.get("status"), t.get("check_status"), bool(t.get("committed")))] += 1
    print(f"\n{'สถานะ':<12}{'ผลตรวจเลข':<12}{'ลงไฟล์แล้ว':<12}{'แถว':>5}")
    for (s, cs, com), n in sorted(st.items(), key=lambda kv: -kv[1]):
        print(f"{str(s):<12}{str(cs):<12}{('ใช่' if com else 'ยัง'):<12}{n:>5}")
    sent = [t for t in rows if t.get("committed")]
    print(f"\nในนั้นอยู่ในไฟล์ส่งลูกค้าแล้ว {len(sent)} แถว — เอาออกแล้วไฟล์จะถูกเขียนใหม่เองรอบหน้า")

    print(f"\n{'ห่าง':>5}  {'ไรเดอร์':<22}{'ผลตรวจ':<8}{'ไฟล์'}")
    for t in sorted(rows, key=lambda t: -t["distance"]):
        print(f"{t['distance']:>5}  {str(t.get('driver_name'))[:22]:<22}"
              f"{str(t.get('check_status')):<8}{t['file_name']}")

    if not a.apply:
        print("\n(รายงานอย่างเดียว — ยังไม่ได้แตะอะไร · ใส่ --apply เพื่อทำจริง)")
        return 0

    moved = 0
    if not a.keep_images:
        import roster
        drive = roster._drive()
        inbox = config.DRIVE_INBOX_FOLDER_ID
        week = next((f for f in drive.list_folders(inbox)
                     if f["name"].strip() == (r["run"]["week"] or "").strip()), None)
        if week is None:
            print(f"⚠ ไม่พบโฟลเดอร์สัปดาห์ {r['run']['week']!r} — ข้ามการย้ายรูป แถวยังเอาออกตามปกติ")
        else:
            hold = drive.ensure_folder(week["id"], HOLD_DIR)
            for t in rows:
                fid = drive_id(t.get("source_url"))
                if not fid:
                    continue
                try:
                    drive.move_file(fid, hold)
                    moved += 1
                except Exception as e:                            # noqa: BLE001
                    print(f"  ⚠ ย้ายไม่สำเร็จ {t['file_name']}: {str(e)[:80]}")
            print(f"\nย้ายรูปไป {r['run']['week']}/{HOLD_DIR}/ แล้ว {moved} ไฟล์ (ไม่ได้ลบ)")

    why = f"ทิ้ง: คู่ผิดจาก pool run #{a.run} (ครึ่งบน/ครึ่งล่างคนละเที่ยว)"
    n = db.void_trips([t["id"] for t in rows], why)
    print(f"เอาออกจากคิวตรวจและไฟล์ส่งงาน {n} แถว — แถวยังอยู่ กู้คืนได้ด้วย db.restore_voided(id)")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
