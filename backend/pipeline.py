# -*- coding: utf-8 -*-
"""One trip through Gemini → checks → DB. Shared by the web app (manual upload) and ingest.py."""
import re

import config
import db
import extractor

# fields that only the bottom half can show — copied onto the top half when pairing
BOTTOM_FIELDS = ["passenger_total", "passenger_paid", "grab_commission", "app_fee", "other_adj",
                 "discount", "insurance_fee", "passenger_tolls", "fare_refund", "tip", "intl_fee"]
# incentives appear on the bottom half too; take them when the top half has none
BOTTOM_IF_MISSING = ["bonus", "turbo", "tolls"]


def _natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name or "")]


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _halves_match(top, bot) -> bool:
    """Do an adjacent top half and bottom half belong to the same trip?
    Both halves print ค่าโดยสารพื้นฐาน, so base fare is the primary key. Fallbacks cover the
    bottom half reporting base as 'net' (car trips with turbo) or a missing base."""
    tn, tb = _num(top["net_earnings"]), _num(top["base_fare"])
    bn, bb = _num(bot["net_earnings"]), _num(bot["base_fare"])
    def eq(a, c): return a is not None and c is not None and a > 0 and abs(a - c) <= 0.01
    # a top that shows only net gets base guessed = net — its net should equal the bottom's
    # base + incentives (the bottom's own 'net' is usually just the base)
    extras = (_num(bot.get("bonus")) or 0) + (_num(bot.get("turbo")) or 0)
    return (eq(tb, bb) or eq(tn, bn) or eq(tb, bn) or eq(tn, bb)
            or (bb is not None and eq(tn, bb + extras))
            or (bn is not None and eq(tn, bn + extras)))


