# -*- coding: utf-8 -*-
"""What the customer's first screen shows for one week — the 'ภาพรวม' tab (redesign 2026-10).

Counted by Service Type, the way the customer counts, and split by where each trip stands:
in the file, waiting for a person, read and waiting to be filed, or still being read. Then what
to do next, in the order it should be done, so someone opening the app for the first time is not
left to work that out.

The figure against the target is approved trips only, the same as สรุปงาน and ปิดสัปดาห์: W51 said
"เกินเป้า 56" here and "ขาด 514" there (Fiat 2026-12-29). What is on its way in only lowers how many
pictures to ask for. A row not read yet has no Service Type; it is placed by its folder's group,
as the pool placed it.
"""
from datetime import datetime, timedelta

from sqlalchemy import select

import config
import db
from pipeline import CATEGORY_SERVICE, car_is_standard

SERVICES = ("Saver Bike", "Standard Bike", "Standard Car")
GROUP_OF = {"Saver Bike": "2 W Saver", "Standard Bike": "2 W Standard", "Standard Car": "4 W Standard"}
ROUND_MINUTE = 23            # ingest.yml asks at xx:23 every hour; round_gate decides


def _service(row):
    svc = (row["service_type"] or "").strip() or CATEGORY_SERVICE.get((row["category"] or "").strip(), "")
    svc = car_is_standard(svc) if svc else ""
    return svc if svc in SERVICES else None


def week_rows(d_from, d_to):
    t, j = db.trips.c, db.jobs.c
    with db.engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(t.id, t.status, t.committed, t.service_type, t.trip_date, t.check_status,
                   t.duplicate_of, t.booking_code, j.category, j.driver_name)
            .select_from(db.trips.join(db.jobs, j.id == t.job_id))
            .where(j.date_from == d_from, j.date_to == d_to)).mappings().all()]


def progress(rows, target):
    out = {s: {"service": s, "filed": 0, "review": 0, "staged": 0, "reading": 0} for s in SERVICES}
    unplaced, errors = {"reading": 0, "staged": 0}, 0
    for r in rows:
        holding = r["driver_name"] == db.HOLDING_RIDER
        if r["status"] == "error":
            errors += 1
            continue
        if r["status"] == "pending":
            key = "reading"
        elif r["status"] == "done" and holding:
            key = "staged"
        elif r["status"] == "done":
            key = "filed" if r["committed"] else "review"
        else:
            continue                               # duplicate / voided: on nobody's bill
        svc = _service(r)
        if svc is None:
            if key in unplaced:
                unplaced[key] += 1
            continue
        out[svc][key] += 1
    groups = []
    for s in SERVICES:
        g = out[s]
        g["short"] = max(0, target - g["filed"])
        g["over"] = max(0, g["filed"] - target)
        # pictures to ask for: the review queue is not counted ahead (db.week_group_counts)
        g["ask"] = max(0, g["short"] - g["staged"] - g["reading"])
        groups.append(g)
    return groups, unplaced, errors


def review_reasons(d_from, d_to):
    """The week's rows waiting for a person, by why they are waiting."""
    week_jobs = {j["id"] for j in db.jobs_by_week().get((d_from, d_to), [])}
    out = {"dup": 0, "date": 0, "money": 0, "ready": 0}
    for r in db.review_queue():
        if r["job_id"] not in week_jobs:
            continue
        if r.get("duplicate_of") or r.get("seen_in_job"):
            out["dup"] += 1
        elif not r.get("trip_date"):
            out["date"] += 1
        elif r.get("check_status") != "pass":
            out["money"] += 1
        else:
            out["ready"] += 1
    out["total"] = sum(out.values())
    return out


