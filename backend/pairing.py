# -*- coding: utf-8 -*-
"""Pair half screenshots BEFORE any paid reading — free, local, no Gemini.

A rider often sends one trip as two screenshots: the top half (route, booking code, the big green
'คุณได้รับ ฿X') and the bottom half (fare breakdown). Reading both halves costs two Gemini calls;
if we can tell which two belong together we stitch them and read once.

How a pair is recognised without understanding Thai:
  * top half    — the biggest green number on the screen is 'คุณได้รับ' (net).
  * bottom half — every number on the screen is collected. The net always appears there, either
                  directly ('รวมรายได้จากรอบขับ ฿X' / 'รายได้จากรอบขับ X') or as base + extras
                  (bonus, turbo, tip on car trips), so net == one number or a sum of 2-3 of them.
  * long image  — one screenshot that already shows the whole trip; nothing to pair.
Albums are usually in shooting order, so the nearest file number wins when amounts collide; a
genuine tie is left unpaired rather than guessed — an unpaired half simply takes the old path
(read separately), a wrong pair would be a wrong trip.

Measured on the Phase2 samples (Sep 2026): ~90% of halves paired at ฿0, ~1.8 s per image on a
laptop CPU. Needs `rapidocr_onnxruntime` (see requirements-pairing.txt); imported lazily so the
web app never loads it.
"""
import io
import json
import os
import re
import sys
import time

import numpy as np
from PIL import Image

import threading

_local = threading.local()


def _engine():
    """One OCR engine per thread — the pool job inspects images in parallel."""
    e = getattr(_local, "ocr", None)
    if e is None:
        from rapidocr_onnxruntime import RapidOCR      # heavy; only when pairing is asked for
        e = _local.ocr = RapidOCR()
    return e


# The OCR's angle classifier guesses, line by line, whether text is upside down and turns it
# over if it thinks so. A screenshot is never upside down, so the only thing it can ever do here is
# be wrong — and it was, on the one line that matters: the big '฿ 99' under 'คุณได้รับ' came back
# as '66 串', which is '฿ 99' turned over (and '฿ 97' as '26'). Five tops across NUI, Parichat and
# วิน were filed at ฿66/฿26, found no bottom that agreed, and sat in the pool with their true
# partners one picture away. Every read here goes in the right way up, so the guess is off.
NO_FLIP = {"use_cls": False}


def _read_text(img):
    res, _ = _engine()(np.asarray(img), **NO_FLIP)
    return " ".join(t for _, t, _ in (res or []))


# --- the green amount ---------------------------------------------------------------------
def _green_blocks(a):
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mask = (g > 120) & (g > r + 50) & (g > b + 40)
    blue = (b > 150) & (b > r + 60) & (b > g + 30)          # map routes are blue: skip them
    rows = np.where(mask.sum(axis=1) > 2)[0]
    blocks, start = [], None
    for i, y in enumerate(rows):
        if start is None:
            start = y
        elif y - rows[i - 1] > 3:
            blocks.append((start, rows[i - 1]))
            start = y
    if start is not None:
        blocks.append((start, rows[-1]))
    return mask, [(y0, y1) for y0, y1 in blocks if blue[y0:y1 + 1].sum() < 40]


def _white_blocks(a):
    """Rows of white ink on a dark screen, the way _green_blocks finds the green ones.

    2W-Win Porpla=177 sends 720x1600 screens in the app's dark theme, and there the figure under
    'คุณได้รับ' is printed WHITE (R247 G247 B247), not green. The green finder sees nothing, so
    every top half of that phone came back with no amount and — having no big figure — was filed
    as a bottom: 124 bottoms against 4 tops in one album, and not one of its ~60 trips could be
    paired. Saturated pixels are left out so the map, the route legend and the chips cannot pose
    as writing."""
    lo, hi = a.min(axis=2), a.max(axis=2)
    mask = (lo > 185) & (hi - lo < 32)
    rows = np.where(mask.sum(axis=1) > 2)[0]
    blocks, start = [], None
    for i, y in enumerate(rows):
        if start is None:
            start = y
        elif y - rows[i - 1] > 3:
            blocks.append((start, rows[i - 1]))
            start = y
    if start is not None:
        blocks.append((start, rows[-1]))
    # On a dark screen the LABEL is white too, so a card's row ('รายได้จากรอบขับ … ฿93') lights up
    # as one block spanning the width of the card — 571 to 644 px of a 720 px screen, and the
    # reader took its ฿16 for the fare. The figure under 'คุณได้รับ' stands alone: 102 to 132 px.
    # Green never needed this, because there only the figure is green and the label is not.
    wide = a.shape[1] * 0.5
    out = []
    for y0, y1 in blocks:
        cols = np.where(mask[y0:y1 + 1].sum(axis=0) > 0)[0]
        if len(cols) > 1 and cols[-1] - cols[0] + 1 < wide:
            out.append((y0, y1))
    return mask, out


def _try_amount(im, mask, y0, y1):
    """_amount_from_block that never raises. Every green block on the screen is read now, not
    just the chosen one, and a decoration can crop to a shape the OCR refuses to resize —
    which killed a whole run before this existed. An unreadable block simply has no amount.

    Every caller goes through here. The bottom half's own line did not, and took a run down again
    on 2026-09-06 — a guard only protects the paths that actually use it."""
    try:
        return _amount_from_block(im, mask, y0, y1)
    except Exception:  # noqa: BLE001 — a block we cannot read is a block with no number in it
        return None, []


def _amount_from_block(im, mask, y0, y1):
    """The figure printed in a green block → (best guess, [other plausible readings]).
    The '฿' glyph is sometimes read as a digit glued to the number (฿94 → '494', ฿99 → '899').
    Settled by a second reading with the leftmost green glyph painted out: if that reading is
    the first one minus its first digit, the first "digit" was the '฿'."""
    cols = np.where(mask[y0:y1 + 1].sum(axis=0) > 0)[0]
    h = y1 - y0
    x0, ya = max(0, cols[0] - 3 * h), max(0, y0 - h)
    crop = im.crop((x0, ya, min(im.width, cols[-1] + int(1.5 * h)), min(im.height, y1 + h)))
    scale = max(2, int(140 / max(1, h)))

    def read(c):
        """(digits, was the ฿ recognised as a symbol?) — the second half decides whether the
        first digit is real. '฿43' comes back as 'B43': the currency mark was read AS a mark, so
        every digit after it belongs to the fare. Only when it is read as a digit ('494' for ฿94)
        is there a leading digit to remove."""
        txt = _read_text(c.resize((c.width * scale, c.height * scale), Image.LANCZOS))
        m = None
        for m in re.finditer(r'(?<![\d.])(\d{1,4}(?:\.\d{1,2})?)(?![\d])', txt):
            pass
        if not m:
            return None, False
        before = txt[:m.start()].rstrip()
        return m.group(1), before.endswith(("฿", "B", "b"))

    d1, marked = read(crop)
    gap = max(2, h // 8)
    breaks = np.where(np.diff(cols) > gap)[0]
    if len(breaks) and not marked:
        # Only worth a second look when the ฿ did NOT come through as a symbol. It cost 3 trips
        # in one album to learn the difference: '฿43' read as 'B43' had its 4 taken away as if
        # the 4 were the currency mark, leaving ฿3 — and 43 was the fare.
        first_end = cols[breaks[0]]                            # last column of the leftmost glyph
        crop2 = crop.copy()
        crop2.paste((255, 255, 255), (0, 0, first_end - x0 + gap, crop2.height))
        d2, _ = read(crop2)
        if d2 and d1 and len(d1) == len(d2) + 1 and d1.endswith(d2) and d1[0] in "48B":
            return float(d2), []                              # the '฿' had been read as a 4/8
        if d2 and not d1:
            return float(d2), []
    elif d1 and not marked and len(d1) >= 3 and d1[0] in "48":
        # '฿78' kerned tight enough that the mark leaves no column gap behind it: the check above
        # never runs and 878 stands as the fare. Paint out one glyph's width and read again — if
        # what comes back is exactly the number without its first digit, that digit was the '฿'.
        # Without a gap to corroborate it this is a second reading, not a correction, so it is
        # offered alongside the first and the pairing decides which one its partner agrees with.
        crop2 = crop.copy()
        wide = (cols[-1] - cols[0] + 1) // len(d1)        # one glyph, the figure evenly split
        crop2.paste((255, 255, 255), (0, 0, cols[0] - x0 + wide + gap, crop2.height))
        d2, _ = read(crop2)
        if d2 and d1.endswith(d2) and len(d1) == len(d2) + 1:
            return float(d1), [float(d2)]
    return (float(d1), []) if d1 else (None, [])


def _all_numbers(im):
    """Every number on the screen below the status bar (its clock, '4G', battery % are not
    trip figures — a charging iPhone even paints them green). Returns (sorted set, reading
    order top→bottom) — the order is what lets the fee card be recognised."""
    w = 720
    im = im.crop((0, int(im.height * 0.04), im.width, im.height))
    im2 = im.resize((w, int(im.height * w / im.width)), Image.LANCZOS)
    try:
        res, _ = _engine()(np.asarray(im2), **NO_FLIP)
    except Exception:  # noqa: BLE001 — a page we cannot read has no numbers on it, and one
        return [], []  # picture the OCR refuses must not take the round down with it
    seq = []
    for box, t, _ in sorted(res or [], key=lambda r: (r[0][0][1], r[0][0][0])):
        seq += [float(x) for x in re.findall(r'(?<![\d.:])(\d{1,4}(?:\.\d{1,2})?)(?![\d:])', t)]
    return sorted(set(seq)), seq


# Above this width/height a picture is two screens joined, not one screen. Measured, not chosen:
# the widest of 2,830 single screenshots in this repo is 0.725, and the narrowest of the 608
# pictures Ops joined and sent is 0.895 — two halves of 537px side by side. The first cut was
# 'wider than tall', taken from the 1.37 our own joins produce, and every one of those 608 fell
# under it and was read as a half. How wide a join comes out depends entirely on how wide the
# screenshots going into it were.
JOINED_MIN = 0.80

MAX_FILL = 0.75    # ink density above which a green block is a bar or an icon, not a figure
# The weakest match there is: the figures agree only in the sense that one is a little above the
# other, with nothing on either page to say why. Accepted between neighbours and nowhere else.
NEIGHBOUR_ONLY = 4
MIN_AMOUNT = 15    # no Grab trip nets less than this; a smaller "amount" is a misread digit
# A tall picture is a lower half only when 'คุณได้รับ' opens it. Across 268 tall pictures the
# lower halves carry the figure at 5-9% of the height; a number read at 18-23% is the address or
# the map of a whole slip whose real figure did not read (W46: ฿21 read as 18, ฿110 as 21).
TALL_BOTTOM_MAX = 0.15

# What inspect() answered for a picture is cached on the picture's bytes, which is right until the
# reader itself changes: the '฿78 read as 878' fix shipped and the very next round handed back the
# stored 878, because the same bytes still hashed the same. Bump this whenever inspect() can give
# a different answer for a picture it has already seen, and every cached reading is left behind.
# Kept short — the cache key column holds 40 characters and the md5 takes 32 of them.
# Dark theme or light. Measured over 2,089 real screenshots: the dark ones average 37-42 and
# the light ones 234-247, with nothing whatever in between, so this line can sit anywhere in a
# 190-wide gap. One rider sends one phone, so one folder holds one of these.
DARK_MAX = 140


def theme_of(a):
    """'มืด' | 'สว่าง' from an RGB array."""
    return "มืด" if a.mean() < DARK_MAX else "สว่าง"


def ensure_theme(info, source):
    """Give a reading from before themes existed one now, without redoing its OCR.

    READER is the usual way to throw away stale cache, but every entry in it was read by the
    same OCR that would read it again — only this one extra field is missing, and it is the mean
    brightness of the picture, which costs nothing. Bumping the reader instead would re-OCR a
    week to add a number that no OCR was involved in."""
    if info is not None and not info.get("theme"):
        im = Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source)
        info["theme"] = theme_of(np.asarray(im.convert("RGB")).astype(int))
    return info