def pair_fragments(job_id) -> int:
    """Riders often send one trip as two screenshots (top half with the route, bottom half with
    the fare breakdown). Pair each 'top' with an adjacent 'bottom' (by file order) that shows the
    same 'คุณได้รับ' amount, fold the bottom's fields into the top, and hide the bottom row.
    Idempotent. Returns number of pairs made."""
    rows = sorted(db.done_trips_for_pairing(job_id), key=lambda r: _natural_key(r["file_name"]))
    used, pairs = set(), 0
    for i, r in enumerate(rows):
        if r["kind"] != "top" or r["id"] in used or db.has_merged_child(r["id"]):
            continue
        for j in (i - 1, i + 1):
            if j < 0 or j >= len(rows):
                continue
            b = rows[j]
            if b["kind"] != "bottom" or b["id"] in used or b["merged_into"]:
                continue
            if not _halves_match(r, b):
                continue
            top, bot = db.get_trip(r["id"]), db.get_trip(b["id"])
            fields = {k: bot.get(k) for k in BOTTOM_FIELDS if bot.get(k) is not None}
            for k in BOTTOM_IF_MISSING:
                if not top.get(k) and bot.get(k):
                    fields[k] = bot[k]
            # the bottom half carries the itemized breakdown (ค่าโดยสารพื้นฐาน) — on car trips the
            # top shows only net and the model tends to guess base = net, so the bottom's base
            # is the ground truth and always wins
            if bot.get("base_fare") is not None:
                fields["base_fare"] = bot["base_fare"]
            # the driver's net ('คุณได้รับ', incl. turbo) is only reliable on the top half; the bottom
            # half often starts below it and reports 'รวมรายได้จากรอบขับ' (= base) instead
            if top.get("net_earnings") is None and bot.get("net_earnings") is not None:
                fields["net_earnings"] = bot["net_earnings"]
            merged = {**top, **fields}
            def _check(m):
                return extractor.arithmetic_check({
                    "net_earnings": m.get("net_earnings"), "base_fare": m.get("base_fare"),
                    "bonus": m.get("bonus"), "turbo": m.get("turbo"),
                    "passenger_total": m.get("passenger_total"),
                    "grab_commission": m.get("grab_commission"),
                    "net_earnings_left_panel": None,
                })
            fields["check_status"] = _check(merged)
            if fields["check_status"] != "pass":
                # the bottom's itemized breakdown is the ground truth for incentives too — the
                # top sometimes hallucinates a bonus from a cut-off section. If ITS numbers
                # balance the identity, trust them.
                alt = dict(fields)
                for k in ("bonus", "turbo"):
                    if bot.get(k) is not None:
                        alt[k] = bot[k]
                if _check({**top, **alt}) == "pass":
                    fields = alt
                    fields["check_status"] = "pass"
            tnote = None
            # the bottom's net confirms the top's only when the top printed a net of its own;
            # otherwise the merged net IS the bottom's and would witness itself
            other_net = bot.get("net_earnings") if top.get("net_earnings") is not None else None
            m = {**top, **fields}
            tip = _num(m.get("tip")) or 0
            if fields["check_status"] == "pass" and m.get("base_fare") is None:
                tnote = _repair_money(m)
                if tnote:
                    fields["base_fare"] = m["base_fare"]
                    fields["check_status"] = _check(m)
            elif fields["check_status"] == "pass":
                # a turbo filled into the top before the merge balances this check by itself
                if ("เติม Turbo" in (top.get("note") or "") and top.get("turbo")
                        and m.get("turbo") == top.get("turbo") and not net_witnessed(m, other_net)):
                    fields["check_status"] = "no_data"
                    tnote = UNWITNESSED_TURBO
            elif tip_maybe_in_bonus((_num(m.get("bonus")) or 0) - tip, tip, m.get("base_fare")):
                fields["check_status"] = "no_data"
                tnote = tip_unsure_note((_num(m.get("bonus")) or 0) - tip, tip)
            else:
                m2 = dict(m)
                # a turbo we inferred BEFORE the merge was based on the guessed base — once the
                # bottom's real base lands, that inference is stale and may be redone
                if "เติม Turbo" in (top.get("note") or ""):
                    m2["turbo"] = 0
                tnote = _repair_money(m2)
                if tnote:
                    fields["base_fare"] = m2.get("base_fare")
                    fields["turbo"] = m2.get("turbo") or 0
                    fields["check_status"] = _check(m2)
                if fields["check_status"] != "pass":
                    tnote2 = _fill_hidden_turbo(m2)
                    if tnote2:
                        fields["turbo"] = m2["turbo"]
                        fields["check_status"] = _check(m2)
                        if (fields["check_status"] == "pass"
                                and not net_witnessed(m2, other_net=other_net)):
                            fields["check_status"] = "no_data"
                            tnote2 = f"{tnote2} | {UNWITNESSED_TURBO}"
                        tnote = f"{tnote} | {tnote2}" if tnote else tnote2
            fields["kind"] = "full"
            note = f"รวม 2 รูป: {r['file_name']} + {b['file_name']}"
            if tnote:
                note = f"{note} | {tnote}"
            prior = top.get("note") or ""
            # a bottom half that happened to show the booking code got flagged as a duplicate of
            # its own top half — once they are merged that is not a duplicate
            if top.get("duplicate_of") == b["id"]:
                fields["duplicate_of"] = None
                prior = " | ".join(p for p in prior.split(" | ") if "ซ้ำกับ" not in p)
            fields["note"] = f"{note} | {prior}" if prior else note
            db.merge_bottom_into_top(b["id"], r["id"], fields)
            used.update({r["id"], b["id"]})
            pairs += 1
            break

    # second pass: a bottom cropped past its base line (no readable base/net — large fonts,
    # over-scrolled capture) can still pair with the ADJACENT unpaired top; base is then
    # inferred as top net − the bottom's incentives
    for i, b in enumerate(rows):
        if b["kind"] != "bottom" or b["id"] in used or b["merged_into"]:
            continue
        if _num(b["base_fare"]) or _num(b["net_earnings"]):
            continue  # readable bottoms belong to the first pass
        extras = (_num(b.get("bonus")) or 0) + (_num(b.get("turbo")) or 0)
        for j in (i - 1, i + 1):
            if j < 0 or j >= len(rows):
                continue
            r = rows[j]
            if r["kind"] != "top" or r["id"] in used or db.has_merged_child(r["id"]):
                continue
            tn = _num(r["net_earnings"])
            if tn is None or tn <= extras:
                continue
            top, bot = db.get_trip(r["id"]), db.get_trip(b["id"])
            fields = {k: bot.get(k) for k in BOTTOM_FIELDS if bot.get(k) is not None}
            for k in BOTTOM_IF_MISSING:
                if not top.get(k) and bot.get(k):
                    fields[k] = bot[k]
            fields["base_fare"] = round(tn - extras, 2)
            merged = {**top, **fields}
            fields["check_status"] = extractor.arithmetic_check({
                "net_earnings": merged.get("net_earnings"), "base_fare": merged.get("base_fare"),
                "bonus": merged.get("bonus"), "turbo": merged.get("turbo"),
                "passenger_total": merged.get("passenger_total"),
                "grab_commission": merged.get("grab_commission"),
                "net_earnings_left_panel": None,
            })
            fields["kind"] = "full"
            note = f"รวม 2 รูป: {r['file_name']} + {b['file_name']} (จับคู่ตามลำดับไฟล์ — รูปล่างไม่เห็นค่าโดยสารพื้นฐาน)"
            tip = _num(bot.get("tip")) or 0
            raw_bonus = (_num(bot.get("bonus")) or 0) - tip       # stored bonus = what was read + tip
            if tip_maybe_in_bonus(raw_bonus, tip, None):
                fields["check_status"] = "no_data"
                note = f"{note} | {tip_unsure_note(raw_bonus, tip)}"
            prior = top.get("note") or ""
            fields["note"] = f"{note} | {prior}" if prior else note
            db.merge_bottom_into_top(b["id"], r["id"], fields)
            used.update({r["id"], b["id"]})
            pairs += 1
            break

    # third pass: riders always send the two shots back to back (team-confirmed), and only
    # the upper shot carries the booking code. A code-less bottom next to an unpaired coded
    # top is that top's other half even when no amount lines match — fold ONLY the passenger-
    # side fields (its income lines are unverified) and let the check decide what remains.
    for i, b in enumerate(rows):
        if b["kind"] != "bottom" or b["id"] in used or b["merged_into"] or b.get("booking_code"):
            continue
        for j in (i - 1, i + 1):
            if j < 0 or j >= len(rows):
                continue
            r = rows[j]
            if (r["kind"] != "top" or not r.get("booking_code")
                    or r["id"] in used or db.has_merged_child(r["id"])):
                continue
            top, bot = db.get_trip(r["id"]), db.get_trip(b["id"])
            fields = {k: bot.get(k) for k in BOTTOM_FIELDS if bot.get(k) is not None}
            merged = {**top, **fields}
            fields["check_status"] = extractor.arithmetic_check({
                "net_earnings": merged.get("net_earnings"), "base_fare": merged.get("base_fare"),
                "bonus": merged.get("bonus"), "turbo": merged.get("turbo"),
                "passenger_total": merged.get("passenger_total"),
                "grab_commission": merged.get("grab_commission"),
                "net_earnings_left_panel": None,
            })
            fields["kind"] = "full"
            note = f"รวม 2 รูป: {r['file_name']} + {b['file_name']} (จับคู่ตามลำดับไฟล์ — รูปล่างไม่มี booking code)"
            # the first pass already tried every way these two amounts could agree, so a lower
            # half showing a fare of its own here disagrees with the top
            shown = _num(bot.get("base_fare")) or _num(bot.get("net_earnings"))
            if shown:
                fields["check_status"] = "fail"
                note = f"{note} | รูปล่างแสดงยอด {shown:g} {HALVES_DISAGREE}"
            prior = top.get("note") or ""
            fields["note"] = f"{note} | {prior}" if prior else note
            db.merge_bottom_into_top(b["id"], r["id"], fields)
            used.update({r["id"], b["id"]})
            pairs += 1
            break
    db.refresh_job_status(job_id)
    return pairs