def next_round(now, last_finished=None, oldest_batch=None):
    """When the next reading round should run: the first hourly slot the gate lets through."""
    import round_gate
    last = {"finished_at": last_finished.isoformat(timespec="seconds")} if last_finished else None
    slot = now.replace(minute=ROUND_MINUTE, second=0, microsecond=0)
    if slot <= now:
        slot += timedelta(hours=1)
    for _ in range(24):
        if round_gate.decide(slot, last, oldest_batch)[0]:
            break
        slot += timedelta(hours=1)
    return slot


def riders_with_room(rows, short_services, roster=()):
    """People who can still take a trip of a group that is short: those already working this
    week, most room first, then the names on Ops' list who have nothing yet, the order
    distribute.Allocator fills them in.

    A rider's 21 is one quota across Saver and Standard, as distribute.Allocator fills it, so a
    rider counts every trip of the week whatever its group, and can take a short group's trip
    when it is of their wheel. Counted per group, W46 listed 'Saver Bike 1/21, 20 more' for
    riders already holding 21 (2026-11-15: 7 of the first 8 names were full).

    roster: [(wheel, name)] from Ops' list, wheel '2W' or '4W'. Counting only people with a row
    this week said '1 rider can still take work' on W47's first day, while the round that day
    opened 5 new riders from the list."""
    exp = config.EXPECTED_TRIPS_PER_WEEK
    have, wheel, seen = {}, {}, set()
    for r in rows:
        seen.add((r["driver_name"] or "").lower())
        if r["driver_name"] == db.HOLDING_RIDER or r["status"] not in ("done", "pending", "error"):
            continue
        cat = (r["category"] or "").strip()
        if not cat:
            continue
        have[r["driver_name"]] = have.get(r["driver_name"], 0) + 1
        wheel[r["driver_name"]] = cat.split(" W ")[0]
    for w, name in roster:
        if name.lower() not in seen:
            seen.add(name.lower())
            have[name], wheel[name] = 0, w.rstrip("W")
    out = []
    for name, n in have.items():
        fits = []
        for svc in SERVICES:
            group = GROUP_OF[svc]
            if svc in short_services and group.split(" W ")[0] == wheel[name]:
                cap = config.WEEK_QUOTA.get(group) or config.WEEK_QUOTA.get(f"{wheel[name]}W") or exp
                if n < cap:
                    fits.append((svc, cap))
        if fits:
            cap = max(c for _s, c in fits)
            out.append({"name": name, "service": " · ".join(s for s, _c in fits), "have": n, "cap": cap,
                        "room": cap - n})
    out.sort(key=lambda x: (x["have"] == 0, -x["room"], x["name"]))
    return out


