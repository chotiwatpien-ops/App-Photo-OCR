# -*- coding: utf-8 -*-
"""Every open week holds what the customer buys per Service Type, and nothing waits above it.

One pass per round over the open weeks, oldest first, each week in the same order:

    riders    a rider above their weekly quota hands the surplus to somebody with room (rider_quota)
    file      read rows go to a rider while their group is under target, then are approved; when an
              approval finds a repeat, the seat is offered to the next waiting row in the same round
    staged    read rows the week has no room for go to next week's _พร้อมอ่าน (move_staged)
    approved  approved rows above target, latest trip first, go to next week (carry_excess)

Next week is settled right after, so what it cannot take moves on again. The way back is
move_staged.fill_earlier, which runs before this and takes work back into a week that fell short.
Last, pictures that a move cut short left behind go to their rows (picture_home).

Until 2026-12-29 staged and approved ran only when somebody closed the week: W51 showed 187 Saver Bike
trips over target for days (Fiat: "อยากให้สุดที่ 1470 แบบชัวร์ๆ ... ไม่ให้ค้างไว้แบบนี้")."""
from collections import Counter

import carry_excess
import config
import db
import file_after_read as far
import free_dup_seats
import move_staged
import picture_home
import rider_quota

MAX_PASSES = 5        # filing again only follows a pass that filed something; this bounds a surprise


def _open(week, closed):
    return free_dup_seats.week_is_open(*week, closed=closed)


def _file(drive, week, approve, log, target):
    """File and approve until the week is full or nothing more can be filed. Returns (job ids that
    received rows, why the rest stayed)."""
    jobs, reasons = set(), Counter()
    for _ in range(MAX_PASSES):
        rows = far.staged_rows(*week)
        hold = next((j for j in db.jobs_by_week().get(week, []) if j["driver_name"] == far.HOLDING_RIDER), None)
        if not rows or not hold or not hold.get("drive_folder_id"):
            break
        week_id = (drive.file_meta(hold["drive_folder_id"]).get("parents") or [None])[0]
        res = far.file_rows(drive, week_id, *week, rows=rows, target=target, log=log)
        jobs |= res["jobs"]
        reasons = res["reasons"]
        if not res["filed"]:
            break
        approve(res["jobs"])
        room = far.room_left(*week, target)
        if not any(room.get(g, 0) > 0 for g in res["by_group"]):
            break
    return jobs, reasons


def settle(drive, inbox_id, approve, target=None, log=print):
    """Settle every open week. `approve(job ids)` runs the caller's approval on freshly filed jobs.

    Returns {weeks: changed weeks, jobs: jobs that received read rows, stuck: {week: Counter of why
    rows with room were not filed}, issues: [(key, kind, message)]}."""
    target = config.WEEKLY_TARGET_PER_GROUP if target is None else target
    closed = set(db.closed_weeks())
    out = {"weeks": set(), "jobs": set(), "stuck": {}, "issues": []}
    todo = sorted(w for w in db.jobs_by_week() if w[0] and w[1] and _open(w, closed))
    while todo:
        week = todo.pop(0)
        if not _open(week, set(db.closed_weeks())):     # somebody closed it since the round began
            continue
        try:
            handed, stuck = rider_quota.even(drive, inbox_id, *week, log=log)
            if handed:
                out["weeks"].add(week)
            if stuck:
                out["issues"].append((f"quota:{week[0]}", "process",
                                      f"สัปดาห์ {week[0]}: ไรเดอร์เกินโควตา ย้ายให้ไม่ได้ {len(stuck)} งาน: "
                                      + " · ".join(stuck[:3])))
            jobs, reasons = _file(drive, week, approve, log, target)
            out["jobs"] |= jobs
            if jobs:
                out["weeks"].add(week)
            if reasons:
                out["stuck"][week] = reasons
            after = move_staged.next_week(*week)
            _keep, staged, _room, _unknown = move_staged.plan(*week, target=target)
            excess = {g: rows for g, rows in carry_excess.excess_rows(*week, target)[0].items() if rows}
            if not staged and not excess:
                continue
            now_closed = set(db.closed_weeks())
            if not _open(week, now_closed):
                continue
            if not _open(after, now_closed):
                raise RuntimeError(f"สัปดาห์ {after[0]} ปิดแล้ว ส่วนเกินไม่มีที่ไป")
            out["weeks"] |= {week, after}         # before moving: a move that fails halfway changed both
            if after not in todo:
                todo = sorted([*todo, after])
            if staged:
                move_staged.apply(drive, inbox_id, *week, staged, log=log)
                log(f"➡ {week[0]}: งานที่อ่านแล้วแต่กลุ่มเต็ม {len(staged)} แถว ไปรอในสัปดาห์ {after[0]}")
            if excess:
                done, _folders = carry_excess.carry(drive, inbox_id, *week, excess, log=log)
                log(f"➡ {week[0]}: งานที่อนุมัติแล้วเกินเป้า {done['ย้ายแถว']} แถว ยกไปสัปดาห์ {after[0]}")
            full = [why for why in reasons if "ครบเป้าแล้ว" in why]
            for why in full:                      # those rows have just moved on
                del reasons[why]
        except Exception as e:  # noqa: BLE001 — one week's trouble must not take the round down
            log(f"  ✗ จัดงานของสัปดาห์ {week[0]} ไม่สำเร็จ: {str(e)[:150]}")
            out["issues"].append((f"settle:{week[0]}", "process",
                                  f"จัดงานของสัปดาห์ {week[0]} ให้พอดีเป้าไม่สำเร็จ: {str(e)[:200]}"))
    try:
        out["issues"] += picture_home.bring_home(drive, inbox_id, log=log)
    except Exception as e:  # noqa: BLE001 — the trips are placed; their pictures wait for the next round
        log(f"  ⚠ ตรวจว่ารูปอยู่กับงานไม่สำเร็จ: {str(e)[:120]}")
    return out
