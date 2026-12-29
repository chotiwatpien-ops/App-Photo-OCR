# -*- coding: utf-8 -*-
"""Correct a figure the reader got wrong on a few named rows — only where the row still holds
the value a person saw when deciding the fix.

W34 #8725 (กฤษณชัย): the slip prints ค่าโดยสารพื้นฐาน 99 and คุณได้รับ ฿104 (99 + a ฿5 turbo), the
row says base 0 (Fiat 2026-09-23). A fix names the row, the field, what the row holds now and
what it should hold; a row that no longer holds the old value is left alone and reported, so a
fix written against yesterday's data cannot overwrite today's. The note says who changed what.

    python fix_rows.py --fix "8725 base_fare 0 99" --why "ค่ารอบอ่านพลาด: สลิปพิมพ์ 99"          # report
    python fix_rows.py --fix "8725 base_fare 0 99" --why "..." --apply

A text field takes its words joined by '_': "11373 service_type Standard_Bike Standard_Car" — the
car slips whose chip reads 'Standard | Women driver' came back as Standard Bike (W34/W35,
2026-09-27) and were counted as bikes.

A booking code is named by the letters that are wrong, never whole: "8725 booking_code 0K OK".
The repo is public and so are its workflow logs, so nothing here prints a code either.
"""
import argparse
import re
import sys

from sqlalchemy import select

import db


TEXT_FIELDS = {"service_type"}
CODE = "booking_code"
FULL_CODE = re.compile(r"A-[A-Z0-9]{14}")


def parse(spec):
    """'8725 base_fare 0 99; 8726 turbo None 5' → [(8725, 'base_fare', 0.0, 99.0), ...]"""
    out = []
    for part in [p for p in spec.split(";") if p.strip()]:
        tid, field, old, new = part.split()
        empty = lambda v: v.lower() in ("none", "null", "-")
        if field == CODE:
            val = str.upper
        elif field in TEXT_FIELDS:
            val = lambda v: None if empty(v) else v.replace("_", " ")
        else:
            val = lambda v: None if empty(v) else float(v)
        out.append((int(tid), field, val(old), val(new)))
    return out


def same(cur, old):
    """An empty field and a 0 are the same thing to a person reading the file."""
    if isinstance(old, str):
        return (cur or "").strip() == old
    if not old:
        return not cur
    return cur is not None and abs(cur - old) < 0.005


def corrected_code(row, old, new):
    """(the row's code with `old` replaced by `new`, None) or (None, why not)."""
    code = row.get(CODE) or ""
    if old in new and new in code:
        return None, "แก้ไปแล้ว"
    if code.count(old) != 1:
        return None, f"รหัสในแถวมี {old} อยู่ {code.count(old)} ที่ ต้องมีที่เดียว"
    fixed = code.replace(old, new)
    if not FULL_CODE.fullmatch(fixed):
        return None, "แก้แล้วไม่เป็นรหัสเต็ม (A- ตามด้วยตัวอักษรหรือตัวเลข 14 ตัว)"
    with db.engine.begin() as c:
        twin = c.execute(select(db.trips.c.id).where(
            db.trips.c.booking_code == fixed, db.trips.c.status == "done", db.trips.c.id != row["id"])).scalar()
    return (None, f"แก้แล้วตรงกับ #{twin} — เป็นงานเดียวกัน ให้กดไม่ใช้งานนี้แทน") if twin else (fixed, None)


def plan(fixes):
    """([(fix, what the row holds now, "ok" or why not, the value to write)], rows by id)"""
    ids = [f[0] for f in fixes]
    with db.engine.begin() as c:
        rows = {r["id"]: dict(r) for r in c.execute(select(db.trips).where(db.trips.c.id.in_(ids))).mappings().all()}
    out = []
    for fix in fixes:
        tid, field, old, new = fix
        if field != CODE and field not in db.TRIP_EDITABLE:
            out.append((fix, None, f"แก้ช่อง {field} ไม่ได้", None))
            continue
        r = rows.get(tid)
        if r is None:
            out.append((fix, None, "ไม่พบแถว", None))
            continue
        if field == CODE:
            value, why = corrected_code(r, old, new)
            if sum(f[:2] == (tid, CODE) for f in fixes) > 1:
                why = "แก้รหัสได้ครั้งละหนึ่งจุดต่อแถว"
            out.append((fix, old, why or "ok", value))
            continue
        cur = r.get(field)
        out.append((fix, cur, "ok" if same(cur, old) else f"ค่าในแถวตอนนี้คือ {cur} ไม่ใช่ {old}", new))
    return out, rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="แก้ตัวเลขที่อ่านผิดในแถวที่ระบุ (เช็กค่าเดิมก่อนเขียน)")
    ap.add_argument("--fix", required=True, help="'id field ค่าเดิม ค่าใหม่' คั่นหลายรายการด้วย ;")
    ap.add_argument("--why", required=True, help="เหตุผล — ลงในโน้ตของแถว")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    db.init_db()
    fixes = parse(a.fix)
    result, rows = plan(fixes)
    for (tid, field, _old, new), cur, why, _value in result:
        print(f"  #{tid} {field}: {cur} → {new}  [{why}]")
    good = [(f, rows[f[0]], value) for f, _cur, why, value in result if why == "ok"]
    if not a.apply:
        print(f"\n(รายงานอย่างเดียว — แก้ได้ {len(good)} จาก {len(result)} · ใส่ --apply เพื่อเขียนจริง)")
        return 0
    for (tid, field, old, new), r, value in good:
        show = lambda v: "ว่าง" if v is None else (v if isinstance(v, str) else f"{v:g}")
        note = f"แก้ {field} {show(old)} → {show(new)}: {a.why}"
        r["note"] = f"{note} | {r['note']}" if r.get("note") else note
        db.update_trip(tid, {field: value, "note": r["note"]})
    print(f"\n✓ แก้แล้ว {len(good)} แถว · ข้าม {len(result) - len(good)}")
    return 0 if len(good) == len(result) else 1


if __name__ == "__main__":
    sys.exit(main())