def build(d_from, d_to, albums=(), now=None):
    target = config.WEEKLY_TARGET_PER_GROUP
    now = now or datetime.now(db._TZ_BKK).replace(tzinfo=None)
    rows = week_rows(d_from, d_to)
    groups, unplaced, errors = progress(rows, target)
    reasons = review_reasons(d_from, d_to)
    reading = sum(g["reading"] for g in groups) + unplaced["reading"]
    staged = sum(g["staged"] for g in groups) + unplaced["staged"]
    last = db.latest_ingest_run()
    finished = datetime.fromisoformat(last["finished_at"]) if last and last.get("finished_at") else None
    batches = db.open_batches()
    oldest = batches[0] if batches else None
    running = bool(last and not last.get("finished_at"))
    short = {g["service"]: g["ask"] for g in groups if g["ask"]}
    roster = [(w, f"{n} {k}".strip()) for w in ("2W", "4W") for n, k in db.name_pool_for(w)] if short else []
    riders = riders_with_room(rows, set(short), roster)
    today = now.date().isoformat()

    todos = []
    if reasons["total"]:
        parts = [f"{label} {reasons[k]:,}" for k, label in
                 (("money", "ตัวเลขไม่ลงตัว"), ("date", "ไม่มีวันที่"), ("dup", "สงสัยว่าซ้ำ"), ("ready", "ผ่านแล้ว รอกดอนุมัติ"))
                 if reasons[k]]
        todos.append({"kind": "review", "tone": "danger", "mark": f"{reasons['total']:,}",
                      "title": f"ตรวจ {reasons['total']:,} แถวที่ระบบไม่แน่ใจ", "sub": " · ".join(parts),
                      "action": "ไปที่คิวตรวจ", "go": "queue"})
    if short:
        todos.append({"kind": "short", "tone": "warn", "mark": "!",
                      "title": "ขอรูปเพิ่ม " + " · ".join(f"{s} {n:,}" for s, n in short.items()) + " เที่ยว",
                      "sub": (f"มีไรเดอร์ที่ยังรับงานได้ {len(riders):,} คน (รายชื่ออยู่ด้านล่าง)" if riders
                              else "ไรเดอร์ที่มีอยู่รับครบโควตาแล้ว ต้องหาคนเพิ่ม"),
                      "action": "ดูรายชื่อ" if riders else "", "go": "riders"})
    if reading:
        nxt = next_round(now, finished, oldest)
        todos.append({"kind": "reading", "tone": "wait", "mark": "…",
                      "title": f"รอผลอ่าน {reading:,} รูป",
                      "sub": ("กำลังอ่านอยู่ตอนนี้" if running else f"จะเข้าระบบรอบถัดไป ประมาณ {nxt:%H:%M}")
                             + " — ไม่ต้องส่งรูปซ้ำ", "action": "", "go": ""})
    if staged:
        parts = [f"{g['service']} {g['staged']:,}" for g in groups if g["staged"]]
        if unplaced["staged"]:
            parts.append(f"ไม่มี Service Type {unplaced['staged']:,} (ต้องเลือกให้ในงานกองพัก)")
        todos.append({"kind": "staged", "tone": "wait", "mark": "…",
                      "title": f"อ่านแล้ว รอลงไฟล์ {staged:,} งาน",
                      "sub": " · ".join(parts) + f" — รอบถัดไปประมาณ {next_round(now, finished, oldest):%H:%M} "
                             "ลงให้เอง ส่วนที่เกินเป้าไปสัปดาห์หน้า", "action": "", "go": ""})
    if errors:
        todos.append({"kind": "errors", "tone": "warn", "mark": f"{errors:,}",
                      "title": f"รูปที่อ่านไม่สำเร็จ {errors:,} รูป",
                      # these never reach the review queue (it lists rows that were read), so a
                      # button to it led nowhere; the round re-reads them by itself
                      "sub": "ระบบอ่านใหม่เองทุกรอบ ถ้ายังค้างหลังปิดสัปดาห์ จะไม่อยู่ในไฟล์ส่งลูกค้า",
                      "action": "", "go": ""})
    if not todos:
        todos.append({"kind": "done", "tone": "ok", "mark": "✓", "title": "ไม่มีอะไรค้าง",
                      "sub": "ทุกกลุ่มครบเป้า ไม่มีแถวรอตรวจ — ไปปิดสัปดาห์ได้เมื่อสัปดาห์จบ",
                      "action": "ไปปิดสัปดาห์", "go": "close"})

    albums = list(albums)
    return {
        "week": d_from, "week_to": d_to, "target": target, "now": now.isoformat(timespec="seconds"),
        "closed": db.week_closed(d_from),
        "groups": groups, "todos": todos, "review": reasons, "errors": errors,
        "reading": {"total": reading, "running": running,
                    "last_started": last and last.get("started_at"),
                    "last_finished": last and last.get("finished_at"),
                    "next": next_round(now, finished, oldest).strftime("%H:%M"),
                    "batch": sum(b.get("n_trips") or 0 for b in batches),
                    "albums_today": sum(1 for a in albums if (a.get("first") or "").startswith(today))},
        "riders": riders[:8], "riders_total": len(riders),
        "albums": albums[::-1][:5], "albums_total": len(albums),
        "albums_dup": sum(1 for a in albums if a.get("status") == "ซ้ำ"),
    }