# Bumped whenever inspect() would answer differently for a picture it has already seen — the
# pool keeps its verdicts by this key, so a fix reaches nothing in the cache otherwise. r7:
# a small 'คุณได้รับ' low on the screen is a top half (Keang = 67); run #139 carried the fix
# and still paired none of Keang's 134, because every verdict came back from the cache as
# 'bottom' — the code had changed and the key had not. r8: the fare is the topmost small green
# line that READS as money, not the topmost one outright — the map's own green route legend was
# being read instead, and Keang's 13421 was filed as a bottom half with no amount at all.
# r9: every half also carries the phone's clock (info['clock']), read off the status bar, so a
# cached verdict from r8 has no clock and would pair as if the rule below did not exist.
# r10: nothing is turned upside down before it is read (NO_FLIP) — r9 holds '฿99' as 66.
# r11: the black-figure screen (read_black_layout) — r10 holds every one of them as a bottom
# half with no amount and, usually, no clock.
# r14: a whole tall slip is no longer taken for a lower half (TALL_BOTTOM_MAX), and a dark lower
# half is no longer read through its white fare cards as a top.
# r15: cut_top lands above the distance line, not under the status bar (date_bar_cut).
# r16: a whole trip is known by what it shows, not only by being taller than 0.36 (whole_trip).
READER = "r16"

# The status-bar clock: '19:56 น.' — hour and minute, a colon between, no digit touching it on
# the left (the app writes '3.41 km' straight over the clock on a top half, and '314:56' is
# that collision, not a time). A dot is not accepted in place of the colon: '2.27km 20:41'
# would otherwise read as 02:27.
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)")
CLOCK_APART = 3     # minutes; two shots of one trip are seconds apart, not this
# How far apart in the album a shared minute may vouch for. A rider screenshotting their history
# in one sitting puts the same minute on a whole burst — 8 of 2W-NUI=117's pictures share one
# minute, and 31 of its 62 minutes carry four or more. Without a ceiling the clock hands 'these
# two are touching' to every pair in that burst, which is the far-pair rule switched off exactly
# where albums are hardest. Three is the habit the clock was added for (NUI sends its halves
# three apart) and costs nothing: with the ceiling at 3 that album still makes all 116 of its
# pairs, and the pairs it holds at distance 4 and 5 are tier 0, which never needed the clock.
CLOCK_NEAR_MAX = 3


def read_clock(im):
    """Minutes since midnight on the phone's status bar, or None when it cannot be read.

    Only the ink is read: on a top half the app draws the distance ('3.41 km') in grey right
    across the clock, and OCR of the plain crop gets 150 of 234 on an album where the same crop
    with everything but the black strokes painted white gets 222. Where both read, they agreed
    on 146 of 148 and the two disagreements were the plain crop's."""
    band = im.crop((0, 0, int(im.width * 0.5), int(im.height * 0.05)))
    g = np.asarray(band.convert("L"))
    keep = (g > 165) if int(np.median(g)) < 128 else (g < 90)      # dark theme: ink is light
    ink = Image.fromarray(np.where(keep, 0, 255).astype(np.uint8)).convert("RGB")
    try:
        txt = _read_text(ink.resize((ink.width * 3, ink.height * 3), Image.LANCZOS))
    except Exception:  # noqa: BLE001 — a band that will not read is a clock we do not have
        return None
    m = CLOCK.search(txt)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def own_income(im, green_end):
    """What the TOP half says it earned for the ride, from its own 'รายได้จากรอบขับ' card.

    The card sits under the big 'คุณได้รับ' figure and prints the income twice — once as
    'ค่าโดยสารพื้นฐาน 77' and once as the card's own total 'รวมรายได้จากรอบขับ ฿77'. Reading it
    settles what nothing else on the page can. 4W-Home Narumol = 220 leaves 134 halves unpaired
    because the rider's 5% incentive is COLLAPSED on the bottom and absent from the top, so ฿81
    over a bottom earning ฿77 is a real pair that no figure confirms — while ฿52 over a ฿51
    bottom, in ParichatLot16Sep = 819, is two different trips. The top's own card tells them
    apart at a glance: 77 against 77, and 52 against 51.

    A figure printed once is a card the screenshot cut in half, and is not reported. The '฿' is
    read as a leading 1 often enough ('฿193' → '1193') that the stripped form travels alongside
    as an alternative, the way a misread green figure already does.
    """
    if green_end is None or green_end >= im.height - 20:
        return []
    strip = im.crop((0, green_end + 2, im.width, im.height))
    w = 720
    strip = strip.resize((w, max(1, int(strip.height * w / strip.width))), Image.LANCZOS)
    try:
        res, _ = _engine()(np.asarray(strip), **NO_FLIP)
    except Exception:                                    # noqa: BLE001 — no card, no verdict
        return []
    nums = []
    for box, t, _ in sorted(res or [], key=lambda r: (r[0][0][1], r[0][0][0])):
        nums += [float(x) for x in re.findall(r'(?<![\d.:])(\d{1,4}(?:\.\d{1,2})?)(?![\d:])',
                                              (t or "").replace(",", ""))]
    seen = {}
    for n in nums:
        seen[round(n, 2)] = seen.get(round(n, 2), 0) + 1
    out = []
    for v, k in seen.items():
        if k >= 2 and v >= MIN_AMOUNT:
            out.append(v)
            rest = str(int(v))[1:] if v == int(v) and str(int(v)).startswith("1") else ""
            if rest and float(rest) >= MIN_AMOUNT:
                out.append(float(rest))
    return sorted(set(out), reverse=True)


def clock_gap(a, b):
    """Minutes between two halves' clocks, or None when either is unread.

    Round the clock: 23:59 and 00:00 are one minute apart, not 1,439. Riders work past midnight,
    and read the other way the whole burst around 00:00 was vetoed — an exact ฿77 match on two
    touching halves came back as 'two different trips'."""
    ca, cb = a.get("clock"), b.get("clock")
    if ca is None or cb is None:
        return None
    d = abs(ca - cb)
    return min(d, 1440 - d)


def cache_key(md5_hex: str) -> str:
    return f"{READER}:{md5_hex}"


# The history screen puts a date above the trip, and Ops assign the date in the workbook
# themselves, so a real one printed on the picture contradicts the one beside it. Anchored on the
# year and the distance under it, because everything else about that line moves: the month is
# Thai ('24 ก.ค. 2026'), the clock may be 24-hour with no AM/PM, and the app elides the minutes
# to fit ('05:3...'). Demanding two digits and an AM/PM matched the thirty light-theme pictures
# it was written against and nothing at all in the 616 that Ops actually sends.
DATE_BAR = re.compile(r"20\d\d")
UNDER_BAR = re.compile(r"\d[\d.,]*\s*km", re.IGNORECASE)


def text_rows(band):
    """Rows of the band that carry writing, whichever way round the screen is.

    'Dark pixels' finds the text on a light screen and the whole band on a dark one, where the
    ink is the light part — so a dark-theme picture produced one enormous run, no boundary, and
    no cut. Compare against the band's own background instead: the writing is whatever stands
    away from it."""
    g = np.asarray(band.convert("L")).astype(int)
    bg = int(np.median(g))
    return (np.abs(g - bg) > 60).sum(axis=1) > 3