def spread_dates(job_id, date_from, date_to, only_missing=True) -> int:
    """The screenshots carry no trip date, so spread a job's trips evenly over its week
    (Mon..Sun) in file order — 21 trips -> 3 per day, 20 -> 3,3,3,3,3,3,2.
    only_missing=True touches rows without a date (day-subfolder rows keep theirs)."""
    from datetime import date, timedelta
    rows = sorted(db.done_trips_for_dating(job_id, only_missing), key=lambda r: _natural_key(r["file_name"]))
    if not rows:
        return 0
    d0, d1 = date.fromisoformat(date_from), date.fromisoformat(date_to)
    days = [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)] or [date_from]
    n, k = len(rows), len(days)
    base, extra = divmod(n, k)
    i = 0
    for di, day in enumerate(days):
        take = base + (1 if di < extra else 0)
        for r in rows[i:i + take]:
            db.update_trip(r["id"], {"trip_date": day})
        i += take
    return n


def _drive_file_id(url):
    """The file id inside a Drive link, or None for a local path or nothing."""
    m = re.search(r"/d/([-\w]{25,})|[?&]id=([-\w]{25,})", url or "")
    return (m.group(1) or m.group(2)) if m else None


def _number_in(name, rider, wk):
    """The number inside a customer picture's name, but only when the name is one THIS rider
    would be given now — a rider renamed (or given an admin suffix because two share a name)
    must not keep a file name that says somebody else."""
    import stitch
    m = re.search(r"(\d+)\.jpe?g$", name or "", re.IGNORECASE)
    if not m:
        return None
    k = int(m.group(1))
    return k if stitch.customer_name(rider, k, wk) == name else None


