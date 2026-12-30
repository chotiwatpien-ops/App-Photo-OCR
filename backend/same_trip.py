# -*- coding: utf-8 -*-
"""Two rows that are one trip although their booking codes are not equal letter for letter.

db.trip_key matches codes exactly. Grab prints the code across two lines and the reader slips
at the break: W46 (Fiat 2026-11-11) approved A-AWRFU6TGWWTFAV twice, read once as
'…TGWTFAV' and once as '…TGWWWTFAV', ฿38 counted twice. Two kinds of evidence say "same trip"
without an exact code:

    code    codes at most two letters apart or one cut short, same base fare, and a witness: the
            same distance, or the same pick-up and drop-off
    route   same pick-up, drop-off, distance and base fare (and clock time when both have one) —
            a regular commute can repeat this, so a person decides

Neither is acted on automatically: a row found this way waits in the review queue (SUSPECT in
its note keeps the round from parking it), and a person approves or deletes it."""
import re

SUSPECT = "สงสัยว่าซ้ำ"
CODE, ROUTE = "code", "route"
REASON = {CODE: "เลขจองเกือบเหมือนกันหรืออ่านไม่ครบ ค่ารอบตรงกัน และระยะทางหรือจุดรับส่งตรงกัน",
          ROUTE: "จุดรับ จุดส่ง ระยะทาง และค่ารอบตรงกัน"}
_FOLD = str.maketrans({"O": "0", "Q": "0", "I": "1", "L": "1"})
# A Grab code is 'A-' and 14 random letters. Two different trips whose codes sit two letters apart
# is only unlikely when the codes are that long: short ones (cut off by the reader, or made-up test
# codes like A-VRF00019 / A-VRF00020) are not compared this way.
MIN_CODE = 12
# The reader sometimes stops at that line break: 'A-AWBF7H4W' or 'A-AW6NO6QV...' (W46 had 24, W47
# 54). Such a cut code is the full code it starts, or another code cut at the same letter, when at
# least this much of it survived.
MIN_CUT = 8
# The code never decides alone: from W46 to W53 over a hundred pairs of different trips had codes two
# letters apart. The distance was the only witness until W51 (2026-12-31) counted 17 trips twice: the
# phone's clock covers it on a scrolled slip and the reader guesses. Both places are printed in the
# clear; of those weeks' 2,300 pairs of codes up to three letters apart, none with the same two
# places was two trips.
PLACE_LETTERS = 15
MIN_PLACE = 5


def fold(code) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper()).translate(_FOLD)


def _place(text) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()[:30]


def _letters(text) -> str:
    """A place's letters and digits. Spaces, marks and Thai vowel signs go: the reader varies there."""
    return re.sub(r"[\W_]+", "", (text or "").lower())[:PLACE_LETTERS]


def _same_place(a, b) -> bool:
    a, b = sorted((_letters(a), _letters(b)), key=len)
    return len(a) >= MIN_PLACE and b.startswith(a)


def _same_places(a, b) -> bool:
    return (_same_place(a.get("pickup_text"), b.get("pickup_text"))
            and _same_place(a.get("dropoff_text"), b.get("dropoff_text")))


def _eq(a, b) -> bool:
    return a is not None and b is not None and abs(a - b) < 0.005


def _close(a, b, most=2) -> bool:
    """Edit distance between a and b is at most `most`."""
    if abs(len(a) - len(b)) > most or len(set(a) ^ set(b)) > 2 * most:    # an edit changes two letters at most
        return False
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        if min(cur) > most:
            return False
        prev = cur
    return prev[-1] <= most


