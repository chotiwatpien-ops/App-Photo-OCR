# -*- coding: utf-8 -*-
"""A whole trip in one picture is a whole trip even when it is no taller than a long phone screen.

W51 (2026-12-31): 30 whole slips at 0.371-0.413 wide-over-tall sat in the pool as "lower halves"
waiting for a partner that does not exist, because only a picture under 0.36 counted as whole.
What decides is what the picture opens and ends with, never the shape alone: a long top half can
show the booking code AND the passenger's fare and still be a half.
"""
import io
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "backend")

from PIL import Image, ImageDraw, ImageFont                       # noqa: E402

import pairing                                                   # noqa: E402
import pool                                                      # noqa: E402

ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and bool(cond)


CODE = ("Booking ID", "A-TESTTEST12345")                         # not a real booking
INCOME = [("Trip fare", "64"), ("Total trip earnings", "64")]
FARE = [("Paid by passenger", "101"), ("Platform Fee", "-20"), ("Total passenger fare", "81")]
FEE = [("Passenger fare", "81"), ("Trip Earnings", "64"), ("Total", "17")]
PAID_IN = [("Passenger fare", "50"), ("Trip Earnings", "64"), ("Total", "-14")]
FOOT = [("How was your experience?", ""), ("Learn more about how you're being paid.", "")]


def slip(size, above, below, figure_at):
    """A screenshot: these lines, the green figure at this share of the height, then these lines."""
    w, h = size
    im = Image.new("RGB", size, "white")
    draw, font = ImageDraw.Draw(im), ImageFont.load_default(max(17, w // 26))
    step = w // 13

    def write(rows, y):
        for left, right in rows:
            draw.text((w * 0.06, y), left, fill="black", font=font)
            draw.text((w * 0.94, y), right, fill="black", font=font, anchor="ra")
            y += step
    write(above, h * 0.08)
    y = int(h * figure_at)
    for x in range(int(w * 0.05), int(w * 0.25), 8):             # strokes: a solid bar is not a figure
        draw.rectangle((x, y - w * 0.035, x + 3, y + w * 0.035), fill=(30, 170, 80))
    write(below, y + w * 0.1)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


LONG, PHONE = (480, 1280), (864, 1872)                           # 0.375 and 0.462 wide-over-tall
read_figure = pairing._try_amount
pairing._try_amount = lambda *_a: (64.0, [])
role = lambda *a: pairing.inspect(slip(*a))["role"]

check("❗ สลิปครบในรูปเดียว สัดส่วน 0.375 = สลิปเต็ม", role(LONG, [CODE], INCOME + FARE + FEE, 0.3) == "long")
check("❗ แกร็บจ่ายเพิ่ม (ค่าบริการติดลบ) ก็ยังเป็นสลิปเต็ม", role(LONG, [CODE], INCOME + [("Paid by passenger", "70"), ("Platform Fee", "-20"), ("Total passenger fare", "50")] + PAID_IN, 0.3) == "long")
check("❗ สลิปแบบไม่มีการ์ดค่าบริการ แต่เห็นท้ายหน้า = สลิปเต็ม", role(LONG, [CODE], INCOME + FARE + FOOT, 0.44) == "long")
check("❗ จอสัดส่วนปกติที่ย่อจนเห็นครบทั้งเที่ยว = สลิปเต็ม", role(PHONE, [CODE], INCOME + FARE + FEE, 0.3) == "long")
got = role(LONG, [CODE], INCOME + FARE, 0.42)
check("❗ ครึ่งบนที่เห็นรหัสจองและค่าโดยสาร แต่ไม่ถึงท้ายสลิป ยังเป็นครึ่งบน", got == "top", got)
got = role(PHONE, [CODE], INCOME + FARE, 0.5)
check("❗ ครึ่งบนแบบเดียวกันบนจอปกติ ยังเป็นครึ่งบน", got == "top", got)
SAME = [("Trip fare", "64"), ("Total trip earnings", "64"), ("Paid by passenger", "64"), ("App fee", "-1")]
got = role(LONG, [CODE], SAME, 0.42)
check("❗ ผู้โดยสารจ่ายเท่ารายได้คนขับพอดี ไม่ถูกมองเป็นท้ายสลิป", got == "top", got)
got = role(LONG, [("Total trip earnings", "64")], FARE + FEE + FOOT, 0.3)
check("❗ ครึ่งล่างที่ยาวและไม่มีรหัสจอง ยังเป็นครึ่งล่าง", got == "bottom", got)

alone = slip(PHONE, [CODE], INCOME + FARE, 0.5)
lower = slip(PHONE, [], FARE + FEE, 0.08)
plain = slip(PHONE, [CODE], INCOME, 0.6)
check("❗ รูปค้างที่เห็นรหัสจองและค่าโดยสารครบ ถูกบอกว่าข้อมูลครบ", pairing.holds_trip(alone))
check("ครึ่งล่างที่ไม่มีรหัสจอง ไม่ถูกเตือน", not pairing.holds_trip(lower))
check("ครึ่งบนที่ไม่เห็นค่าโดยสาร ไม่ถูกเตือน", not pairing.holds_trip(plain))

pics = {"1": alone, "2": plain}
album = {"week": "Week 14-20 Dec", "group": "2W", "album": "2W ทดสอบ 2 งาน", "pool_id": "p",
         "images": [{"id": "1", "name": "S__1_0.jpg"}, {"id": "2", "name": "S__9_0.jpg"}]}
rep = pool.analyse([album], pics, 1)
left = {x["file"]: x for x in rep["albums"][0]["leftovers"]}
check("❗ รายงานจัดกองติดธงเฉพาะรูปที่ข้อมูลครบ", [bool(left.get(n, {}).get("whole")) for n in ("S__1_0.jpg", "S__9_0.jpg")] == [True, False], left)
check("❗ และเขียนเตือนไว้บนหัวรายงาน", "ค้างทั้งที่ข้อมูลครบทั้งเที่ยว 1 รูป" in pool.render(rep), pool.render(rep)[:300])
pairing._try_amount = read_figure

# Real pictures, on the machine that has them: test-images/ holds passengers' data and is not pushed.
samples = os.path.join(os.path.dirname(__file__), "..", "test-images", "samples")
if os.path.isdir(os.path.join(samples, "whole_short")) and "--real" in sys.argv:
    for folder, want in (("whole_short", "long"), ("half_with_fare", None)):
        for name in sorted(os.listdir(os.path.join(samples, folder))):
            got = pairing.inspect(os.path.join(samples, folder, name))["role"]
            check(f"{folder} {name}", got == want if want else got != "long", got)

print("\nผ่านทั้งหมด ✅" if ok else "\n✗ มีข้อที่ไม่ผ่าน")
sys.exit(0 if ok else 1)