def customer_images(job_id, rider, fetch=None, cache=None, only_missing=True, approved_only=False):
    """Yield (file_name, jpeg_bytes) for every trip in customer order: '<rider>1.jpg', '<rider>2.jpg', ...

    Photos are not kept in the database any more, so the bytes come from `cache` — what the
    round already downloaded, keyed by trip id — and from `fetch(drive_id)` for anything the
    round no longer holds (a batch collected later, or an older job being regenerated).

    only_missing skips trips whose image was already made and named, without downloading or
    stitching them again — a round with no new photos was spending an hour rebuilding files
    that already sat on Drive. Pass only_missing=False to rebuild a job whose upload failed, or
    when the pictures themselves must be made again.

    A picture that has already been delivered keeps its number (config.CUSTOMER_IMAGE_NUMBERING
    = 'append'). Numbering used to be recomputed from the date order every time, so one trip
    added to a rider who was already finished pushed every later trip up one and the round
    rebuilt and re-uploaded the lot: run #141 spent forty minutes remaking 1,200 files whose
    contents had not changed. New work takes the numbers after the highest one in use, so the
    numbers no longer run strictly in date order — set CUSTOMER_IMAGE_NUMBERING=bydate to go
    back to renumbering.

    approved_only=True pictures only the rows the customer's file holds: the delivered folder must
    hold nothing else (ingest.make_customer_images). The web's zip and local commit pass nothing."""
    import stitch
    from datetime import date as _date
    job = db.get_job_meta(job_id)
    wk = None
    if job and job.get("date_from"):
        _, w, _ = _date.fromisoformat(job["date_from"]).isocalendar()
        wk = f"WK{w:02d}"
    rows = db.trips_with_images(job_id, approved_only=approved_only)
    rows.sort(key=lambda r: (r["trip_date"] or "9999", _natural_key(r["file_name"])))
    cache = cache or {}
    # From ORDER_ID_FROM the picture is named by its Order ID (order_id.py), when the rider has a
    # driver id; anything that cannot be named that way falls through to the week-and-number name.
    import order_id
    did = db.driver_ids().get(rider) if job and order_id.applies(job.get("date_from")) else None
    if did:
        named = order_id.assign(rows, did, db.customer_images_in_week(job["date_from"], job["date_to"]))
        for r in rows:
            if r["id"] in named:
                r["_name"] = named[r["id"]]
    taken = set()
    if config.CUSTOMER_IMAGE_NUMBERING == "append":
        # Numbers already handed out to THIS rider anywhere in the week, not just in this job.
        # The name says rider and week; the number used to be chosen from one job's rows, so a
        # rider whose rows rehome or carry had split across two jobs got 'WK36-สมชาย1.jpg' twice
        # — 513 names in W36, 211 of them appearing in one day. _number_in returns None for a
        # name this rider would not be given, so sweeping the week picks up only their own.
        if job and job.get("date_from"):
            for name in db.customer_images_in_week(job["date_from"], job["date_to"]):
                k = _number_in(name, rider, wk)
                if k:
                    taken.add(k)
        for r in rows:
            k = _number_in(r.get("customer_image"), rider, wk)
            if k:                       # a name this rider's own naming produced — keep it
                taken.add(k)
                if not r.get("_name"):
                    r["_name"], r["_num"] = r["customer_image"], k
    nxt = 1
    for r in rows:                      # everything else numbers after what is already out
        if r.get("_name"):
            continue
        while nxt in taken:
            nxt += 1
        r["_name"], r["_num"] = stitch.customer_name(rider, nxt, wk), nxt
        taken.add(nxt)
    for r in rows:
        r["_skip"] = only_missing and r.get("customer_image") == r["_name"]
    if only_missing and all(r["_skip"] for r in rows):
        return
    for r in rows:                       # bytes this round already has cost nothing to reuse
        if r["top_blob"] is None and r["id"] in cache:
            r["top_blob"] = cache[r["id"]][0]
        bid = r.get("bottom_id")
        if r["bottom_blob"] is None and bid in cache:
            r["bottom_blob"] = cache[bid][0]
    drive_ids = db.drive_ids_for_job(job_id) if fetch else {}
    if fetch:  # re-download whatever is still missing, in parallel, before stitching
        from concurrent.futures import ThreadPoolExecutor
        from config import DRIVE_PARALLEL
        need = []
        for r in rows:
            if r.get("_skip"):
                continue
            # A row the ingest log never recorded (copied, moved between jobs, collected from
            # the web) still carries the link to its own picture. Without this, such a row was
            # skipped without a word and stayed in the workbook with no picture name — four of
            # W36's 4,411 rows on 2026-09-10.
            bid = r.get("bottom_id")
            for key, url in ((r["id"], r.get("source_url")), (bid, r.get("bottom_source_url"))):
                if key and key not in drive_ids and url and _drive_file_id(url):
                    drive_ids[key] = _drive_file_id(url)
            if r["top_blob"] is None and r["id"] in drive_ids:
                need.append((r, "top_blob", drive_ids[r["id"]]))
            if r["bottom_blob"] is None and bid and bid in drive_ids:
                need.append((r, "bottom_blob", drive_ids[bid]))
        with ThreadPoolExecutor(max_workers=DRIVE_PARALLEL) as ex:
            for (r, key, _), data in zip(need, ex.map(lambda t: fetch(t[2]), need)):
                r[key] = data
    todo = [r for r in rows if not r.get("_skip") and r["top_blob"]]
    if not todo:
        return
    # Joining two halves is PIL work, and a rider with twenty new trips did it one after another
    # while the network sat idle. The order of what comes out is the order of the rows.
    from concurrent.futures import ThreadPoolExecutor
    from config import DRIVE_PARALLEL as _par

    def make(r):
        return r, stitch.stitch(r["top_blob"], r["bottom_blob"])

    with ThreadPoolExecutor(max_workers=max(1, min(_par, len(todo)))) as ex:
        made = list(ex.map(make, todo))
    for r, img in made:
        db.update_trip(r["id"], {"customer_image": r["_name"]})  # Sheet1 traces back to this file
        yield r["_name"], img


# team's vehicle groups -> template Service Type values
CATEGORY_SERVICE = {
    "4 W Standard": "Standard Car", "4 W Saver": "Saver Car",
    "2 W Standard": "Standard Bike", "2 W Saver": "Saver Bike",
}


# The customer buys one car product. A Saver chip on a car slip is still that product (Ops via
# Fiat, 2026-09-16: "4W saver ให้ตีเข้า Standard") — W37 delivered 20 rows reading 'Saver Car',
# a service no group holds and no target counts, which left the car group looking 20 short.
# Car products the customer does not buy separately, all counted as Standard Car: Saver Car (Ops
# 2026-09-16, "4W saver ให้ตีเข้า Standard"), and EV and Women driver (Fiat 2026-09-21 — W38 held
# 6 EV and 2 Women driver rows that no group would take, stuck in _พร้อมอ่าน for a week), and
# 'Standard | SUV - 4 Seaters' (Fiat 2026-11-15 — W46 held 2 such rows in _พร้อมอ่าน), and
# 'Standard Taxi' (2026-11-25 — W48 held 1 such row in _พร้อมอ่าน).
_CAR_WORDS = re.compile(r"\bev\b|electric|women|\bsuv\b|\btaxi\b", re.I)


def car_is_standard(service):
    s = (service or "").strip()
    if s.endswith("Car") or (_CAR_WORDS.search(s) and "bike" not in s.lower()):
        return "Standard Car"
    return service


def normalize_service(ai_value, category, trust_tier=True):
    """Map whatever Grab printed ('Standard (JustGrab)', 'Saver Bike', ...) onto the template's four
    values, using the rider's vehicle group to settle car-vs-bike. Returns (value, conflict_note).

    The group used to settle Saver-vs-Standard as well, which it cannot: a job is one group
    for the whole week, and 37 riders' Saver slips came out 'Standard Bike' in the workbook
    (2026-09-09, ~870 rows) because their job was filed under 2 W Standard. The chip on the
    slip says the tier; the group only says the wheel. trust_tier=False is for a lower half,
    which shows no chip — there the model only guessed, and the group is all there is."""
    raw = (ai_value or "").lower()
    tier = "Saver" if "saver" in raw else ("Standard" if ("standard" in raw or "justgrab" in raw) else None)
    wheel = "Bike" if "bike" in raw else ("Car" if ("car" in raw or "justgrab" in raw) else None)
    cat = CATEGORY_SERVICE.get(category or "")
    if cat:
        cat_tier, cat_wheel = cat.split()
        if wheel and wheel != cat_wheel:
            # team rule 2026-08-25: photos landing in the wrong vehicle folder happen — the
            # PHOTO tells the truth, so log per reality with a trace note (no more holding)
            svc = car_is_standard(f"{tier or cat_tier} {wheel}")
            return svc, f"บันทึกตามรูป: {svc} (โฟลเดอร์อยู่กลุ่ม {category})"
        if trust_tier and tier and tier != cat_tier:
            svc = car_is_standard(f"{tier} {cat_wheel}")
            if svc == cat:
                return cat, None
            return svc, f"ประเภทตามชิปบนสลิป: {svc} (job อยู่กลุ่ม {category})"
        return car_is_standard(cat), None
    if tier and wheel:
        return car_is_standard(f"{tier} {wheel}"), None
    return car_is_standard(ai_value), None