def date_bar_cut(im):
    """Where to cut a top half so the date bar goes with it, or None when there is no bar.

    The bar is the first band of writing on the screen and the line under it ('7.17 km') is the
    next; cutting between the two takes the bar and nothing else."""
    band = im.crop((0, 0, im.width, int(im.height * 0.20)))
    try:
        txt = " ".join(_read_text(
            band.resize((band.width * 2, band.height * 2), Image.LANCZOS)).split())
    except Exception:  # noqa: BLE001 — a band we cannot read is not a bar we can prove
        return None
    # The year alone is not enough: '2026' appears in file names and elsewhere. The distance
    # under it is what says this is the history header and not some other line of writing.
    if not (DATE_BAR.search(txt) and UNDER_BAR.search(txt)):
        return None
    on = text_rows(band)
    runs, start = [], None
    for y, v in enumerate(on):
        if v and start is None:
            start = y
        elif not v and start is not None:
            runs.append((start, y - 1))
            start = None
    if start is not None:
        runs.append((start, len(on) - 1))
    runs = [r for r in runs if r[1] - r[0] >= 8]          # ignore hairlines and specks
    if len(runs) < 2:
        return None                                        # nothing under it to cut above
    # Cut right above the distance line. The first gap is not the place: a screenshot that keeps
    # the phone's status bar has the clock as its first band, and cutting there took the clock and
    # left '11 ต.ค. 2026, 05:15' on W47's pictures (2047_0: cut at 108, the bar ends at 195).
    # The year has to be ABOVE that line too. A picture cut once already opens on '6.08 km', and an
    # address under it such as '2030, Wang Mai' passed the band test, so a second recut took the
    # distance line off (W47 run 4, 2026-11-24). No distance line found, or nothing with a year
    # above it: no cut — a date left on is fixable, a line taken off is not.
    said = []
    for y0, y1 in runs:
        line = band.crop((0, max(0, y0 - 4), band.width, min(band.height, y1 + 5)))
        try:
            said.append(" ".join(_read_text(line.resize((line.width * 2, line.height * 2),
                                                        Image.LANCZOS)).split()))
        except Exception:  # noqa: BLE001 — a line we cannot read is not one we can place
            said.append("")
        i = len(said) - 1
        if UNDER_BAR.search(said[i]) and not DATE_BAR.search(said[i]):
            if i and any(DATE_BAR.search(s) for s in said[:i]):
                return (runs[i - 1][1] + y0) // 2
            return None
    return None


# --- the black-figure screen (Grab on iPhone, Sep 2026) -----------------------------------------
# Grab redrew the trip screen on iPhone: the fare is BLACK, not green, and the clock sits in white
# on a blue pill. Everything above looks for green, so 4W-Taxi Narumol=195's 120 such pictures
# came back as 120 bottom halves with no amount, 12 clocks between them, and nothing paired — and
# one of them was glued to an Android top 345 pictures away because it had no clock to veto it.
# The OCR cannot read the Thai on that screen, but it reads the English the app mixes in, and that
# is enough: every figure that matters stands on a row that begins 'Total', written '฿ 326' (the
# OCR spells the ฿ as B, β or 邮), and only a top half carries the map ('GrabMaps', often 'GraoMaps')
# or the distance ('25.55 km') low on the screen — a bottom scrolled up far enough to show the
# distance shows it in the top quarter. On the whole album this pairs all 60 trips and no wrong one.
BLACK_TOTAL = re.compile(r"^total\b", re.IGNORECASE)
BLACK_BAHT = re.compile(r"^[B฿邮βß]\s?(\d{1,4}(?:\.\d{1,2})?)$")
BLACK_MAPS = re.compile(r"gr[a-z]{1,2}\s?maps", re.IGNORECASE)
BLACK_KM = re.compile(r"\d+\.\d{1,2}\s?km", re.IGNORECASE)
BLACK_TOP_KM = 0.26      # distance below this share of the height = a top half
BLACK_ROW = 0.013        # '฿ 326' and 'Total' on one row: centres within this share of the height
STATUS_BAR = 0.04


def _screen_rows(im):
    """[(y, x, text)] for the whole screen in reading order, y and x as shares of the picture."""
    w = 720
    h = int(im.height * w / im.width)
    try:
        res, _ = _engine()(np.asarray(im.resize((w, h), Image.LANCZOS)), **NO_FLIP)
    except Exception:  # noqa: BLE001 — a screen we cannot read is not this layout
        return []
    return sorted((box[0][1] / h, box[0][0] / w, t) for box, t, _ in (res or []))


def read_black_layout(im, rows=None):
    """{'role', 'amount', 'clock', 'numbers', 'seq'} for the black-figure screen, None for any other.

    Nothing is claimed without a 'Total' row that carries a ฿ figure: that pair of tokens is what
    says this is the new screen, and a green screen that failed to read never has them."""
    rows = _screen_rows(im) if rows is None else rows
    totals = [y for y, _x, t in rows if BLACK_TOTAL.match(t.strip())]
    if not totals:
        return None
    amount = None
    for y, _x, t in rows:
        m = BLACK_BAHT.match(t.strip().replace(",", ""))
        if m and abs(y - totals[0]) <= BLACK_ROW:
            amount = float(m.group(1))
            break
    if amount is None or amount < MIN_AMOUNT:
        return None
    text = " ".join(t for _y, _x, t in rows)
    top = bool(BLACK_MAPS.search(text)) or any(BLACK_KM.search(t) and y > BLACK_TOP_KM for y, _x, t in rows)
    clock = None
    for y, _x, t in rows:
        if y >= STATUS_BAR:
            break
        m = CLOCK.search(t)
        if m:
            clock = int(m.group(1)) * 60 + int(m.group(2))
            break
    seq = []
    for y, _x, t in rows:
        if y >= STATUS_BAR:
            seq += [float(x) for x in re.findall(r'(?<![\d.:])(\d{1,4}(?:\.\d{1,2})?)(?![\d:])', t.replace(",", ""))]
    return {"role": "top" if top else "bottom", "amount": amount, "clock": clock,
            "numbers": sorted(set(seq) | {amount}), "seq": seq}


# --- a whole trip that is not taller than 0.36 ----------------------------------------------------
# The shape alone cannot tell a whole trip from a half. W51 left 30 whole slips in the pool at
# 0.371-0.413 wide-over-tall, waiting for a partner that does not exist, and glued two more into
# one row; the narrowest real half of the 13,115 paired in W51 and W52 is 0.436. What tells them
# apart is what one picture opens and ends with: a top half carries the booking code and stops
# before Grab's fee card is finished, a lower half has the fee card and no code.
BOOKING = re.compile(r"\bA-?[A-Z0-9]{8,}")
# The foot of the page. The app prints it in English on most phones; on a Thai one the OCR cannot
# read it, and the fee card above it says the same.
PAGE_FOOT = re.compile(r"your\s*experience|being\s*paid", re.IGNORECASE)
SCREEN_MIN = 0.43    # a picture narrower than this is taller than any phone screen seen so far


def _seq_of(rows):
    """The figures of these rows, in reading order."""
    return [float(x) for _y, _x, t in rows
            for x in re.findall(r'(?<![\d.:])(\d{1,4}(?:\.\d{1,2})?)(?![\d:])', t.replace(",", ""))]


def _fee_card_closed(seq):
    """Grab's fee card printed to its last line: the passenger's total, the same total again as
    the card's first line, the driver's income, and the difference (negative when Grab paid in).

    The income must already stand twice above it, on its own card. Without that a trip whose
    passenger paid what the driver earned closes on its income card: 47, 47, paid 47, fee 1."""
    return any(a == b >= MIN_AMOUNT and inc >= MIN_AMOUNT and abs(abs(b - inc) - cut) <= 1
               and _printed(seq[:i], inc) >= 2
               for i, (a, b, inc, cut) in enumerate(zip(seq, seq[1:], seq[2:], seq[3:])))


def _below_code(rows):
    """The rows under the booking code, or None when the picture carries no code."""
    at = next((y for y, _x, t in rows if BOOKING.search(t.replace(" ", ""))), None)
    return None if at is None else [r for r in rows if r[0] > at]


def whole_trip(rows):
    """Does one picture run from the booking code to the end of the fare breakdown?"""
    below = _below_code(rows)
    return bool(below) and (_fee_card_closed(_seq_of(below)) or any(PAGE_FOOT.search(t) for _y, _x, t in below))


