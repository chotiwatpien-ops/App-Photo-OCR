# -*- coding: utf-8 -*-
"""A car slip whose 'รายได้จากรอบขับ' section is folded shut keeps the base the Grab card prints.

W51, 2026-12-22: 98 car rows (albums พี่นัน 59 งาน, 54Jobs 21Dec) showed no base fare line, so
_repair_money set base = net − bonus − turbo with the folded turbo read as 0: #64044 got base 126
where the card 'ค่าบริการที่แกร็บได้รับ' prints ค่าโดยสาร 159 · รายได้จากรอบขับ 120 · แกร็บ 39.
The base is the fare less Grab's cut; the ฿6 above it is the folded incentive, which the team rule
of 2026-08-24 (_fill_hidden_turbo) already fills into turbo and holds for a person.

    python test_folded_income.py
"""
import os
import sys

os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import extractor  # noqa: E402
from pipeline import UNWITNESSED_TURBO, _fill_hidden_turbo, _repair_money, net_witnessed  # noqa: E402

ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def read(data):
    """apply_extraction's money steps for one full slip: (row, check, note)."""
    d = {"bonus": 0, "turbo": 0, "tolls": 0, "net_earnings_left_panel": None, **data}
    note = None
    if extractor.arithmetic_check(d) != "pass" or d.get("base_fare") is None:
        note = _repair_money(d)
    filled = None
    if extractor.arithmetic_check(d) != "pass":
        filled = _fill_hidden_turbo(d)
    chk = extractor.arithmetic_check(d)
    if filled and chk == "pass" and not net_witnessed(d):
        chk = "no_data"
        filled = f"{filled} | {UNWITNESSED_TURBO}"
    return d, chk, " | ".join(x for x in (note, filled) if x)


# #64044, 4W Phase3 พี่นัน 59 งาน: the numbers the reader stored, base not read
row = {"net_earnings": 126.0, "base_fare": None, "passenger_total": 159.0, "grab_commission": 39.0}
d, chk, note = read(row)
check("#64044 base = the card's รายได้จากรอบขับ 120, not the net 126", d["base_fare"] == 120, d["base_fare"])
check("#64044 the ฿6 above it goes to turbo (team rule 2026-08-24)", d["turbo"] == 6, d["turbo"])
check("#64044 is held for a person, not passed", chk != "pass", chk)
check("and its note says the card may print ฿1 more", "1 บาท" in note, note)

# the other W51 shapes: net − card = 2..12
for net, pt, gc in ((71, 88, 20), (196, 249, 62), (154, 184, 37), (49, 61, 14)):
    d, chk, _ = read({"net_earnings": float(net), "base_fare": None,
                      "passenger_total": float(pt), "grab_commission": float(gc)})
    check(f"net {net}: base {pt - gc}, turbo {net - (pt - gc)}",
          (d["base_fare"], d["turbo"]) == (pt - gc, net - (pt - gc)), (d["base_fare"], d["turbo"]))

# the two figures disagree too much to call it an incentive: nothing is invented
d, chk, note = read({"net_earnings": 190.0, "base_fare": None, "passenger_total": 159.0, "grab_commission": 39.0})
check("a gap far above the card (71 on 119): base stays empty", d["base_fare"] is None, d["base_fare"])
d, chk, note = read({"net_earnings": 100.0, "base_fare": None, "passenger_total": 159.0, "grab_commission": 39.0})
check("net below the card: base stays empty", d["base_fare"] is None, d["base_fare"])

# what must not change
d, chk, _ = read({"net_earnings": 120.0, "base_fare": None, "passenger_total": 159.0, "grab_commission": 39.0})
check("card = net: base from the identity, passes", (d["base_fare"], chk) == (120, "pass"), (d["base_fare"], chk))
d, _, _ = read({"net_earnings": 104.0, "base_fare": None, "turbo": 5.0})
check("no Grab card (cut slip, #8725): base = net − turbo as before", d["base_fare"] == 99, d["base_fare"])
d, chk, _ = read({"net_earnings": 126.0, "base_fare": 120.0, "turbo": 6.0, "passenger_total": 159.0,
                  "grab_commission": 39.0})
check("a base the reader saw is never touched", (d["base_fare"], d["turbo"], chk) == (120, 6, "pass"),
      (d["base_fare"], d["turbo"], chk))

print("ผ่านทั้งหมด ✅" if ok else "มีข้อไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