def _repair_money(data):
    """Two reading mistakes that leave the identity net = base + bonus + turbo broken, both
    settled by evidence already on the row. Returns an audit note when it changed something.

    1. No base fare anywhere. On a car slip the base sits on the line the crop usually cuts,
       and the lower half reports it as 'รวมรายได้จากรอบขับ'. When net and the incentives are
       known, the base is what is left — and it matches the lower half's own figure.
    2. A toll paid back to the rider ('รายการจ่ายคืน · ค่าทางด่วน') read a second time as a
       turbo incentive. The giveaway: turbo equals the toll, and the identity already balances
       without it.
    """
    net, base = data.get("net_earnings"), data.get("base_fare")
    bonus, turbo = data.get("bonus") or 0, data.get("turbo") or 0
    tolls = data.get("tolls") or 0

    if turbo and tolls and abs(turbo - tolls) <= 0.01 and net is not None and base is not None             and abs(net - (base + bonus)) <= 0.01:
        data["turbo"] = 0
        return f"ค่าทางด่วน {tolls:g} ที่จ่ายคืนถูกอ่านซ้ำเป็น Turbo — ตัดออก (ยอดลงตัวโดยไม่มีมัน)"

    if net is not None and not base:
        derived = round(net - bonus - (data.get("turbo") or 0), 2)
        # A slip whose income section is folded shut (W51, 2026-12-22: #64044 net 126) shows no base
        # and no incentive, but its card 'ค่าบริการที่แกร็บได้รับ' prints รายได้จากรอบขับ = fare − Grab's
        # cut (159 − 39 = 120). That printed figure is the base; what lies above it is the folded
        # incentive, left for _fill_hidden_turbo. Figures that disagree beyond that leave it empty.
        # When fare − cut is the net itself (W50: 169 − 44 = 125), it witnesses the net, not the
        # base, and the base is still what the read incentives leave.
        # Grab rounds each line by itself: 6 of W51's 98 print ฿1 more than fare − cut (#64070: 77 for
        # 102 − 26), so the note asks the person who approves the row to compare.
        pt, gc = _num(data.get("passenger_total")), _num(data.get("grab_commission"))
        card = round(pt - gc, 2) if pt is not None and gc is not None else None
        if card is not None and card > 0 and abs(card - derived) > 1 and abs(card - net) > 1:
            if 0 < derived - card <= round(0.20 * card, 2):
                data["base_fare"] = card
                return f"ค่าโดยสารพื้นฐาน {card:g} จากการ์ดค่าบริการแกร็บ (ค่าโดยสาร − ค่าแกร็บ) — รูปพับหัวข้อรายได้ การ์ดอาจพิมพ์ต่างไป 1 บาท เทียบก่อนอนุมัติ"
            return None
        if derived > 0:
            data["base_fare"] = derived
            return f"ค่าโดยสารพื้นฐาน {derived:g} คำนวณจาก net−bonus−turbo (รูปตัดบรรทัดนี้หาย)"
    return None


def net_witnessed(data, other_net=None) -> bool:
    """Is the driver's net confirmed by a figure other than base + bonus + turbo?

    Filling the net−base gap into turbo makes that identity balance by construction, so it can
    no longer catch a misread net. Another printed figure has to agree instead: the left
    screen's net, the other half's net, or the passenger fare minus Grab's cut."""
    net = _num(data.get("net_earnings"))
    if net is None:
        return False
    for other in (data.get("net_earnings_left_panel"), other_net):
        if _num(other) is not None and abs(_num(other) - net) <= 0.01:
            return True
    pt, gc = _num(data.get("passenger_total")), _num(data.get("grab_commission"))
    return pt is not None and gc is not None and abs((pt - gc) - net) <= 1


UNWITNESSED_TURBO = "ไม่มีตัวเลขอื่นในรูปยืนยันยอด net — ดูรูปก่อนอนุมัติ"
HALVES_DISAGREE = "ไม่ตรงกับรูปบน — ดูรูปว่าเป็นเที่ยวเดียวกันไหม"
# '<album>_<top>+<bottom>_฿<amount>.jpg', the name pool.py gives a picture it stitched
STITCHED_NAME = re.compile(r"_[0-9A-Za-z]+\+[0-9A-Za-z]+_฿")


