"""The cross-week check gives the same answer as before, fast enough for a whole week on Render.

W50's close plan failed twice on 2026-12-19: the audit matched 4,410 rows against every counted
row of the same fare while its transaction sat open, Render took minutes, and the server dropped
the connection before the COMMIT. match_counted now holds a row only against candidates of its own
fare and distance, and the callers match after letting go of the connection.

    python test_counted_elsewhere_fast.py
"""
import os
import random
import sys
import time

os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db  # noqa: E402
import same_trip  # noqa: E402

ok = True


def check(name, cond, got=None):
    global ok
    print(("✅" if cond else "✗"), name, "" if cond or got is None else f"→ {got}")
    ok = ok and cond


def old_match(rows, counted):
    """counted_elsewhere's matching as it was before 2026-12-19: every candidate of the fare."""
    by_key, by_fare = {}, {}
    for t in counted:
        by_key.setdefault(db.trip_key(t), t)
        by_fare.setdefault(t["base_fare"], []).append(t)
    out = {}
    for r in rows:
        if not r["booking_code"]:
            continue
        twin = by_key.get(db.trip_key(r))
        near = None if twin else next((t for t in by_fare.get(r["base_fare"], ())
                                       if same_trip.kind(r, t) == same_trip.CODE), None)
        if twin or near:
            out[r["id"]] = (twin or near, bool(twin))
    return out


def code(rng):
    return "A-" + "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(12))


def week(rng, n, start, pool=None):
    """n rows with the fares and distances a week has: a few dozen common fares, km to 0.01."""
    out = []
    for i in range(n):
        if pool and rng.random() < 0.15:                      # a repeat of a counted trip
            t = dict(rng.choice([p for p in pool if p["booking_code"]]))
            c = t["booking_code"]
            roll = rng.random()
            if roll < 0.4:
                c = c[:-1] + ("X" if c[-1] != "X" else "Y")   # one letter misread
            elif roll < 0.6:
                c = c[:8]                                     # cut short
            elif roll < 0.7:
                t["distance_km"] = None                       # distance not read
            t["booking_code"] = c
        else:
            t = {"booking_code": code(rng) if rng.random() > 0.02 else None,
                 "base_fare": rng.choice([25, 28, 30, 32, 35, 40, 45, 50, 55, 60, 75, 90, 103.5]),
                 "distance_km": None if rng.random() < 0.05 else round(rng.uniform(0.5, 30), 2),
                 "trip_time": None, "pickup_text": None, "dropoff_text": None}
        t["id"] = start + i
        out.append(t)
    return out


rng = random.Random(50)
counted = week(rng, 12000, 1)
rows = week(rng, 4410, 100000, pool=counted)

t0 = time.perf_counter()
new = db.match_counted(rows, counted)
t_new = time.perf_counter() - t0
t0 = time.perf_counter()
old = old_match(rows, counted)
t_old = time.perf_counter() - t0

check(f"same answer as before on 4,410 rows against 12,000 counted ({len(old)} found)",
      {k: (v[0]["id"], v[1]) for k, v in new.items()} == {k: (v[0]["id"], v[1]) for k, v in old.items()},
      f"{len(new)} vs {len(old)}")
check("the repeats are found at all (misread, cut, no distance)", len(new) > 400, len(new))
check(f"at least 5x faster ({t_old:.2f} s → {t_new:.2f} s)", t_new * 5 < t_old, f"{t_old:.2f} → {t_new:.2f}")
check("a row with no booking code is nobody's repeat",
      all(r["id"] not in new for r in rows if not r["booking_code"]))

print("ผ่านทั้งหมด ✅" if ok else "มีข้อไม่ผ่าน ✗")
sys.exit(0 if ok else 1)
