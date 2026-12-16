# -*- coding: utf-8 -*-
"""A bottom half that prints the driver's extra income cannot belong to a top whose net equals its
round income alone (W50 Aun95, 2026-12-16).

Two cars shot one after another both earned a ฿4 turbo: ฿87 = 83 + 4 and ฿83 = 79 + 4. The ฿83 top
took the bottom whose round income is 83 as an exact match, although that bottom prints the turbo
it adds on, and the ฿87 top was left with the other one. The same happened at ฿108 = 103 + 5 next
to a ฿108 round income. The readings are pairing.inspect's own for those eight pictures.
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "backend")

import pairing                                                   # noqa: E402

ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def top(amount, clock):
    return {"role": "top", "amount": amount, "alts": [], "theme": "สว่าง", "numbers": [], "seq": [],
            "own_income": [], "clock": clock, "width": 1170, "height": 1260}


def bottom(seq, clock):
    return {"role": "bottom", "amount": None, "alts": [], "theme": "สว่าง", "numbers": sorted(set(seq)),
            "seq": list(seq), "clock": clock, "width": 1170, "height": 1260}


ALBUM = [  # album order, as Ops uploaded it
    ("093", top(87, 1092)), ("094", bottom([4, 4, 134, 20, 4, 110, 110, 83, 28], 1092)),
    ("097", top(83, 1093)), ("098", bottom([4, 4, 121, 20, 4, 97, 97, 79, 18], 1093)),
    ("178", top(113, 1101)), ("179", bottom([5, 5, 108, 20, 3, 50, 135, 135, 108, 27], 1101)),
    ("180", top(108, 1101)), ("181", bottom([5, 5, 107, 20, 49, 136, 136, 103, 33], 1102)),
    # #61875, approved: ฿92 = 88 + 4 took the bottom earning 92 + 5
    ("042", top(92, 1086)), ("043", {**bottom([88, 4, 4, 129, 20, 109, 109, 88, 21], 1086), "amount": 88}),
    ("045", top(97, 1086)), ("046", bottom([5, 5, 142, 20, 4, 118, 118, 92, 26], 1087)),
]
info = dict(ALBUM)
check("฿83 ไม่ใช่คู่ของครึ่งล่างที่รายได้จากรอบขับ 83 แต่พิมพ์ Turbo 4 ไว้",
      pairing.match_tier(info["097"], info["094"], neighbours=True) is None,
      pairing.match_tier(info["097"], info["094"], neighbours=True))
check("฿108 ไม่ใช่คู่ของครึ่งล่างที่รายได้ 108 แต่พิมพ์ Turbo 5 ไว้",
      pairing.match_tier(info["180"], info["179"], neighbours=True) is None,
      pairing.match_tier(info["180"], info["179"], neighbours=True))
check("฿87 = 83 + Turbo 4 ยังเป็นคู่", pairing.match_tier(info["093"], info["094"], neighbours=True) == 1)
check("฿83 = 79 + Turbo 4 ยังเป็นคู่", pairing.match_tier(info["097"], info["098"], neighbours=True) == 1)
for group, want in ((ALBUM[:4], [("093", "094"), ("097", "098")]), (ALBUM[4:8], [("178", "179"), ("180", "181")]),
                    (ALBUM[8:], [("042", "043"), ("045", "046")])):
    pairs, left = pairing.pair_album(group)
    check(f"จับคู่ถูกทุกคู่: {want}", sorted((t, b) for t, b, _ in pairs) == want and not left, (pairs, left))

sys.exit(0 if ok else 1)