# 'ค่าธรรมเนียมอีเวนท์พิเศษ (สุทธิ)', ฿20 on a car and ฿5 on a bike, goes in the Bonus column: the
# customer, 2026-11-29, "ใส่ช่องเดิม ไม่ต้องทำช่องใหม่". 'ค่าธรรมเนียมจุดรับ-ส่งพิเศษ' (an airport or
# mall pickup, ฿20-25 on a car) is paid inside the fare the same way; Fiat put it in Bonus too
# on 2026-12-10. The note keeps the amount, so the fee can still be told apart from an incentive
# without a column of its own. Rows stored before 2026-12-10 carry the older 'ค่าอีเวนท์พิเศษ' note.
EVENT_NOTE = "ค่าธรรมเนียมพิเศษ {:g} บาท ลงช่อง Bonus"
_EVENT_RE = re.compile(r"ค่า(?:อีเวนท์|ธรรมเนียม)พิเศษ (\d+(?:\.\d+)?) บาท ลงช่อง Bonus")


def event_fee(row) -> float:
    """The event fee inside this row's bonus: from a fresh reading, else from the stored note."""
    fee = _num(row.get("event_fee"))
    if fee is not None:
        return fee
    m = _EVENT_RE.search(row.get("note") or "")
    return float(m.group(1)) if m else 0.0


def _book_event_fee(data):
    """Put the event fee the reader saw into bonus. Returns the note that records it."""
    fee = _num(data.get("event_fee")) or 0
    if fee <= 0:
        return None
    net, base = _num(data.get("net_earnings")), _num(data.get("base_fare"))
    bonus, turbo = data.get("bonus") or 0, data.get("turbo") or 0
    counted = net is not None and base is not None and abs(net - (base + bonus + turbo)) <= 0.01
    if not counted:
        data["bonus"] = bonus + fee
    elif abs(turbo - fee) <= 0.01:
        data["turbo"], data["bonus"] = 0, bonus + fee
    return EVENT_NOTE.format(fee)


def two_halves(row) -> bool:
    """Was this row made from two screenshots: a picture the pool stitched, or two rows
    pair_fragments merged? A whole screenshot is one trip by construction."""
    return bool(STITCHED_NAME.search(row.get("file_name") or "")
                or (row.get("note") or "").startswith("รวม 2 รูป"))


def halves_conflict(row):
    """Why this row's two halves look like two different trips, in the reviewer's words, or None.

    The top half balances by itself (net = base + bonus + turbo), so a top joined to the
    neighbouring trip's bottom passed the check and went out unseen: nine rows of W47's file
    (2026-11-23). Two things give such a row away:
    - The bottom's fare less Grab's cut is its 'รายได้จากรอบขับ', which on a true pair is the base
      fare. Grab rounds on the slip itself (182 − 137 printed as ฿46), so 1 baht apart is the same
      figure: 127 of W47's ~4,278 rows. Further apart were the nine, and one true pair with an
      event fee, which is why this holds a row for a person and decides nothing. The event fee
      is paid inside the fare, so a fee the reading booked (event_fee) is part of that figure.
    - The net equals the base although an incentive was read: the base came from the other trip.
    Takes any dict with the trips columns, a stored row or a fresh reading with its file name."""
    if not two_halves(row):
        return None
    pt, gc, base, net = (_num(row.get(k)) for k in ("passenger_total", "grab_commission",
                                                     "base_fare", "net_earnings"))
    fee = event_fee(row)
    if None not in (pt, gc, base) and abs(pt - gc - base - fee) > 1:
        with_fee = f" + ค่าธรรมเนียมพิเศษ {fee:g}" if fee else ""
        return (f"ค่ารอบ {base:g}{with_fee} แต่รูปล่างแสดงรายได้จากรอบขับ {pt - gc:g} "
                f"(ค่าโดยสาร {pt:g} − ค่าบริการ Grab {gc:g}) {HALVES_DISAGREE}")
    extra = (_num(row.get("bonus")) or 0) + (_num(row.get("turbo")) or 0)
    if extra > 0 and None not in (net, base) and abs(net - base) <= 0.01:
        return f"คุณได้รับ {net:g} เท่ากับค่ารอบ ทั้งที่มีโบนัส+Turbo {extra:g} รูปล่างอาจ{HALVES_DISAGREE}"
    return None


def tip_unsure_note(raw_bonus, tip):
    return (f"ไม่เห็นค่าโดยสารพื้นฐาน และไม่รู้ว่าโบนัส {raw_bonus:g} รวมทิป {tip:g} "
            f"ไว้แล้วหรือยัง — ดูรูป")


def tip_maybe_in_bonus(raw_bonus, tip, base) -> bool:
    """With no base fare there is nothing to tell whether the bonus read already holds the tip
    (the model sometimes reads the extras total as bonus). A bonus smaller than the tip cannot
    hold it; any other bonus might."""
    return bool(tip) and not base and (raw_bonus or 0) >= tip


def _fill_hidden_turbo(data):
    """Team rule (2026-08-24): a small positive net−base gap with bonus and turbo both read
    as 0 is the surge hidden inside a folded section (~5% of base in practice) — fill it into
    turbo so the identity balances. Gaps over 20% of base are NOT filled; those stay failed
    for a person to look at. Returns an audit note when it filled something, or when it left
    a gap that sits inside the fare."""
    net, base = data.get("net_earnings"), data.get("base_fare")
    if net is None or base is None or base <= 0:
        return None
    if (data.get("turbo") or 0):
        return None  # a turbo actually read from the photo is never overwritten here
    bonus = data.get("bonus") or 0  # a read bonus/tip stays — the gap is what remains after it
    gap = round(net - base - bonus, 2)
    if not (0 < gap <= round(0.20 * base, 2)):
        return None
    # A turbo is paid on top of the fare, so on a real one the fare less Grab's cut is the base.
    # Money inside the fare beyond the base is something else: an event fee the reading missed
    # (W48: nine rows were approved with it as turbo) or a misread base. A person decides.
    pt, gc = _num(data.get("passenger_total")), _num(data.get("grab_commission"))
    if pt is not None and gc is not None and pt - gc - base > 1:
        return (f"ส่วนต่าง {gap:g} อยู่ในค่าโดยสารด้วย จึงไม่ใช่ Turbo "
                f"(ค่าอีเวนท์พิเศษ ค่าจุดรับ-ส่งพิเศษ หรือค่าโดยสารพื้นฐานอ่านผิด) ดูรูป")
    data["turbo"] = gap
    return f"เติม Turbo {gap:g} จากส่วนต่าง net−base−bonus (รูปพับหัวข้อรายได้เพิ่มเติม)"