def kind(a, b):
    """CODE, ROUTE or None for two rows (dicts with booking_code, base_fare, distance_km,
    pickup_text, dropoff_text, trip_time)."""
    if not _eq(a.get("base_fare"), b.get("base_fare")):
        return None
    ka, kb = a.get("distance_km"), b.get("distance_km")
    ca, cb = fold(a.get("booking_code")), fold(b.get("booking_code"))
    cut, whole = sorted((ca, cb), key=len)
    if len(cut) >= MIN_CODE:
        if (ka is None or kb is None or _eq(ka, kb)) and _close(ca, cb):
            return CODE
        if _same_places(a, b) and _close(ca, cb, 3):
            return CODE
    elif (len(cut) >= MIN_CUT and (whole == cut or len(whole) >= MIN_CODE and whole.startswith(cut))
            and (_eq(ka, kb) or _same_places(a, b))):
        return CODE
    ta, tb = a.get("trip_time"), b.get("trip_time")
    pa, da = _place(a.get("pickup_text")), _place(a.get("dropoff_text"))
    if (_eq(ka, kb) and pa and da and pa == _place(b.get("pickup_text"))
            and da == _place(b.get("dropoff_text")) and (not ta or not tb or ta == tb)):
        return ROUTE
    return None


def same_distance(rows) -> bool:
    """Some two of these rows read the same distance, or one has none to compare."""
    kms = [r.get("distance_km") for r in rows]
    return None in kms or len({round(k, 2) for k in kms}) < len(kms)


class Index:
    """Rows filed by what kind() needs two of them to share (the fare, and the distance or the
    pick-up), so a week is held against years of trips without comparing every pair of one fare."""

    def __init__(self, rows):
        self._by = {}
        for r in rows:
            if r.get("base_fare") is not None:
                fare = round(r["base_fare"], 2)
                for shelf in ((fare,), *self._shelves(r, fare)):
                    self._by.setdefault(shelf, []).append(r)

    @staticmethod
    def _shelves(r, fare):
        km, place = r.get("distance_km"), _letters(r.get("pickup_text"))
        yield fare, "km", None if km is None else round(km, 2)
        if len(place) >= MIN_PLACE:
            yield fare, "from", place[:MIN_PLACE]

    def near(self, row):
        """The rows kind() may call the same trip as `row`, by id."""
        if row.get("base_fare") is None:
            return []
        fare = round(row["base_fare"], 2)
        shelves = ([(fare,)] if row.get("distance_km") is None        # any distance agrees with none
                   else [(fare, "km", None), *self._shelves(row, fare)])
        found = {r["id"]: r for s in shelves for r in self._by.get(s, ())}
        return [found[i] for i in sorted(found)]


def find_twin(row, others):
    """(the first of `others` that is the same trip as `row`, kind) or (None, None)."""
    for o in others:
        if o.get("id") != row.get("id"):
            k = kind(row, o)
            if k:
                return o, k
    return None, None


def groups(rows):
    """[(kind, [rows])] of rows that are one trip. CODE groups join rows by CODE evidence only, so
    a row that merely shares a route never lands in a "counted twice" group; ROUTE groups join the
    remaining ROUTE pairs."""
    index, edges, seen = Index(rows), {CODE: [], ROUTE: []}, set()
    for a in rows:
        for b in index.near(a):
            pair = frozenset((a["id"], b["id"]))
            if len(pair) < 2 or pair in seen:
                continue
            seen.add(pair)
            k = kind(a, b)
            if k:
                edges[k].append((a, b))
    out = []
    code_of = {}
    for k in (CODE, ROUTE):
        parent = {}

        def root(x):
            while parent.get(x, x) != x:
                x = parent[x]
            return x
        rows_of = {}
        for a, b in edges[k]:
            if k == ROUTE and code_of.get(a["id"]) is not None and code_of.get(a["id"]) == code_of.get(b["id"]):
                continue                  # already one trip by its code
            rows_of[a["id"]], rows_of[b["id"]] = a, b
            ra, rb = root(a["id"]), root(b["id"])
            if ra != rb:
                parent[rb] = ra
        members = {}
        for i, r in rows_of.items():
            members.setdefault(root(i), []).append(r)
        for g, ms in members.items():
            ms = sorted(ms, key=lambda r: r["id"])
            out.append((k, ms))
            if k == CODE:
                code_of.update({r["id"]: g for r in ms})
    return out