def holds_trip(source):
    """True when a picture left in the pool already shows the booking code and what the passenger
    paid, so the trip could be read from it alone. Wider than whole_trip() on purpose: a top half
    long enough to show the passenger's card is one of these and stays a half, but if it never
    finds its partner a person has to hear about it."""
    im = Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source).convert("RGB")
    rows = _screen_rows(im.crop((0, 0, im.width, im.height // 2)))   # the code is never lower
    if _below_code(rows) is None:
        return False
    below = _below_code(_screen_rows(im)) or []
    seq = _seq_of(below)
    return bool(_passenger_cards(seq)) or _fee_card_closed(seq) or any(PAGE_FOOT.search(t) for _y, _x, t in below)


def content_ratio(a, white=245, frac=0.003):
    """Width over height of what is actually drawn, ignoring a white mat around it.

    VV = 21 sent every trip as three screens laid side by side — route, 'คุณได้รับ', the fare
    card — pasted onto a portrait page with a white margin above and below. The page measures
    0.71, a phone's shape, so each one read as a half and hunted for a partner it could never
    have; the picture itself is 1.4 wide, three screens' worth, and a whole trip. Rows and
    columns holding at least 0.3% ink count; on the 2,900 pictures of the training folders
    only VV's move from one side of JOINED_MIN to the other."""
    ink = (a < white).any(axis=2)
    rows = np.where(ink.mean(axis=1) > frac)[0]
    cols = np.where(ink.mean(axis=0) > frac)[0]
    if len(rows) < 2 or len(cols) < 2:
        return a.shape[1] / a.shape[0]
    return (cols[-1] - cols[0] + 1) / (rows[-1] - rows[0] + 1)


def inspect(source):
    """source: path or bytes. Returns {'role': 'long'|'top'|'bottom', 'amount', 'numbers', ...}."""
    im = Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source).convert("RGB")
    a = np.asarray(im).astype(int)
    mask, blocks = _green_blocks(a)
    if theme_of(a) == "มืด":
        # The same app in dark mode prints the earnings figure white, not green (Porpla=177).
        # The green map legend still paints blocks all over such a screen, so the switch is made
        # on whether any green block reads as money — not on whether green was found at all. Small
        # green counts: a dark lower half prints its income small and green, and a white ฿91 in
        # its fare cards made it a top half (W47: 9 pairs stuck; of 2,195 dark pictures this
        # changes only such screens, and the 4 white-figure ones still switch).
        def _priced(m, bl, smallest):
            return any((_try_amount(im, m, y0, y1)[0] or 0) >= MIN_AMOUNT for y0, y1 in bl
                       if im.width * smallest <= y1 - y0 <= im.width * 0.16 and y0 > im.height * 0.04)
        if not _priced(mask, blocks, 0.015):
            wmask, wblocks = _white_blocks(a)
            if _priced(wmask, wblocks, 0.055):
                mask, blocks = wmask, wblocks

    def is_text(y0, y1):
        """A printed figure ('฿ 28', '฿ 413') is always wider than it is tall; the green map
        pin, the status-bar icon and other blobs are square or upright. Skip the blobs.

        The density ceiling used to be 0.6, which is where the real figures actually END: across
        the 878 pictures of one week, the fattest '฿86' measured 0.600 exactly and was thrown out
        as a blob, so its half read as a bottom and never found the top it belonged to. Digits
        made of round strokes (8, 6, 0) pack more ink than 7s and 1s, so the ceiling has to sit
        clear of the fullest of them, not on top of it. A solid bar — the thing this rejects —
        measures above 0.9."""
        cols = np.where(mask[y0:y1 + 1].sum(axis=0) > 0)[0]
        if len(cols) < 2:
            return False
        width, height = cols[-1] - cols[0] + 1, y1 - y0 + 1
        fill = mask[y0:y1 + 1, cols[0]:cols[-1] + 1].mean()
        return width >= 1.3 * height and fill < MAX_FILL

    # the big 'คุณได้รับ' figure is ≥5.5% of the width tall; the status bar (top 4% of the
    # screen) can hold a green LINE icon glued to a half-hidden line, so it never counts as big
    big = [(y0, y1) for y0, y1 in blocks
           if im.width * 0.055 <= y1 - y0 <= im.width * 0.16 and y0 > im.height * 0.04 and is_text(y0, y1)]
    small = [(y0, y1) for y0, y1 in blocks
             if im.width * 0.015 <= y1 - y0 < im.width * 0.055 and y0 > im.height * 0.04 and is_text(y0, y1)]
    info = {"width": im.width, "height": im.height, "amount": None, "alts": [],
            "theme": theme_of(a),
            "numbers": [], "seq": [], "cut_top": None}
    big_end = None          # where the green figure ends, so a top half can be read below it
    at = None               # how far down the picture that figure sits
    tall = im.width / im.height < 0.36
    if tall or im.width / im.height > JOINED_MIN or content_ratio(a) > JOINED_MIN:
        # 'long' means 'this picture is a whole trip already — move it, do not look for a
        # partner'. Two shapes qualify. A tall one is a single scrolling screenshot. A WIDE one
        # is two screens someone joined before sending: a phone screen is always taller than it
        # is wide (the widest of 2,830 real screenshots measures 0.725), and the pictures we join
        # ourselves come out at 1.37, so a picture this wide cannot be one screen. Ops dropped an
        # album of pre-joined pictures into the pool and every one of them would have been read
        # as a half, found no partner, and sat there for ever.
        info["role"] = "long"
        if tall and big:
            # A tall picture that OPENS on 'คุณได้รับ' is not a whole trip. Natcha = 32 scrolled
            # the fare breakdown into one capture, 2,155px tall on a 760px screen, with the big
            # figure in the top 9% and no map anywhere — the lower half of a pair, just long.
            # Fifteen of them were called 'long', moved nowhere ('ไม่รู้ประเภทรถ', because the
            # chip lives on the other half) and their fifteen tops sat unpaired beside them. A
            # whole trip in one tall screenshot carries the route and the map above the figure.
            read = {t: _try_amount(im, mask, *t) for t in big}
            priced = [t for t in big if (read[t][0] or 0) >= MIN_AMOUNT]
            if priced:
                y0, y1 = max(priced, key=lambda t: t[1])
                if (y0 + y1) / 2 < im.height * TALL_BOTTOM_MAX:
                    info["role"] = "bottom"
                    info["amount"], info["alts"] = read[(y0, y1)]
                    info["numbers"], info["seq"] = _all_numbers(im)
    elif big:
        # The map carries green of its own — the pick-up pin and the 'เส้นทางที่แนะนำ' legend sit
        # on one row, wide enough to pass for printed text and often TALLER than the ฿ figure
        # underneath. Taking the tallest block therefore picked the map on a whole album of Saver
        # slips: 24 of 26 leftovers read a decoration instead of the fare (฿3352 off one, nothing
        # off the next) and, because the map sits above the 40% line, every one of them was filed
        # as a bottom half with no top to pair with. The fare is the LOWEST green block that reads
        # as money; the map never does. Tallest stays the fallback when none of them read.
        read = {t: _try_amount(im, mask, *t) for t in big}
        priced = [t for t in big if (read[t][0] or 0) >= MIN_AMOUNT]
        y0, y1 = max(priced, key=lambda t: t[1]) if priced else max(big, key=lambda t: t[1] - t[0])
        info["amount"], info["alts"] = read[(y0, y1)]
        at = (y0 + y1) / 2 / im.height
        if at > 0.4:
            info["role"] = "top"                             # route + map above, amount below
            info["cut_top"] = date_bar_cut(im)
            big_end = y1
        else:
            # screenshot that STARTS at 'คุณได้รับ' and continues into the fare breakdown:
            # for pairing it plays the bottom (it carries the net and every breakdown number)
            info["role"] = "bottom"
            info["numbers"], info["seq"] = _all_numbers(im)
    else:
        info["role"] = "bottom"
        if small:
            # The topmost small green line, of those that read as money. Taking the topmost
            # outright let the map decide: 13421 of Keang = 67 draws its 'เส้นทางที่ใช้' legend
            # in green, 14px tall at 47% of the screen, and it sits ABOVE the ฿96 — so the fare
            # was never looked at, the amount came back empty, and the picture was filed as a
            # bottom half although its map, its chip and its 'คุณได้รับ' all say top. Its own
            # neighbour 13422 then had no partner and both sat in the pool. The big-figure
            # branch above learned this same lesson about the map's green; this one had not.
            # Falling back to the topmost keeps a picture whose fare truly is unreadable exactly
            # where it was.
            read = {t: _try_amount(im, mask, *t) for t in small}
            priced = [t for t in small if (read[t][0] or 0) >= MIN_AMOUNT]
            y0, y1 = priced[0] if priced else small[0]
            info["amount"], info["alts"] = read[(y0, y1)]
            # Position decides here too. A screen zoomed out far enough to fit the route, the
            # map AND the first fare card renders everything smaller: Keang = 67 sent 134 such
            # pictures whose 'คุณได้รับ' measured 37px on an 800px screen, under the 44px that
            # marks the big figure, so every one of them fell to this branch and was called a
            # bottom without anyone looking at where the figure sat. It sat at 70% of the
            # height, which is where a top half's amount sits and nowhere a bottom's does — a
            # bottom opens on its income card. The album paired nothing at all: 134 bottoms and
            # not one top between them, on an album whose own name says 67 trips.
            if info["amount"] and (y0 + y1) / 2 > im.height * 0.4:
                info["role"] = "top"
                info["cut_top"] = date_bar_cut(im)
                big_end = y1
        info["numbers"], info["seq"] = _all_numbers(im)
    # A half opens on its fare card or ends on its figure. A figure between the two has the route
    # above it and the breakdown below, and a picture longer than a screen is no single screen:
    # only those are read again for what they open and end with.
    if (info["role"] != "long" and not tall
            and (im.width / im.height < SCREEN_MIN or at is not None and TALL_BOTTOM_MAX < at <= 0.4)
            and whole_trip(_screen_rows(im))):
        info.update(role="long", amount=None, alts=[], numbers=[], seq=[], cut_top=None)
    if info["amount"] is not None and info["amount"] < MIN_AMOUNT:
        # ฿4, ฿8 … are never a fare: the OCR dropped digits (or read the bonus line). Treated
        # as unreadable, so two such misreads can never be glued together as a "฿4 trip".
        info["amount"], info["alts"] = None, []
    black = None
    if info["role"] == "bottom" and info["amount"] is None and not big:
        # Only a screen the green reader found nothing on is asked — every screen it CAN read
        # keeps exactly the answer it had.
        black = read_black_layout(im)
    if black:
        info.update(role=black["role"], amount=black["amount"], alts=[], numbers=black["numbers"],
                    seq=black["seq"], layout="ดำ")
    # The clock on the status bar: the two shots of one trip are taken seconds apart, so their
    # clocks agree, and two halves whose clocks are minutes apart are two trips whatever their
    # figures say. A whole trip in one picture has no partner to compare with. On the black-figure
    # screen the clock is white on blue and the ink-only read drops it; the plain read has it.
    if info["role"] == "long":
        info["clock"] = None
    elif black and black["clock"] is not None:
        info["clock"] = black["clock"]
    else:
        info["clock"] = read_clock(im)
    if info["role"] == "top":
        # One more small read, and only on a top half: the strip under its green figure, where
        # its own income card is printed. It is what decides a pair whose two halves cannot be
        # reconciled from the bottom alone — see own_income().
        info["own_income"] = own_income(im, big_end)
    return info


# --- vehicle type ---------------------------------------------------------------------------
def wheels_from_chip(txt):
    """'2W' | '4W' | None from the words read off the service chip.

    'Standard' used to count as a car. It is not a vehicle at all — it is the tier, and it is
    printed on 'Standard Bike' every bit as much as on 'Standard (JustGrab)'. So a bike whose
    'Bike' the OCR missed while catching 'Standard' came back a car, and the trip was filed under
    4 W Standard: WK36-อาลิฟ, a bike rider, on 2026-09-07. Across 160 slips read for this, not
    one was ever decided by that word — every bike came from 'bike' and every car from
    'car'/'justgrab'/'premium' — so it never bought anything, and it cost that.
    With nothing readable the answer is None, and the album name gets to say instead."""
    t = txt or ""
    if re.search(r"bike", t):
        return "2W"
    # 'Standard | Women driver' names no vehicle in words, and the reader answered None for it,
    # so the job's group decided — and a car sat in 2 W Standard (WK36-ชลิต Home4, Ops,
    # 2026-09-10). Across the week's chips the label appears on the 4 W Taxi riders' slips
    # as well; Ops confirmed it is a car service. The OCR runs the words together in every
    # way ('standardwomen driver', 'standard|womendriver'), so only 'women' next to 'driver'
    # is looked for.
    return "4W" if re.search(r"car|justgrab|premium|women\s*driver", t) else None


def tier_from_chip(txt):
    """'Saver' | 'Standard' | None — the tier is what 'standard' does mean."""
    t = txt or ""
    return "Saver" if re.search(r"saver", t) else ("Standard" if re.search(r"standard|justgrab", t) else None)


def vehicle_type(source):
    """('2W'|'4W'|None, 'Saver'|'Standard'|None) from the service chip printed under the map
    on a top half or a long screenshot ('Saver Bike', 'Standard Bike', 'Standard (JustGrab)',
    'Standard | Car only', 'Saver Car'). Latin text, so the free OCR reads it well; a narrow
    long screenshot is tried again bigger when the first pass finds nothing."""
    im = Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source).convert("RGB")
    for w in (720, 1200):
        txt = _read_text(im.resize((w, int(im.height * w / im.width)), Image.LANCZOS)).lower()
        wheels, tier = wheels_from_chip(txt), tier_from_chip(txt)
        if wheels and tier:
            return wheels, tier
    return wheels, tier
    return wheels, tier


def type_from_album(name):
    """Fallback when the chip cannot be read: '2W93 kanjana standard', '4W67bob', '2W=41 std'."""
    n = (name or "").lower()
    wheels = "2W" if re.search(r"2\s*w", n) else ("4W" if re.search(r"4\s*w", n) else None)
    tier = "Saver" if "saver" in n else ("Standard" if re.search(r"std|standard", n) else None)
    return wheels, tier


def category_folder(wheels, tier):
    """The Inbox category folder ingest understands, or None when either half is unknown."""
    if wheels and tier:
        return f"{wheels[0]} W {tier}"
    return None


# --- matching -----------------------------------------------------------------------------
# Grab's cut is a platform rate, not a free number: every card read off a real slip so far sits
# between 20% and 25% of the passenger fare. Three figures that satisfy a - b = c on a much
# thinner margin are a coincidence somewhere else on the page. On a trip where Grab took nothing
# ('ค่าบริการที่แกร็บได้รับ ฿0') the passenger card offers exactly that: 29 - 28 = 1, a 3% "cut",
# which then decided alone and threw the pair away. Half the smallest real rate leaves room for
# a promotion without letting the coincidences back in.
MIN_CUT = 0.10


def _extra_income(seq, income):
    """The figures of the driver's own 'รายได้เพิ่มเติมที่ไม่หักค่าธรรมเนียม' block.

    The slip is read top to bottom and always in this order: the round income (its line, then
    that block's total), then the extra income a rider keeps whole — turbo, bonus, tip — then the
    passenger's card, which opens with the biggest figure on the page, what the passenger paid.
    So the extras are what lies between the income and the first figure larger than it, and the
    app fee and the discount, which live inside the passenger's card, can never be mistaken for
    them. ฿155 = 148 + a ฿7 turbo is a pair; ฿52 = 51 + the ฿1 app fee is two different trips
    (ParichatLot16Sep = 819, 2026-09-17).
    """
    if not seq or income is None:
        return []
    start = None
    for i, x in enumerate(seq):
        if abs(x - income) < 0.01:
            start = i
        elif start is not None:
            break
    if start is None:
        return []
    out = []
    for x in seq[start + 1:]:
        if x > income + 0.01:                 # the passenger's card has begun
            break
        if abs(x - income) < 0.01 or x <= 0:  # the income printed again, not an extra
            continue
        out.append(x)
    return out


def _fee_card(seq):
    """The 'ค่าบริการที่แกร็บได้รับ' card prints, one under the other: passenger fare a,
    driver income b ('รายได้จากรอบขับ'), Grab's cut a − b (rounded, so ±1). Three consecutive
    figures in reading order that satisfy this name the bottom's income with no Thai needed.
    Returns [(a, b, c)] found."""
    out = []
    for i in range(len(seq) - 2):
        a, b, c = seq[i], seq[i + 1], seq[i + 2]
        if a > b > 0 and 0 < c < b and abs((a - b) - c) <= 1 and c >= MIN_CUT * a:
            out.append((a, b, c))
    return out


def _extras_ok(base, parts):
    """Bonus / turbo / tip are small next to the base fare. A passenger figure or a toll is not
    an 'extra' — 149 + 199 = 348 must never pair a ฿149 bottom with a ฿348 top."""
    return all(0 < x < base for x in parts) and sum(parts) <= 0.5 * base


def _tier_one(net, green, nums):
    if green is not None:
        if abs(green - net) < 0.01:
            return 0
        extras = [n for n in nums if 0 < n < net - green + 0.01]
        for i, x in enumerate(extras):
            if abs(green + x - net) < 0.01 and _extras_ok(green, [x]):
                return 1
            for y in extras[i + 1:]:
                if abs(green + x + y - net) < 0.01 and _extras_ok(green, [x, y]):
                    return 1
    weak = 2 if green is None else 3
    if net in nums:
        return weak
    ns = sorted((n for n in nums if 0 < n < net), reverse=True)   # largest first = the base
    for i, base in enumerate(ns):
        rest = ns[i + 1:]
        for j, y in enumerate(rest):
            if abs(base + y - net) < 0.01 and _extras_ok(base, [y]):
                return weak
            for z in rest[j + 1:]:
                if abs(base + y + z - net) < 0.01 and _extras_ok(base, [y, z]):
                    return weak
    return None


def _printed(seq, v):
    """How many times the slip prints a figure."""
    return sum(1 for x in seq if abs(x - v) < 0.01)


def _printed_twice(seq, v):
    """A figure the slip repeats. The tip is printed as ค่าทิป in the extra-income section,
    again as that section's total, and once more as a deduction inside the passenger card;
    a passenger fare is printed once, which is the whole difference between them."""
    return sum(1 for x in seq if abs(x - v) < 0.01) >= 2


def _card_plus_green(nets, cards, greens):
    """Tier 1 when the top's figure is the card's income PLUS the extras the bottom prints.

    Only that sum, never the income on its own. A bottom cut above the income card still shows
    its extra-income total in green, and that total is money the driver received: what the top
    says they got is income plus it. Parichat W5(1-13) carries both trips in one album — ฿33
    received on one, ฿53 on another (33 and a ฿20 tip) — and the ฿53 trip's bottom prints 33
    inside its own fee card. Accepting the income alone paired the ฿33 top with the ฿53 trip's
    bottom at the strongest tier there is, and the true partner, needing the tip, lost to it."""
    for net in nets:
        for _a, inc, _c in cards:
            for green in greens:
                if abs(green - inc) < 0.01:
                    continue                   # the green IS the income; nothing extra to add
                if abs(net - (inc + green)) < 0.01:
                    return 1
    return None


def _passenger_cards(seq):
    """[(paid, [lines], total)] — the 'ค่าโดยสารของผู้โดยสารทั้งหมด' card, found by its sum.

    It prints what the passenger paid, then the lines taken off it or added back (app fee, carbon
    donation, insurance, the tip, a discount), then รวมค่าโดยสารของผู้โดยสาร. The reader keeps the
    figures but not their signs, so a run 'paid, lines…, total' counts when some choice of signs
    makes it add up — with the total below what was paid, as a tip always takes it down."""
    out = []
    for i, paid in enumerate(seq):
        for k in range(i + 2, min(i + 8, len(seq))):
            total, lines = seq[k], seq[i + 1:k]
            if not (0 < total < paid) or any(x <= 0 or x >= paid for x in lines):
                continue
            for signs in range(1 << len(lines)):
                s = sum(-x if signs >> j & 1 else x for j, x in enumerate(lines))
                if abs(paid + s - total) < 0.01:
                    out.append((paid, list(lines), total))
                    break
    return out


def _tip_in_passenger_card(nets, cards, seq):
    """Tier 3 when what lies between the top's net and the card's income is a line the passenger's
    card takes off its fare — the tip, printed there as '−20' — and that card's total is the very
    fare the fee card starts from.

    2W-Home UploadJab (2026-09-22) sent four tipped trips whose bottom half is cut below the
    driver's extra-income card, so the tip shows once, as the passenger's deduction: ฿58 over a
    card reading 45 − 38 = 7 with 67 − 1 − 1 − 20 = 45 above it. The three-printings rule of
    _tip_gap cannot see that, and 58 is more than half as much again as 38, which the weak
    neighbour rule will not stretch to. The ฿1 fees are never a tip."""
    chains = _passenger_cards(seq)
    for net in nets:
        for fare, inc, _cut in cards:
            gap = net - inc
            if gap < 2:
                continue
            for _paid, lines, total in chains:
                if abs(total - fare) < 0.01 and any(abs(gap - x) < 0.01 for x in lines):
                    return 3
    return None


def _green_is_tip(nets, greens, seq, cards=()):
    """Tier 3 when the bottom's only green figure is the tip, not the round income.

    A bottom cut just below the round-income card opens on 'รายได้เพิ่มเติมที่ไม่หักค่าธรรมเนียม':
    ค่าทิป 20, its total ฿20 in green, then the passenger's card with −20 inside it. Read as the
    income, ฿20 cannot explain a ฿59 top (2W-Home UploadJab 3361 + 3362, 2026-09-22). It is the
    tip when the slip prints it three times and the passenger's card takes it off; the income is
    then the top's net less the tip, and it has to sit below the fare the passenger's card ends on
    by no more than Grab's cut could be."""
    chains = _passenger_cards(seq)
    for net in nets:
        for tip in greens:
            if tip <= 0 or _printed(seq, tip) < 3 or any(abs(tip - c[1]) < 0.01 for c in cards):
                continue                       # a green the fee card names as income is the income
            income = net - tip
            for _paid, lines, total in chains:
                if any(abs(tip - x) < 0.01 for x in lines) and 0.6 * total <= income < total:
                    return 3
    return None


def _extra_printed(seq, income):
    """Does the bottom open with the driver's own extra-income card ('อินเซนทีฟเทอร์โบ 4 ·
    รวมรายได้เพิ่มเติม ฿4') before the passenger's card? The card prints its lines and then their
    total, all small next to the round income. A lone small figure is not that card: Test 8's
    bottoms open with the passenger's ฿90 discount."""
    run = []
    for x in seq or []:
        if x > 0.5 * income:
            break
        if x > 0:
            run.append(x)
    return len(run) >= 2 and abs(run[-1] - sum(run[:-1])) < 0.01


def _by_fee_card(nets, cards, nums, card_figs, neighbours=False, seq=None):
    """Tier 0/1 measured against the income the fee card prints, else tier 4, else None.

    The card is 'ค่าโดยสารของผู้โดยสาร − รายได้จากรอบขับ = ค่าบริการที่แกร็บได้รับ', three figures
    that check each other, so the income in the middle of it is as good as a green one.

    Tier 4 is for the shape Nun = 91 sends: the bottom half is cut below the income card, so the
    only figures on it are the passenger card and the fee card, and the rider's extra income —
    'รายได้เพิ่มเติมที่ไม่หักค่าธรรมเนียม' — sits in a card that is COLLAPSED on the top half and
    absent from the bottom. The net is then a few percent above the income and the difference is
    printed nowhere: 213/203, 71/68, 48/46, 102/97, 249/237 … seventeen consecutive pairs, every
    one of them net above income, fifteen of them by exactly 5%. Nothing on the page can confirm
    such a pair, so it is the weakest evidence there is and pair_album() takes it only between
    two pictures standing next to each other."""
    best = None
    for net in nets:
        for _a, inc, _c in cards:
            if abs(net - inc) < 0.01 and _extra_printed(seq, inc):
                # The bottom adds an incentive to this income, so its rider took home more than
                # the income: a top whose net IS the income is another trip. W50 Aun95: ฿83 = 79
                # + 4 sat on a bottom earning 83 + 4, and the ฿87 top it belonged to lost it.
                continue
            pool = [n for n in nums if n not in card_figs and 0 < n <= 0.5 * inc]
            t = _tier_one(net, inc, pool)
            if t in (0, 1) and (best is None or t < best):
                best = t
    if best is not None:
        return best
    if seq is not None:
        tip = _tip_in_passenger_card(nets, cards, seq)
        if tip is not None:
            return tip
    if not neighbours:
        # The caller cannot weigh this verdict, so it must not hear it. ฿229 over a bottom whose
        # card prints รายได้ 221 is 3.6% above the income — the very shape Nun's real pairs have,
        # and a pair this repo knows to be wrong. No figure on either page can tell the two apart;
        # only standing next to each other can, and only pair_album() knows that.
        return None
    for net in nets:
        for _a, inc, _c in cards:
            if inc < net <= inc * 1.5:
                return NEIGHBOUR_ONLY
    return None


def _tip_gap(nets, greens, seq, card_figs, nums=(), same_shot=False):
    """Tier 3 when the gap between the two halves is a tip, else None.

    A tip has no ceiling: a passenger can add ฿50 to a ฿32 fare, so the rule that keeps a
    passenger figure from posing as a bonus — the extra must be smaller than the income — throws
    real pairs away. Three Home bike trips were left unpaired for exactly this.

    What marks a tip out is that the slip prints it three times over: as ค่าทิป in the driver's
    extra income, again as that section's total, and once more as a deduction inside the
    passenger's card. The figure this rule must never admit, a passenger fare, is printed once —
    ฿348 against an income of 149 with 199 on the page is the wrong pair this guards. Weak by
    design, so pair_album() can only take it as the nearest unambiguous candidate.

    A tip is not always the whole gap. 4W-Home Sirinapa's ฿117 top sits on a bottom reading
    73 + ค่าทิป 40 + อินเซนทีฟเทอร์โบ 4, so the gap is 44 while the figure printed three times
    over is 40: the rule looked for 44, found it once, and threw a correct pair away. What has
    to stay true is that the part with no ceiling is the one the slip repeats, and that what
    rides along with it is an incentive — small next to the fare, never a second fare."""
    for net in nets:
        for green in greens:
            gap = net - green
            if gap <= 0:
                continue
            if abs(gap - green) < 0.01:
                # 'income plus exactly the income again' is not a tip, it is the other half of
                # somebody else's trip: ฿48 over a bottom earning ฿24, shot in the same minute,
                # paired in ParichatLot16Sep = 819 and wrong.
                continue
            if gap >= green and seq and _printed(seq, gap) < 3:
                # A tip may be bigger than the fare (฿78 = 38 + a ฿40 tip, 2W-NUI=117), but then
                # the only thing telling it from a passenger figure is that a tip is printed
                # three times: the line, its section's total, and the passenger's deduction.
                # ฿49 over a ฿22 bottom took its ฿27 passenger total as a tip on two printings.
                continue
            if any(abs(gap - c) < 0.01 for c in card_figs) and not same_shot:
                # The gap is a figure of the fee card, which usually means the top's net is not
                # the driver's take at all but the passenger fare printed at the head of that
                # card — the wrong pair Test 9 caught, a ฿500 top on a bottom earning 426 whose
                # passenger paid 500. Nothing ON THE PAGE tells that apart from 2W-NUI=117's 97,
                # where the ฿10 tip and Grab's ฿10 cut are the same figure and ฿66 = 56 + 10
                # really is what the rider got: both read as 'net = income + cut'. What settles
                # it is off the page — the clock. Two halves shot in the same minute are one
                # trip, so the coincidence has no room left to hide in, and the gap is the tip.
                continue
            if _printed_twice(seq, gap):
                return 3
            for tip in {v for v in seq if 0 < v < gap and _printed_twice(seq, v)
                        and not any(abs(v - c) < 0.01 for c in card_figs)}:
                rest = gap - tip
                if rest <= 0.01 or rest > 0.5 * green:
                    continue
                smalls = [n for n in nums if 0 < n <= 0.5 * green
                          and not any(abs(n - c) < 0.01 for c in card_figs)]
                if any(abs(rest - s) < 0.01 for s in smalls):
                    return 3
                for i, s in enumerate(smalls):
                    if any(abs(rest - s - s2) < 0.01 for s2 in smalls[i + 1:]):
                        return 3
    return None


def match_tier(top, bottom, neighbours=False, same_shot=False):
    """How strongly a top half and a bottom half agree, or None. Evidence is ranked and the
    strongest kind available DECIDES — weaker kinds are never consulted behind it:
      A. the bottom's own green figure ('คุณได้รับ' / 'รวมรายได้จากรอบขับ') is readable:
         tier 0 if it equals the top's net, tier 1 if net = figure + small extras (bonus /
         turbo / tip printed on the bottom; never a figure of the fee card), else no match
      B. no green figure, but the fee card is legible (passenger fare − income = Grab's cut,
         three consecutive figures): same two tiers against that income
      C. neither: tier 2 when the net appears among the bottom's numbers, or is the largest
         of 2-3 of them plus small extras — weak, so pair_album() lets it win only by distance
    Every plausible reading of either figure (the '฿'-as-digit variants) is tried.

    neighbours=True adds one verdict on top of B: NEIGHBOUR_ONLY, where the net is merely a few
    percent above the card's income and nothing explains the difference. It is off by default
    because it cannot stand on its own — pass it only from a caller that knows the two pictures
    are touching, which is pair_album() and, once a pair is already settled, agreed_amount().

    same_shot=True says the phone's clock reads the same minute on both halves, so they are two
    shots of ONE trip. Only one rule asks for it: a gap that equals a figure of the fee card is
    normally Grab's cut posing as a tip, and is only a tip when the two halves are known to be
    the same trip. Never pass it on the strength of the figures themselves."""
    nets = [n for n in [top.get("amount")] + list(top.get("alts") or []) if n is not None and n > 0]
    if not nets:
        return None
    nums = bottom.get("numbers") or []
    seq = bottom.get("seq") or []
    cards = _fee_card(seq)
    card_figs = {x for card in cards for x in card}
    greens = [g for g in [bottom.get("amount")] + list(bottom.get("alts") or []) if g is not None]
    # A green figure the rest of its own page never repeats is a misreading, not evidence. The
    # round income is printed again inside the fare cards, so a real one always turns up in the
    # numbers; '฿72' read as 372 on a page whose largest number is 72 does not. Letting it stand
    # as the strongest evidence blocked a pair its own page could confirm — and because the
    # strongest kind decides alone, nothing weaker was ever consulted behind it.
    if nums and greens:
        greens = [g for g in greens if any(abs(g - n) <= 1 for n in nums)]
    # The first gate, and the only one that reads BOTH halves' own words. Each half prints the
    # ride income — the top inside its own card under the green figure, the bottom as its card's
    # total or in the middle of the fee card — and two halves of one trip print the same figure.
    # When both can be read and they disagree, nothing else on either page can make them a pair:
    # ฿52 over ฿51 in ParichatLot16Sep = 819 is two trips, and it took eight void'd rows to find
    # that out by hand. When they agree it is the strongest thing the pages can say, and it
    # settles the pairs no other rule can — 4W-Home Narumol = 220 strands 134 halves whose 5%
    # incentive is collapsed on one half and missing from the other, so ฿81 sits on ฿77 with the
    # ฿4 printed nowhere. Measured there: 58 of 70 touching pairs recovered, none wrongly.
    own = [v for v in (top.get("own_income") or []) if v]
    bottom_income = [g for g in greens] + [c[1] for c in cards]
    agreed = False
    if own and bottom_income:
        if any(abs(o - b) < 0.01 for o in own for b in bottom_income):
            agreed = True
        # A tipped trip's bottom can carry no income figure of its own to agree with: its green
        # is the tip total (฿20 under a ฿72 = 52 + 20 top) and its fee card is skipped for a cut
        # under MIN_CUT, yet the top's income is printed right there in the fare card. W46 left
        # three such pairs in two albums. The pages do not disagree then, so the gate stays
        # open and the tip rules below decide; the two only count as agreeing when the clocks
        # also read the same minute.
        elif any(abs(o - n) < 0.01 for o in own for n in nums):
            agreed = same_shot
        else:
            return None
    best = None
    if greens:                                                   # A
        for net in nets:
            for green in greens:
                # What may be added to the round income is the driver's own extra income and
                # nothing else — the block _extra_income picks out by its place on the page.
                # The app fee and the discount sit inside the passenger's card below it, and
                # taking them let a ฿52 top pair with a ฿51 bottom (51 + the ฿1 app fee) and a
                # ฿52 with a ฿49 (49 + ฿1 fee + ฿2 discount), both wrong, both in
                # ParichatLot16Sep = 819. A bottom cut above its income card prints the fee
                # card first, so position alone would read Grab's ฿74 cut as extra income and
                # pair a ฿500 top with a ฿426 bottom (Test 9): a figure the fee card names is
                # never the driver's own, wherever it stands. A bottom with no reading order
                # at all — an old row, a fixture — is judged as before, on the small figures.
                extra = [n for n in _extra_income(seq, green) if n not in card_figs]
                pool = ([n for n in extra if n <= 0.5 * green] if seq
                        else [n for n in nums if n not in card_figs and 0 < n <= 0.5 * green])
                t = _tier_one(net, green, pool)
                if t in (0, 1) and (best is None or t < best):
                    best = t
        if best is None:
            best = _tip_gap(nets, greens, seq, card_figs, nums, same_shot)
        # A green figure that agrees with nothing is not the last word. When the bottom is cut
        # above the round-income card, the only green left on the page is the extra-income
        # total: 4W-Home Sirinapa's ฿308 top sits on a bottom whose green reads ฿15, the turbo,
        # while the fee card two cards below prints รายได้จากรอบขับ 293 — and 293 + 15 is 308.
        # The card was never consulted, because the strongest kind of evidence decided alone
        # even when it had decided nothing.
        if best is None and cards:
            best = _card_plus_green(nets, cards, greens)
        if best is None:
            # (the tip-inside-the-passenger-card rule is for bottoms with NO green figure: one
            # that shows its green income also shows the extra-income card a tip would sit in,
            # and _tip_gap reads it there — a passenger line equal to the gap is then a fee or a
            # discount lining up with an incentive printed nowhere, as on Narumol = 220's ฿81/77)
            best = _green_is_tip(nets, greens, seq, cards)
        # Two income cards that agree are evidence in their own right, not a tie-breaker: the
        # pair stands even when no arithmetic on the bottom explains the green figure above.
        return best if best is not None else (1 if agreed else None)
    if cards:                                                    # B (tier 4 only for pair_album)
        t = _by_fee_card(nets, cards, nums, card_figs, neighbours, seq)
        return t if t is not None else (1 if agreed else None)
    for net in nets:                                             # C
        t = _tier_one(net, None, nums)
        if t is not None and (best is None or t < best):
            best = t
    return best if best is not None else (1 if agreed else None)


def matches(top, bottom) -> bool:
    return match_tier(top, bottom) is not None


def agreed_amount(top, bottom):
    """Which reading of the top half its partner actually agrees with.

    A '฿'-as-digit reading travels as an alternative, so a pair can be made on ฿78 while the top
    still says 878. Reporting the primary then writes the wrong fare into the stitched file's own
    name — and that name is what the audit reads back as evidence. Every reading is tried on its
    own and the one that agrees most strongly wins; on a tie the primary keeps it."""
    nets = [n for n in [top.get("amount")] + list(top.get("alts") or []) if n is not None and n > 0]
    best, best_tier = top.get("amount"), None
    for net in nets:
        t = match_tier({"amount": net, "alts": []}, bottom, neighbours=True)
        if t is not None and (best_tier is None or t < best_tier):
            best, best_tier = net, t
    return best


SCREEN_MIN_RATIO = 0.40   # width/height below this is a scrolled long capture, not one screen
SAME_PHONE_TOLERANCE = 0.01


def other_phone(a, b):
    """Two ordinary screens whose shape differs by more than 1% were taken on different phones.

    A long scrolled capture (Natcha = 32's 761×2152 lower halves) is no screen shape at all and
    never counts — its partner is an ordinary screen from the same phone. Missing sizes count as
    the same phone: nothing is refused on a guess."""
    try:
        ra, rb = a["width"] / a["height"], b["width"] / b["height"]
    except (KeyError, TypeError, ZeroDivisionError):
        return False
    if ra < SCREEN_MIN_RATIO or rb < SCREEN_MIN_RATIO:
        return False
    return abs(ra - rb) / max(ra, rb) > SAME_PHONE_TOLERANCE


def pair_album(items):
    """items: list of (key, info) in album order. Returns (pairs, leftovers):
    pairs = [(top_key, bottom_key, distance)], leftovers = unpaired half keys.
    Nearest neighbour wins; an exact tie is left unpaired."""
    order = {k: i for i, (k, _) in enumerate(items)}
    info = dict(items)
    tops = [k for k, d in items if d["role"] == "top"]
    bottoms = [k for k, d in items if d["role"] == "bottom"]
    cands, weak = [], []
    for t in tops:
        for b in bottoms:
            # One rider, one phone, one theme setting for the evening. A dark top and a
            # light bottom are two different people's screens, whatever their figures say.
            if info[t].get("theme") != info[b].get("theme"):
                continue
            # The phone's clock is on both halves. A rider shoots the top and the bottom of a
            # trip seconds apart, so a pair's clocks agree to the minute; halves minutes apart
            # were shot at different times and are two trips, however well their figures agree.
            # And two halves that DO share the minute may stand a few pictures apart in the
            # album — 2W-NUI=117 sends them three apart as a habit — and still be as good as
            # neighbours: the clock says so, where the album order alone could not.
            # ...but the clock is only as good as the reading, and on a small or dark screen
            # it is not good at all: the app draws its own text across the status bar on a top
            # half, and on a bottom half the map sits behind it and swallows the leading digit.
            # 2W-Win Porpla=309 sent four pairs whose two halves both show 12:45, 12:49, 13:36
            # and 16:30 on the screen — read as 02:45, 02:49, 13:56 and 16:36, so every one was
            # vetoed as 'ten hours apart'. Eleven pairs in one week's pool were lost this way,
            # all of them touching. So the clock may overrule the figures across a distance,
            # where a fare matching by accident is the real danger, but not between two halves
            # that stand next to each other: there the album's own order is the better witness.
            dist = abs(order[t] - order[b])
            gap = clock_gap(info[t], info[b])
            if gap is not None and gap >= CLOCK_APART and dist > 1:
                continue
            vouched = gap is not None and gap <= 1 and dist <= CLOCK_NEAR_MAX
            near = dist <= 1 or vouched
            tier = match_tier(info[t], info[b], neighbours=True,
                              same_shot=gap == 0 and dist <= CLOCK_NEAR_MAX)
            if tier is not None:
                if tier == NEIGHBOUR_ONLY:
                    # Nothing on either page confirms this one — only touching does, and even
                    # then it must not be ranked beside real evidence: adjacency outranks tier
                    # here, so a weak neighbour would beat an exact figure 33 pictures away and
                    # Ploy145 (whose pairs really are that far apart) lost 37 correct pairs to
                    # them. It gets its own pass, over the halves nothing else could place.
                    if near:
                        weak.append(((0, tier, dist), t, b))
                    continue
                # Sitting next to each other is evidence in its own right, and until now it
                # counted for nothing until the tiers tied. A rider takes the two shots back to
                # back, so halves 15 pictures apart are a pair only if the rider interleaved
                # trips, which does not happen — while an exact figure matching across that gap
                # happens all the time on an album of similar fares. Ranking the neighbours first
                # cost nothing on the 878 pictures of a real week (every pair there is adjacent)
                # and stopped an exact ฿161 at distance 15 from stealing a bottom off the pair
                # beside it, which orphaned BOTH correct pairs.
                if not near and tier != 0:
                    # Distance is not evidence, it is exposure: the further two halves stand
                    # apart, the more figures lie between them for one to agree with by
                    # accident. So a pair that is not touching has to bring the one kind of
                    # agreement that is hard to reach by accident — the net EQUALS the income,
                    # to the baht. 'Income plus something' does not qualify: three pairs in
                    # 4W-Taxi Trin=238 were joined that way across 33, 48 and 95 pictures, all
                    # three were opened and read, and all three were wrong — the top's own
                    # income card said 109, 94 and 89 where its partner's said 104, 44 and 85.
                    #
                    # Measured over the 20 training albums, 1,085 pairs: of the 129 made at a
                    # distance, 123 already agree exactly. The rule costs six pairs in
                    # 2W-Win Ploy145 — an album Ops uploaded in two blocks, tops then bottoms,
                    # so almost every one of its pairs is far — and nothing anywhere else.
                    # Those six are not lost, they stay in the pool where Ops can see them.
                    # Touching pairs are untouched, and 90 of them rest on weaker evidence
                    # than this, the seventeen of 4W Home Nun = 91 among them. Two halves
                    # whose clocks agree count as touching here: 2W-NUI=117 lost ฿66 = 56 + a
                    # ฿10 tip and ฿78 = 38 + a ฿40 tip to this rule, both three pictures
                    # apart, both shot within the same minute.
                    continue
                if not near and other_phone(info[t], info[b]):
                    # An exact figure across a distance still has to come off one phone. W37's
                    # Parichat = 406 held an Android set (720×1608) dropped among iPhone shots
                    # (870×1882); a ฿20 tip hides from the income line on the bottom, so each
                    # tipped trip's bottom read like another trip's top, and four pairs were
                    # made 8 to 83 pictures apart, every one across the two phones. Over the 17
                    # training albums (1,079 pairs) and Narumol=195 (190) this refuses nothing.
                    continue
                cands.append(((0 if near else 1, tier, dist), t, b))
    cands.sort()

    def greedy(ranked):
        pairs, used = [], set()
        for d, t, b in ranked:
            if t in used or b in used:
                continue
            used.update((t, b))
            pairs.append((t, b, d))
        return pairs

    # 1) pairs that are unambiguous (no other candidate at the same distance)
    best_t, best_b = {}, {}
    for d, t, b in cands:                       # d = (adjacent?, tier, distance)
        best_t.setdefault(t, d)
        best_b.setdefault(b, d)
    tie_t = {t for d, t, _ in cands if d == best_t[t]
             and sum(1 for d2, t2, _ in cands if t2 == t and d2 == d) > 1}
    tie_b = {b for d, _, b in cands if d == best_b[b]
             and sum(1 for d2, _, b2 in cands if b2 == b and d2 == d) > 1}
    sure = greedy([c for c in cands if c[1] not in tie_t and c[2] not in tie_b])
    # 2) the album tells its own habit (bottom after the top, or before); use it to break ties.
    #    With nothing to learn from, a tie stays unpaired rather than guessed.
    #    The habit belongs to the phone, not the album: 4W-Taxi Narumol=195 holds an Android that
    #    sends the bottom first (125 pairs) and an iPhone that sends the top first (59). Asked of
    #    the whole album, the Android's habit settled the iPhone's tie between two ฿219 trips shot
    #    a minute apart and crossed them — each top on the other trip's bottom. One phone makes
    #    one picture size, so the habit is counted per size and the album's only stands in for a
    #    size that has none of its own.
    def lean(ps):
        a = sum(1 for t, b, _ in ps if order[b] > order[t])
        return (a > len(ps) - a) - (a < len(ps) - a)

    def size(k):
        return info[k].get("width"), info[k].get("height")

    album_habit = lean(sure)
    by_size = {}
    for p in sure:
        by_size.setdefault(size(p[0]), []).append(p)
    habits = {s: lean(ps) or album_habit for s, ps in by_size.items()}
    if not album_habit and not any(habits.values()):
        pairs = sure
    else:
        settled = {(t, b) for t, b, _ in sure}

        def habit_of(c):
            return habits.get(size(c[1]), album_habit)

        def rank(c):
            return c[0], 0 if (order[c[2]] - order[c[1]]) * habit_of(c) > 0 else 1
        # a phone with no habit to go on keeps its ties unpaired, as the whole album used to
        pairs = greedy(sorted((c for c in cands if habit_of(c) or (c[1], c[2]) in settled), key=rank))
    pairs = [(t, b, d[2]) for t, b, d in pairs]  # report the file distance, not the rank
    used = {k for t, b, _ in pairs for k in (t, b)}
    if weak:
        # Second pass, over what is left: two neighbours whose only agreement is that one figure
        # sits a little above the other. It can take nothing away from the pass above.
        rest = [c for c in sorted(weak) if c[1] not in used and c[2] not in used]
        for t, b, d in greedy(rest):
            pairs.append((t, b, d[2]))
            used.update((t, b))
    leftovers = [k for k in tops + bottoms if k not in used]
    return pairs, leftovers


def stitch(top_img, bottom_img, side_by_side=True, gap=16, cut_top=None):
    A, B = (x if isinstance(x, Image.Image) else Image.open(x).convert("RGB") for x in (top_img, bottom_img))
    if cut_top:
        A = A.crop((0, cut_top, A.width, A.height))       # the date bar never reaches the join
    if side_by_side:
        out = Image.new("RGB", (A.width + gap + B.width, max(A.height, B.height)), "white")
        out.paste(A, (0, 0))
        out.paste(B, (A.width + gap, 0))
    else:
        out = Image.new("RGB", (max(A.width, B.width), A.height + gap + B.height), "white")
        out.paste(A, (0, 0))
        out.paste(B, (0, A.height + gap))
    return out


# --- CLI: dry run on a folder -------------------------------------------------------------
def _natural(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def album_of(name):
    """Which album a picture belongs to. Files now arrive as 'album/photo.jpg' when a training
    set is dropped in as whole album folders, and the folder is the better answer — a name built
    from the full path put a separator in every output file name and the writes all failed."""
    head, _, tail = name.replace("\\", "/").rpartition("/")
    return head or re.sub(r'^LINE_ALBUM_|_\d{6}_\d+\.\w+$', '', tail)


PAIRED_DIR = "1 จับคู่ได้"
LEFT_DIR = "2 จับคู่ไม่ได้"


def why_left(i):
    """Why this half is still on its own, in the words the pool report uses."""
    if i["role"] == "top" and i["amount"] is None:
        return "อ่านยอดไม่ออก"
    return "ไม่มีคู่ที่ยอดตรง"


def _images_under(src):
    """Every picture in the folder and in one level of album folders below it, as paths
    relative to src. A training set arrives as whole LINE albums, not loose files."""
    out = []
    for f in sorted(os.listdir(src), key=_natural):
        p = os.path.join(src, f)
        if os.path.isdir(p):
            out += [os.path.join(f, g) for g in sorted(os.listdir(p), key=_natural)
                    if g.lower().endswith((".jpg", ".jpeg", ".png"))]
        elif f.lower().endswith((".jpg", ".jpeg", ".png")):
            out.append(f)
    return out


def run_folder(src, out=None, log=print):
    files = _images_under(src)
    t0 = time.time()
    info = {f: inspect(os.path.join(src, f)) for f in files}
    pairs, leftovers = [], []
    longs = [f for f in files if info[f]["role"] == "long"]
    for alb in sorted({album_of(f) for f in files}):
        p, l = pair_album([(f, info[f]) for f in files if album_of(f) == alb])
        pairs += p
        leftovers += l
    if out:
        # Two folders, because the two piles are read for different reasons: the first to spot a
        # pair that should never have been made, the second to see what the reader still cannot
        # do. The leftovers carry their role, what was read off them and why they are here, so
        # the folder can be judged without opening anything else.
        import shutil
        paired, left_dir = os.path.join(out, PAIRED_DIR), os.path.join(out, LEFT_DIR)
        os.makedirs(paired, exist_ok=True)
        os.makedirs(left_dir, exist_ok=True)
        for i, (t, b, d) in enumerate(pairs, 1):
            tn, bn = (re.search(r'(\d+)\.\w+$', x).group(1) for x in (t, b))
            gap = f"_ห่าง{d}" if d > 3 else ""          # a pair from opposite ends of the album
            stitch(os.path.join(src, t), os.path.join(src, b)).save(
                os.path.join(paired, f"{i:03d}_{album_of(t)}_฿{info[t]['amount']:g}_{tn}+{bn}{gap}.jpg"),
                quality=88)
        for i, f in enumerate(sorted(leftovers, key=_natural), 1):
            n = info[f]
            amt = f"฿{n['amount']:g}" if n["amount"] is not None else "ไม่มียอด"
            side = {"top": "บน", "bottom": "ล่าง", "long": "ยาว"}.get(n["role"], n["role"])
            base = re.search(r'(\d+)\.\w+$', f).group(1)
            shutil.copy2(os.path.join(src, f),
                         os.path.join(left_dir, f"{i:03d}_{side}_{amt}_{why_left(n)}_{base}.jpg"))
        with open(os.path.join(out, "pairing.json"), "w", encoding="utf-8") as fh:
            json.dump({"pairs": pairs, "leftovers": leftovers, "long": longs, "info": info}, fh, ensure_ascii=False, indent=1)
    halves = len(files) - len(longs)
    log(f"{src}: {len(files)} รูป · รูปยาว {len(longs)} · ครึ่งรูป {halves} → จับคู่ได้ {len(pairs)} คู่ "
        f"({100 * 2 * len(pairs) / max(1, halves):.0f}% ของครึ่งรูป) · เหลือ {len(leftovers)} · {time.time() - t0:.0f} วิ")
    return pairs, leftovers, longs, info


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        print("ใช้: python backend/pairing.py <โฟลเดอร์รูป> [โฟลเดอร์ผลลัพธ์]")
        sys.exit(1)
    run_folder(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else sys.argv[1].rstrip("/\\") + " - จับคู่")