_SVC_CONFLICT_RE = re.compile(r"รูปบอก\s+(?P<ai>.+?)\s+แต่ไรเดอร์อยู่กลุ่ม\s+(?P<cat>[^|]+)")


def repair_service_conflicts() -> int:
    """Rows held under the OLD wrong-folder rule (note 'รูปบอก X แต่ไรเดอร์อยู่กลุ่ม Y'):
    re-derive the service from the photo per the new rule and re-judge the check on the
    stored numbers alone."""
    from sqlalchemy import select, update
    fixed = 0
    with db.engine.begin() as c:
        t = db.trips.c
        rows = c.execute(select(db.trips).where(
            t.status == "done", t.committed == 0,
            t.note.like("%รูปบอก %แต่ไรเดอร์อยู่กลุ่ม%"))).mappings().all()
        for r in rows:
            m = _SVC_CONFLICT_RE.search(r["note"] or "")
            if not m:
                continue
            svc, new_note = normalize_service(m.group("ai").strip(), m.group("cat").strip())
            check = extractor.arithmetic_check({
                "net_earnings": r["net_earnings"], "base_fare": r["base_fare"],
                "bonus": r["bonus"], "turbo": r["turbo"],
                "passenger_total": r["passenger_total"],
                "grab_commission": r["grab_commission"],
                "net_earnings_left_panel": None,
            })
            note = _SVC_CONFLICT_RE.sub(lambda _: new_note or f"บันทึกตามรูป: {svc}", r["note"])
            c.execute(update(db.trips).where(t.id == r["id"]).values(
                service_type=(svc or "").strip(), check_status=check, note=note))
            fixed += 1
    return fixed


def repair_money_reads() -> int:
    """Retro pass for rows already waiting: apply _repair_money to the stored numbers and let
    the ones that now balance stop waiting on a person."""
    from sqlalchemy import select, update
    fixed = 0
    with db.engine.begin() as c:
        t = db.trips.c
        rows = c.execute(select(db.trips).where(
            t.status == "done", t.committed == 0, t.check_status == "fail")).mappings().all()
    for r in rows:
        data = {k: r[k] for k in ("net_earnings", "base_fare", "bonus", "turbo", "tolls",
                                  "passenger_total", "grab_commission")}
        tip = r["tip"] or 0
        if tip_maybe_in_bonus((r["bonus"] or 0) - tip, tip, r["base_fare"]):
            continue                                  # stored bonus = what was read + the tip
        note = _repair_money(data)
        if not note:
            continue
        check = extractor.arithmetic_check({**data, "net_earnings_left_panel": None})
        if check != "pass":
            continue                                  # only silence a row the numbers now clear
        with db.engine.begin() as c:
            c.execute(update(db.trips).where(db.trips.c.id == r["id"]).values(
                base_fare=data["base_fare"], turbo=data["turbo"], check_status=check,
                note=f"{note} | {r['note']}" if r["note"] else note))
        fixed += 1
    return fixed


def process_trip(trip_id: int, job_id: int, image=None) -> str:
    """Read one image and persist the result. Returns 'done' | 'error'.

    `image` is (bytes, mime) the caller already has in hand — ingest downloads the photo from
    Drive and passes it straight through, so nothing has to be written to the database and
    read back out again. Without it the stored copy is used, which is how manual uploads and
    the web app work."""
    try:
        img = image or db.get_trip_image(trip_id)
        if not img:
            raise RuntimeError("image missing")
        return apply_extraction(trip_id, job_id,
                                extractor.extract_image(img[0], img[1],
                                                        drop=config.EXTRACT_DROP_FIELDS))
    except Exception as e:  # noqa: BLE001 - surface any failure on the trip row
        db.update_trip(trip_id, {"status": "error", "error": str(e)[:500]})
        db.refresh_job_status(job_id)
        return "error"


def apply_extraction(trip_id: int, job_id: int, data: dict) -> str:
    """Persist one model reading, whatever produced it — a live call or a batch result.

    Everything between the raw reading and the stored row lives here: the tip/bonus untangling,
    the money repairs, the service rule, the duplicate check. A batch result must go through
    exactly the same steps as a live one, or the two paths would drift apart."""
    try:
        # Grab codes never contain whitespace — the model sometimes inserts a space at the
        # on-screen line wrap, which would defeat the duplicate check
        if data.get("booking_code"):
            data["booking_code"] = re.sub(r"\s+", "", data["booking_code"]).upper() or None
        event_note = _book_event_fee(data)
        # team rule: tip counts as Bonus (col M). The model sometimes reads the additional-income
        # TOTAL (which already includes the tip) as bonus — re-adding the tip then double-counts
        # it. Prefer whichever reading makes the identity net = base + bonus + turbo balance.
        raw_bonus, tip = (data.get("bonus") or 0), (data.get("tip") or 0)
        net, base, turbo = data.get("net_earnings"), data.get("base_fare"), (data.get("turbo") or 0)
        data["bonus"] = raw_bonus + tip
        if tip and net is not None and base is not None \
                and abs(net - (base + raw_bonus + turbo)) <= 0.01 \
                and abs(net - (base + raw_bonus + tip + turbo)) > 0.01:
            data["bonus"] = raw_bonus  # bonus already included the tip
        turbo_note = None
        tip_unsure = tip_maybe_in_bonus(raw_bonus, tip, base)
        filled = None
        if tip_unsure:
            # deriving the base here would balance the identity whichever way the tip went
            turbo_note = tip_unsure_note(raw_bonus, tip)
        else:
            # a passenger block that balances passes the check without a base, and the
            # customer's file still needs one (W50: 36 rows went in empty)
            if extractor.arithmetic_check(data) != "pass" or data.get("base_fare") is None:
                turbo_note = _repair_money(data)
            if extractor.arithmetic_check(data) != "pass":
                filled = _fill_hidden_turbo(data)
                turbo_note = f"{turbo_note} | {filled}" if turbo_note and filled else (filled or turbo_note)
        check = extractor.arithmetic_check(data)
        if tip_unsure and check == "pass":
            check = "no_data"
        if filled and check == "pass" and not net_witnessed(data):
            check = "no_data"
            turbo_note = f"{turbo_note} | {UNWITNESSED_TURBO}"
        conflict = halves_conflict({**data, "note": None,
                                    "file_name": (db.get_trip(trip_id) or {}).get("file_name")})
        if conflict:
            if check == "pass":
                check = "no_data"
            turbo_note = f"{conflict} | {turbo_note}" if turbo_note else conflict
        if event_note:
            turbo_note = f"{turbo_note} | {event_note}" if turbo_note else event_note
        note = data.get("confidence_note")
        if turbo_note:
            note = f"{turbo_note} | {note}" if note else turbo_note
        dup = db.find_job_duplicate(job_id, data.get("booking_code"), trip_id,
                                    base_fare=data.get("base_fare"),
                                    trip_time=extractor.normalize_time(data.get("screen_time")))
        if dup:
            dup_msg = f"รูปนี้ซ้ำกับ {dup['file_name']} (booking code เดียวกัน)"
            note = f"{dup_msg} | {note}" if note else dup_msg
        usage = data.get("_usage", {})
        job = db.get_job_meta(job_id)
        # a lower half shows no service chip: whatever the model named is a guess, and the
        # rider's group is all there is
        guess = None if data.get("kind") == "bottom" else data.get("service_type")
        service, svc_note = normalize_service(guess, job.get("category") if job else None)
        if data.get("kind") in ("full", "bottom") and data.get("passenger_paid") is None and data.get("passenger_total") is None:
            pf_note = "P ว่าง — รูปหุบหัวข้อ 'ค่าโดยสารของผู้โดยสารทั้งหมด' (แจ้งไรเดอร์กางก่อนแคป)"
            note = f"{pf_note} | {note}" if note else pf_note
        if svc_note:
            note = f"{svc_note} | {note}" if note else svc_note
        db.update_trip(trip_id, {
            "status": "done",
            "booking_code": data.get("booking_code"),
            "check_status": check,
            "duplicate_of": dup["id"] if dup else None,
            "service_type": (service or "").strip(),
            "payment_method": extractor.resolve_payment(data),
            "pickup_code": data.get("pickup_province"),
            "dropoff_code": data.get("dropoff_province"),
            "pickup_text": data.get("pickup_text"),
            "dropoff_text": data.get("dropoff_text"),
            "distance_km": data.get("distance_km"),
            "duration_mins": data.get("duration_mins"),
            "net_earnings": data.get("net_earnings"),
            "base_fare": data.get("base_fare"),
            "bonus": data.get("bonus") or 0,  # already includes the tip (resolved above)
            "tip": data.get("tip") or 0,
            "intl_fee": abs(data.get("intl_fee") or 0),
            "turbo": data.get("turbo") or 0,
            "tolls": data.get("tolls") or 0,
            "passenger_total": data.get("passenger_total"),
            "passenger_paid": data.get("passenger_paid"),
            "grab_commission": data.get("grab_commission"),
            "pickup_district": data.get("pickup_district"),
            "dropoff_district": data.get("dropoff_district"),
            "surge": 1 if data.get("surge") else 0,
            "queue_type": data.get("queue_type"),
            "num_stops": data.get("num_stops"),
            "app_fee": data.get("app_fee"),
            "other_adj": data.get("other_adjustments"),
            "discount": data.get("discount"),
            "insurance_fee": data.get("insurance_fee"),
            "passenger_tolls": data.get("passenger_tolls"),
            "fare_refund": data.get("fare_refund"),
            "model": usage.get("model"),
            "prompt_version": usage.get("prompt_version"),
            "tok_in": usage.get("tok_in"),
            "tok_out": usage.get("tok_out"),
            "tok_think": usage.get("tok_think"),
            "trip_time": extractor.normalize_time(data.get("screen_time")),
            "kind": data.get("kind") or "full",
            "note": note,
        })
        return "done"
    except Exception as e:  # noqa: BLE001 - surface any failure on the trip row
        db.update_trip(trip_id, {"status": "error", "error": str(e)[:500]})
        return "error"
    finally:
        db.refresh_job_status(job_id)


def mark_trip_error(trip_id: int, job_id: int, message: str) -> str:
    db.update_trip(trip_id, {"status": "error", "error": str(message)[:500]})
    db.refresh_job_status(job_id)
    return "error"
