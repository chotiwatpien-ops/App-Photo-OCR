# -*- coding: utf-8 -*-
"""Storage layer — SQLAlchemy Core so the same code runs on SQLite (local) and Postgres (Neon).

Images are kept as blobs only while a job is under review and cleared on commit,
so the database stays small enough for a free Postgres tier.
"""
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import (BigInteger, Column, Float, Integer, LargeBinary, MetaData, String, Table, Text,
                        case, create_engine, delete, event, func, insert, or_, select, text, update)

from config import DATABASE_URL

_is_sqlite = DATABASE_URL.startswith("sqlite")
# No ping before each use: the runners sit in the US and the database in Singapore, so the ping
# was one more round trip on every hand-out, and reading one row takes about 4 (W47 #522: 110
# hand-outs for 27 rows). A connection is replaced once it is 4 minutes old instead, inside the
# 5 idle minutes after which Neon suspends and drops it.
engine = create_engine(
    DATABASE_URL, future=True,
    **({"connect_args": {"check_same_thread": False, "timeout": 10}} if _is_sqlite else {"pool_recycle": 240}),
)
meta = MetaData()

# What the database cost a stretch of work: statements, the seconds they took, and how many times
# a connection was handed out. The round logs it per step to tell a slow step's database time
# from its Drive and Gemini time. The database is in Singapore and the runners in the US (W46,
# 2026-11-15).
DB_COST = {"statements": 0, "seconds": 0.0, "checkouts": 0}


def _start_clock(conn, cursor, statement, params, context, executemany):
    conn.info["pocr_t0"] = time.perf_counter()


def _stop_clock(conn, cursor, statement, params, context, executemany):
    DB_COST["statements"] += 1
    DB_COST["seconds"] += time.perf_counter() - conn.info.pop("pocr_t0", time.perf_counter())


def _checkout(dbapi_conn, record, proxy):
    DB_COST["checkouts"] += 1


event.listen(engine, "before_cursor_execute", _start_clock)
event.listen(engine, "after_cursor_execute", _stop_clock)
event.listen(engine.pool, "checkout", _checkout)


def db_cost_since(before: dict) -> str:
    """'ฐานข้อมูล 120 คำสั่ง 31 วิ · เชื่อมต่อ 40 ครั้ง' for the work done since `before`."""
    n = DB_COST["statements"] - before["statements"]
    s = DB_COST["seconds"] - before["seconds"]
    k = DB_COST["checkouts"] - before["checkouts"]
    return f"ฐานข้อมูล {n:,} คำสั่ง {s:.0f} วิ · เชื่อมต่อ {k:,} ครั้ง"

jobs = Table(
    "jobs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("driver_name", Text, nullable=False),
    Column("sheet", Text, nullable=False, default="Trips"),
    Column("date_from", String(10), nullable=False),
    Column("date_to", String(10), nullable=False),
    Column("status", String(16), nullable=False, default="running"),  # running | review | committed
    Column("created_at", String(19), nullable=False),
    Column("category", String(32)),      # team's vehicle group: 4 W Standard | 4 W Saver | 2 W Standard | 2 W Saver
    Column("folder_name", Text),         # original rider folder path on Drive (mirrored into Exports)
    Column("admin", String(64)),         # which admin's folder the photos came from
    Column("drive_folder_id", String(64), index=True),  # the rider folder itself — survives renames
)

trips = Table(
    "trips", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", Integer, nullable=False, index=True),
    Column("file_name", Text, nullable=False),
    Column("image_path", Text),            # legacy local path (pre-blob); unused for new rows
    # Kept ONLY for images a person still has to look at. Drive-sourced photos are not stored
    # here at all: every copy in and out of the database counts against Neon's network
    # transfer, and 9,900 photos moving twice each is what used the free 5 GB in four days.
    Column("image_blob", LargeBinary),
    Column("image_mime", String(32)),
    Column("status", String(16), nullable=False, default="pending"),  # pending | done | error
    Column("error", Text),
    Column("trip_date", String(10)),
    Column("trip_time", String(5)),
    Column("service_type", Text),
    Column("payment_method", Text),
    Column("pickup_code", Text),
    Column("dropoff_code", Text),
    Column("pickup_text", Text),
    Column("dropoff_text", Text),
    Column("distance_km", Float),
    Column("duration_mins", Float),
    Column("net_earnings", Float),
    Column("base_fare", Float),
    Column("intl_fee", Float, default=0),
    Column("bonus", Float, default=0),
    Column("turbo", Float, default=0),
    Column("tolls", Float, default=0),
    Column("tip", Float, default=0),          # ค่าทิป — folded into Bonus (M) for the sheet's J=K+M+N
    Column("passenger_total", Float),      # รวมค่าโดยสารของผู้โดยสาร (total incl. fees/discounts)
    Column("passenger_paid", Float),       # ยอดที่ผู้โดยสารชำระ (what the passenger paid) — the team's "Passenger Fare"
    Column("grab_commission", Float),
    Column("pickup_district", Text),
    Column("dropoff_district", Text),
    Column("surge", Integer, default=0),
    Column("queue_type", Text),
    Column("num_stops", Integer),
    Column("app_fee", Float),
    Column("other_adj", Float),
    # the passenger's fare block, one line each (extractor.PASSENGER_LINE_PROPS) — signs as printed
    Column("discount", Float),             # ส่วนลด (+)
    Column("insurance_fee", Float),        # ค่าธรรมเนียมซื้อประกันภัยการเดินทางเพิ่มเติม (−)
    Column("passenger_tolls", Float),      # ค่าทางด่วน on the passenger's side (−)
    Column("fare_refund", Float),
    Column("model", Text),
    Column("prompt_version", String(10)),  # extractor.ReadRequest.version; NULL = not recorded
    Column("tok_in", Integer),
    Column("tok_out", Integer),
    Column("tok_think", Integer),
    Column("note", Text),
    Column("booking_code", Text, index=True),
    Column("check_status", String(8)),     # pass | fail | no_data
    Column("duplicate_of", Integer),
    Column("committed", Integer, nullable=False, default=0),
    Column("auto_approved", Integer, nullable=False, default=0),  # 1 = committed by ingest, not a person
    Column("source_url", Text),                                   # Drive link to the original image
    Column("customer_image", Text),       # the delivered image's file name (e.g. 'นภสิทธิ์7.jpg') — traceback from Sheet1
    Column("kind", String(8)),            # full | top | bottom — which part of the trip screen the image shows
    Column("merged_into", Integer),       # bottom half folded into this trip id (status becomes 'merged')
    Column("image_hash", String(40), index=True),    # sha1 of the image — catches re-uploaded duplicates
    Column("batch_name", String(200), index=True),   # set while a batch holds this image
    # Which album this picture was sent in — the rider who handed it over, which is NOT the rider
    # whose folder it ended up in: the pool files a trip under whoever still has a seat, so ป๋อง's
    # album came back under สรธร one round and ธีรพงศ์ the next. Filled from pool_sources below.
    Column("source_album", Text),
)

# What the pool knows and nothing downstream can work out again: which album a file came out of.
# A stitched pair carries the album in its name, but a long screenshot keeps the name the phone
# gave it, and a picture Ops drops straight into a rider folder has no album at all. Reading the
# sender off the file name therefore worked for some rows and quietly fell back to the destination
# folder for the rest — and the duplicate report then compared an album on one side with a folder
# on the other and called them different people (2026-09-13: 391 of 475 rows, most of them wrong).
# A week Ops has declared finished: the file is with the customer and nothing automatic may touch
# that week again. Closing is a decision, not a date — work on a week carries on for days after
# its last trip, and a week can sit half-finished for longer. Round #210 walked into W36, already
# delivered, and found 165 repeats it wanted to move out of rider folders; the ceiling stopped it,
# but the right answer was not to look. Reopening is allowed and leaves the note behind.
week_locks = Table(
    "week_locks", meta,
    Column("date_from", String(10), primary_key=True),
    Column("date_to", String(10)),
    Column("closed_at", String(19), nullable=False),
    Column("closed_by", String(64)),
)

# One row per press of the web's close-week button (close_week.py). The runner writes each step's
# outcome here as it goes, so the page shows progress without anyone opening GitHub.
close_runs = Table(
    "close_runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("week_from", String(10), nullable=False),
    Column("week_to", String(10), nullable=False),
    Column("mode", String(8), nullable=False),     # plan | apply
    Column("status", String(12), nullable=False),  # queued | running | done | failed | blocked
    Column("created_at", String(19), nullable=False),
    Column("started_at", String(19)),
    Column("finished_at", String(19)),
    Column("message", Text),                       # one line for the page: why it stopped, or what it did
    Column("steps", Text),                         # JSON [{key, title, status, summary, log}]
    Column("result", Text),                        # JSON {before, after, audit, closed}
)

# Every request that changes something, one row each, written by main.py's middleware — so when a
# customer running the app alone says "the number changed by itself", support can say who
# changed it, when, from where and what it was before. Insert-only: nothing in the app updates or
# deletes these rows. `detail` is what the handler adds (the row's values before and after).
action_log = Table(
    "action_log", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", String(19), nullable=False),
    Column("method", String(8)),
    Column("path", Text),
    Column("query", Text),
    Column("status", Integer),                 # the HTTP status the request ended with
    Column("ip", String(64)),
    Column("user_agent", Text),
    Column("action", String(64)),              # e.g. trip.edit, trip.delete, week.close
    Column("target", String(64)),              # e.g. trip:123, job:5, week:2026-09-21
    Column("detail", Text),                    # JSON
    Column("ms", Integer),
)

# The side-by-side picture the duplicate report makes for a suspected repeat, kept only while
# that row waits in the review queue. The web server cannot reach Drive, so without it the
# queue showed "โหลดรูปไม่ได้" where the other picture should be, and the call was made blind
# (W46 #43332, 2026-11-15).
review_pictures = Table(
    "review_pictures", meta,
    Column("trip_id", Integer, primary_key=True, autoincrement=False),
    Column("jpeg", LargeBinary, nullable=False),
    Column("made_at", String(19)),
)

# A picture whose row was deleted in the app, still to be moved to <week>/_ทิ้ง-กดลบ/<rider>/.
# The web server cannot reach Drive, so the move waits here for the next round, which can.
trash_moves = Table(
    "trash_moves", meta,
    Column("drive_id", String(128), primary_key=True),
    Column("trip_id", Integer),
    Column("date_from", String(10), nullable=False),
    Column("date_to", String(10), nullable=False),
    Column("rider", Text),
    Column("asked_at", String(19)),
    Column("done_at", String(19)),
    Column("result", Text),
)

# GitHub keeps a workflow's log for 90 days; a support contract runs a year. archive_runs.py
# copies each finished run's facts and the tail of its log here once a day (workflow
# archive-runs.yml), and drops rows older than RUN_LOG_DAYS.
workflow_runs = Table(
    "workflow_runs", meta,
    Column("id", BigInteger, primary_key=True, autoincrement=False),   # GitHub's run id
    Column("workflow", Text),
    Column("event", String(32)),               # schedule | workflow_dispatch | push
    Column("title", Text),
    Column("status", String(16)),
    Column("conclusion", String(16)),          # success | failure | cancelled | skipped
    Column("started_at", String(19)),
    Column("finished_at", String(19)),
    Column("actor", String(64)),
    Column("url", Text),
    Column("log_tail", Text),
    Column("archived_at", String(19)),
)

pool_sources = Table(
    "pool_sources", meta,
    Column("drive_id", String(128), primary_key=True),
    Column("album", Text, nullable=False),
    Column("week", Text),
    Column("recorded_at", String(19), nullable=False),
)

# Drive files already pulled in — makes every ingest run idempotent
ingested_files = Table(
    "ingested_files", meta,
    Column("drive_id", String(128), primary_key=True),
    Column("name", Text),
    Column("job_id", Integer),
    Column("trip_id", Integer),
    Column("ingested_at", String(19), nullable=False),
)

# where ingest put things on Drive, so the UI can link straight to them
drive_files = Table(
    "drive_files", meta,
    Column("key", String(96), primary_key=True),   # f"{week}|{kind}|{ref}"
    Column("week", String(12), nullable=False),
    Column("kind", String(16), nullable=False),    # xlsx | week_folder | rider_folder
    Column("ref", String(16), nullable=False, default=""),  # job id for rider_folder, else ""
    Column("drive_id", Text, nullable=False),
    Column("name", Text),
    Column("updated_at", String(19), nullable=False),
)

# batches handed to Gemini and not yet collected — a round submits, the next one picks up
# small key/value scratchpad for the round itself: what the workbook was last written from,
# where the Drive probe last looked. Both answer "has anything changed since?", which is the
# only question that keeps a quiet round from doing a busy round's work.
# The names Ops hands out to riders — pseudonyms, rotated week to week. Kept in the database
# rather than a file in the repo: they are not the riders' own names, but they are Ops' list and
# the repo may go public. 'kind' is the label that goes into the folder and the workbook after
# the name (Win, Home, Taxi), 'wheel' says which groups may draw from it.
name_pool = Table(
    "name_pool", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False),
    Column("wheel", String(4), nullable=False),        # 2W | 4W
    Column("kind", String(8), nullable=False),         # Win | Home | Taxi
    Column("added_at", String(19), nullable=False),
    Column("driver_id", String(8)),                     # the customer's 4-digit id, '0001'
    Column("first_pick", Integer),                      # 1 = Ops' 'ใช้ก่อน': drawn before the rest
)

# What kind of picture a rider sends. A round only sees the pictures it is moving, but a rider
# fills up over several rounds and may hold a folder in each vehicle group, so the answer has to
# outlive the round that decided it and belong to the person rather than to one of their folders.
rider_style = Table(
    "rider_style", meta,
    Column("week_id", String(64), primary_key=True),     # the week folder on Drive
    Column("rider", String(120), primary_key=True),      # '05-สมชาย Win' without its number
    Column("style", String(32), nullable=False),         # 'ยาว/มืด', 'ครึ่ง/สว่าง', …
    Column("decided_at", String(19), nullable=False),
)

app_state = Table(
    "app_state", meta,
    Column("key", String(48), primary_key=True),
    Column("value", Text),
    Column("updated_at", String(19), nullable=False),
)

batch_jobs = Table(
    "batch_jobs", meta,
    Column("name", String(200), primary_key=True),   # "batches/xxxx" from the API
    Column("model", Text),
    Column("run_id", Integer),
    Column("n_trips", Integer, default=0),
    Column("state", String(32)),
    Column("job_ids", Text),                         # kept so a finished batch still names its riders
    Column("created_at", String(19), nullable=False),
    Column("finished_at", String(19)),
    Column("note", Text),
)

ingest_runs = Table(
    "ingest_runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", String(19), nullable=False),
    Column("finished_at", String(19)),
    Column("files_new", Integer, default=0),
    Column("files_skipped", Integer, default=0),
    Column("jobs_created", Integer, default=0),
    Column("auto_approved", Integer, default=0),
    Column("flagged", Integer, default=0),
    Column("errors", Integer, default=0),
    Column("notes", Text),
    Column("files_total", Integer),     # target for this round — lets the UI show live progress
)

# problems seen by ingest runs — one row per distinct problem, auto-resolved (but kept as
# history) once a later run no longer sees it
ingest_issues = Table(
    "ingest_issues", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("key", Text, nullable=False),     # stable identity, e.g. "folder:<path>" / "download:<file id>"
    Column("kind", String(24)),              # folder | download | process | images | xlsx
    Column("message", Text),
    Column("first_run", Integer),
    Column("last_run", Integer),
    Column("times_seen", Integer, default=1),
    Column("resolved_run", Integer),
    Column("resolved_at", String(19)),
)

# Phase 2 pool runs (pool.py): what was found in the album pool and what was done with it.
# report JSON is kept whole so the page can show pairs, leftovers and duplicates per album.
pool_runs = Table(
    "pool_runs", meta,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", String(19), nullable=False),
    Column("finished_at", String(19)),
    Column("mode", String(16)),               # report | move
    Column("week", Text),                     # pool week folder(s) touched, comma-joined
    Column("n_images", Integer, default=0),
    Column("n_pairs", Integer, default=0),
    Column("n_long", Integer, default=0),
    Column("n_leftover", Integer, default=0),
    Column("n_duplicates", Integer, default=0),
    Column("summary", Text),                  # the human-readable report (Thai)
    Column("report", Text),                   # JSON
)

# Pictures dropped BEFORE anything paid to read them, because their bytes are a copy of one
# already in hand — the pool's exact duplicates, and the round's re-sends of a picture read before.
# The duplicate report lists them beside the repeats found after reading, so Ops can ask the
# sender about both (Fiat 2026-09-22: counted into the sender's ใบซ้ำ). One row per picture: `ref`
# is 'pool:<week>/<album>/<file>' or 'ingest:<drive id>', so a copy met again is not counted twice.
skipped_copies = Table(
    "skipped_copies", meta,
    Column("ref", String(400), primary_key=True),
    Column("week_from", String(10), nullable=False),
    Column("album", Text),                    # who sent it: the album, else the folder it sat in
    Column("file_name", Text),
    Column("drive_id", String(128)),
    Column("same_as", Text),                  # the copy that was kept: 'album/file' or a trip's file
    Column("same_as_album", Text),
    Column("kind", String(40), nullable=False),
    Column("found_at", String(19), nullable=False),
)

# what the free OCR concluded about an image, keyed by its bytes — a half that stays in the pool
# is met again every run, and the verdict for identical bytes never changes
pool_ocr_cache = Table(
    "pool_ocr_cache", meta,
    Column("hash", String(40), primary_key=True),
    Column("info", Text, nullable=False),        # JSON of pairing.inspect()
    Column("created_at", String(19), nullable=False),
)

# Approved trips with the same route, distance and fare that a person looked at and found to be
# different trips (a regular commute). `ids` is the group's trip ids, sorted, comma-joined: a group
# that gains a row is a new question and shows again.
checked_pairs = Table(
    "checked_pairs", meta,
    Column("ids", Text, primary_key=True),
    Column("checked_at", String(19), nullable=False),
)

# The answer key (ชุดเฉลย): a person looked at the slip picture of an auto-approved trip and said,
# field by field, what the picture prints. It never changes the trip. Approved rows are frozen and
# delivered weeks are closed, so the truth cannot live on `trips`. Only answer_key.py reads or
# writes these two tables.
#
# key_slips: one row per trip handed to a person. It exists from the moment the trip is handed
# out, so it is also the claim that keeps two people off one slip. `model` and `prompt_version`
# are the reader as the trip row named it when the slip was answered: a later re-read must not
# move a checked slip to another reader.
key_slips = Table(
    "key_slips", meta,
    Column("trip_id", Integer, primary_key=True, autoincrement=False),
    Column("checker", String(32), nullable=False),   # a device token, not a person
    Column("claimed_at", String(19), nullable=False),
    Column("outcome", String(12)),                   # NULL = handed out, not answered | checked | no_picture
    Column("finished_at", String(19)),
    Column("model", Text),
    Column("prompt_version", String(10)),
    Column("seconds", Integer),                      # picture loaded -> answer sent
)

# key_facts: one row per (trip, field) a person answered. `truth IS NULL` means the fact is not on
# the picture. Right or wrong is truth == row_value, worked out on every read and never stored.
key_facts = Table(
    "key_facts", meta,
    Column("trip_id", Integer, primary_key=True, autoincrement=False),
    Column("field", String(32), primary_key=True),   # an answer_key.KeyField.key
    Column("truth", Text),                           # what the picture prints, canonical text
    Column("row_value", Text),                       # what the trip row held when the person looked
    Column("checked_at", String(19), nullable=False),
)

TRIP_EDITABLE = [
    "trip_date", "trip_time", "service_type", "payment_method",
    "pickup_code", "dropoff_code", "pickup_text", "dropoff_text",
    "distance_km", "duration_mins", "net_earnings", "base_fare",
    "intl_fee", "bonus", "turbo", "tolls", "tip", "passenger_total", "passenger_paid",
    "pickup_district", "dropoff_district", "surge", "queue_type",
    "num_stops", "app_fee", "other_adj", "discount", "insurance_fee", "passenger_tolls",
    "fare_refund", "note",
]
_SYSTEM_FIELDS = ["status", "error", "booking_code", "check_status", "duplicate_of", "image_hash",
                  "grab_commission", "model", "prompt_version", "tok_in", "tok_out", "tok_think",
                  "kind", "merged_into", "customer_image"]
# columns returned to the API (everything except the blob)
TRIP_COLS = [c for c in trips.c if c.name != "image_blob"]


_TZ_BKK = timezone(timedelta(hours=7))


def _now() -> str:
    """Thai wall-clock, always — runs happen on UTC runners AND local machines, and mixed
    zones scrambled the run-history ordering."""
    return datetime.now(_TZ_BKK).replace(tzinfo=None).isoformat(timespec="seconds")


def init_db():
    meta.create_all(engine)
    if _is_sqlite:
        # older local DBs: add columns that appeared after they were created (safe no-op otherwise)
        with engine.begin() as c:
            c.execute(text("PRAGMA journal_mode=WAL"))
            for tbl in (trips, jobs, ingest_runs, batch_jobs, name_pool):
                existing = {r[1] for r in c.execute(text(f"PRAGMA table_info({tbl.name})"))}
                for col in tbl.c:
                    if col.name not in existing:
                        typ = {"INTEGER": "INTEGER", "REAL": "REAL", "BLOB": "BLOB", "FLOAT": "REAL"}.get(
                            str(col.type).split("(")[0].upper(), "TEXT")
                        c.execute(text(f"ALTER TABLE {tbl.name} ADD COLUMN {col.name} {typ}"))
    else:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE ingest_runs ADD COLUMN IF NOT EXISTS files_total INTEGER"))
            c.execute(text("ALTER TABLE trips ADD COLUMN IF NOT EXISTS image_hash VARCHAR(40)"))
            c.execute(text("ALTER TABLE trips ADD COLUMN IF NOT EXISTS batch_name VARCHAR(200)"))
            c.execute(text("ALTER TABLE batch_jobs ADD COLUMN IF NOT EXISTS job_ids TEXT"))
            c.execute(text("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS drive_folder_id VARCHAR(64)"))
            c.execute(text("ALTER TABLE trips ADD COLUMN IF NOT EXISTS source_album TEXT"))
            c.execute(text("ALTER TABLE name_pool ADD COLUMN IF NOT EXISTS driver_id VARCHAR(8)"))
            c.execute(text("ALTER TABLE name_pool ADD COLUMN IF NOT EXISTS first_pick INTEGER"))
            c.execute(text("ALTER TABLE trips ADD COLUMN IF NOT EXISTS prompt_version VARCHAR(10)"))
            for col in ("discount", "insurance_fee", "passenger_tolls"):
                c.execute(text(f"ALTER TABLE trips ADD COLUMN IF NOT EXISTS {col} DOUBLE PRECISION"))


# ---------- jobs ----------

def create_job(driver_name, sheet, date_from, date_to, category=None, folder_name=None, admin=None,
               drive_folder_id=None) -> int:
    with engine.begin() as c:
        r = c.execute(insert(jobs).values(
            driver_name=driver_name, sheet=sheet, date_from=date_from, date_to=date_to,
            status="running", created_at=_now(), category=category, folder_name=folder_name,
            admin=admin, drive_folder_id=drive_folder_id))
        return r.inserted_primary_key[0]


def get_job(job_id):
    with engine.begin() as c:
        j = c.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
        if not j:
            return None
        rows = c.execute(select(*TRIP_COLS).where(trips.c.job_id == job_id)
                         .order_by(trips.c.id)).mappings().all()
        return {**dict(j), "trips": [dict(r) for r in rows]}


def rename_job(job_id, new_name):
    """Put the rider's real name on a job — for folders Ops created as a bare number.

    Only the job carries the name; the trips point at it, so one update fixes Sheet1, the
    customer image names and the duplicate checks at once. Renaming BEFORE the folder is fixed
    on Drive is safe: the next round matches on rider+week+category+admin, so once the Drive
    folder says the same name it lands back on this job instead of starting a second one."""
    name = (new_name or "").strip()
    if not name:
        raise ValueError("ต้องมีชื่อ")
    with engine.begin() as c:
        old = c.execute(select(jobs.c.driver_name).where(jobs.c.id == job_id)).scalar()
        if old is None:
            return None
        c.execute(update(jobs).where(jobs.c.id == job_id).values(driver_name=name))
        n = c.execute(select(func.count()).select_from(trips)
                      .where(trips.c.job_id == job_id)).scalar()
    return {"job_id": job_id, "old": old, "new": name, "trips": n}


def set_job_status(job_id, status):
    with engine.begin() as c:
        c.execute(update(jobs).where(jobs.c.id == job_id).values(status=status))


def refresh_job_status(job_id):
    """running → review once no trips are pending."""
    with engine.begin() as c:
        pending = c.execute(select(func.count()).select_from(trips)
                            .where(trips.c.job_id == job_id, trips.c.status == "pending")).scalar()
        if pending == 0:
            c.execute(update(jobs).where(jobs.c.id == job_id, jobs.c.status == "running")
                      .values(status="review"))


def list_jobs(limit=30):
    done = func.sum(case((trips.c.status == "done", 1), else_=0)).label("done_count")
    err = func.sum(case((trips.c.status == "error", 1), else_=0)).label("error_count")
    cnt = func.sum(case((trips.c.status != "merged", 1), else_=0)).label("trip_count")
    q = (select(jobs, cnt, done, err)
         .select_from(jobs.outerjoin(trips, trips.c.job_id == jobs.c.id))
         .group_by(*jobs.c).order_by(jobs.c.id.desc()).limit(limit))
    with engine.begin() as c:
        return [dict(r) for r in c.execute(q).mappings().all()]


def mark_committed(job_id):
    """Approve all done trips and drop their image blobs (only needed during review)."""
    with engine.begin() as c:
        c.execute(update(trips).where(trips.c.job_id == job_id, trips.c.status == "done")
                  .values(committed=1, image_blob=None))
        c.execute(update(trips).where(trips.c.job_id == job_id, trips.c.status == "merged")
                  .values(image_blob=None))
        c.execute(update(jobs).where(jobs.c.id == job_id).values(status="committed"))


# ---------- trips ----------

def create_trip(job_id, file_name, image_bytes: bytes, mime: str, source_url: str = None,
                image_hash: str = None, source_album: str = None) -> int:
    with engine.begin() as c:
        r = c.execute(insert(trips).values(
            job_id=job_id, file_name=file_name, image_blob=image_bytes, image_mime=mime,
            status="pending", committed=0, auto_approved=0, source_url=source_url,
            image_hash=image_hash, source_album=source_album))
        return r.inserted_primary_key[0]


# ---------- where a picture came from ----------

def record_pool_sources(rows) -> int:
    """[(drive_id, album, week), ...] — written by pool the moment it files a picture.

    Idempotent by drive id: the pool can be re-run over the same album without the rows piling up,
    and a file that is moved again keeps its first album, which is the one that sent it."""
    rows = [(fid, alb, wk) for fid, alb, wk in rows if fid and alb]
    if not rows:
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    n = 0
    with engine.begin() as c:
        have = {r[0] for r in c.execute(
            select(pool_sources.c.drive_id)
            .where(pool_sources.c.drive_id.in_([r[0] for r in rows]))).all()}
        fresh = [{"drive_id": fid, "album": alb, "week": wk, "recorded_at": now}
                 for fid, alb, wk in rows if fid not in have]
        if fresh:
            c.execute(insert(pool_sources), fresh)
            n = len(fresh)
    return n


def close_week(date_from, date_to=None, by=None) -> bool:
    """ประกาศว่าสัปดาห์นี้จบแล้ว — งานอัตโนมัติทุกตัวจะไม่แตะสัปดาห์นี้อีก"""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with engine.begin() as c:
        if c.execute(select(week_locks.c.date_from)
                     .where(week_locks.c.date_from == date_from)).first():
            return False
        c.execute(insert(week_locks).values(date_from=date_from, date_to=date_to,
                                            closed_at=now, closed_by=by))
        return True


def reopen_week(date_from) -> bool:
    with engine.begin() as c:
        return c.execute(delete(week_locks)
                         .where(week_locks.c.date_from == date_from)).rowcount > 0


def closed_weeks():
    """{วันแรกของสัปดาห์: {closed_at, closed_by}} — สัปดาห์ที่ถูกปิดแล้วทั้งหมด"""
    with engine.begin() as c:
        return {r["date_from"]: dict(r) for r in
                c.execute(select(week_locks)).mappings().all()}


def group_key(ids) -> str:
    return ",".join(str(i) for i in sorted(set(ids)))


def checked_groups() -> set:
    with engine.begin() as c:
        return set(c.execute(select(checked_pairs.c.ids)).scalars())


def mark_checked(ids):
    key = group_key(ids)
    with engine.begin() as c:
        if not c.execute(select(checked_pairs.c.ids).where(checked_pairs.c.ids == key)).first():
            c.execute(insert(checked_pairs).values(ids=key, checked_at=_now()))
    return key


def log_action(**fields) -> int:
    """Append one row to action_log. Never raises: a request must not fail because the log did."""
    import json as _json
    if "detail" in fields and not isinstance(fields["detail"], (str, type(None))):
        fields["detail"] = _json.dumps(fields["detail"], ensure_ascii=False, default=str)
    try:
        with engine.begin() as c:
            return c.execute(insert(action_log).values(at=_now(), **fields)).inserted_primary_key[0]
    except Exception:  # noqa: BLE001
        return 0


def list_actions(limit=200, since=None, target=None, action=None):
    """Newest first. target 'trip:12' matches exactly; action matches its prefix ('trip.')."""
    import json as _json
    q = select(action_log).order_by(action_log.c.id.desc()).limit(limit)
    if since:
        q = q.where(action_log.c.at >= since)
    if target:
        q = q.where(action_log.c.target == target)
    if action:
        q = q.where(action_log.c.action.like(f"{action}%"))
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(q).mappings().all()]
    for r in rows:
        try:
            r["detail"] = _json.loads(r["detail"]) if r.get("detail") else None
        except ValueError:
            pass
    return rows


RUN_LOG_DAYS = 400


def archived_run_ids(ids):
    """Which of these GitHub run ids are already in workflow_runs."""
    ids = [int(i) for i in ids]
    if not ids:
        return set()
    with engine.begin() as c:
        return {r[0] for r in c.execute(select(workflow_runs.c.id).where(workflow_runs.c.id.in_(ids))).all()}


def archive_workflow_run(row) -> None:
    with engine.begin() as c:
        c.execute(delete(workflow_runs).where(workflow_runs.c.id == int(row["id"])))
        c.execute(insert(workflow_runs).values(archived_at=_now(), **row))


def prune_workflow_runs(days=RUN_LOG_DAYS) -> int:
    cutoff = (datetime.now(_TZ_BKK).replace(tzinfo=None) - timedelta(days=days)).isoformat(timespec="seconds")
    with engine.begin() as c:
        return c.execute(delete(workflow_runs).where(workflow_runs.c.started_at < cutoff)).rowcount


def list_workflow_runs(limit=50, workflow=None, conclusion=None, since=None):
    """Newest first, without the log (get_workflow_run has it)."""
    cols = [c for c in workflow_runs.c if c.name != "log_tail"]
    q = select(*cols).order_by(workflow_runs.c.started_at.desc()).limit(limit)
    if workflow:
        q = q.where(workflow_runs.c.workflow.like(f"%{workflow}%"))
    if conclusion:
        q = q.where(workflow_runs.c.conclusion == conclusion)
    if since:
        q = q.where(workflow_runs.c.started_at >= since)
    with engine.begin() as c:
        return [dict(r) for r in c.execute(q).mappings().all()]


def get_workflow_run(run_id):
    with engine.begin() as c:
        r = c.execute(select(workflow_runs).where(workflow_runs.c.id == int(run_id))).mappings().first()
    return dict(r) if r else None


def create_close_run(week_from, week_to, mode) -> int:
    with engine.begin() as c:
        return c.execute(insert(close_runs).values(
            week_from=week_from, week_to=week_to, mode=mode, status="queued", created_at=_now(),
            steps="[]")).inserted_primary_key[0]


def update_close_run(run_id, **fields) -> None:
    import json as _json
    for k in ("steps", "result"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = _json.dumps(fields[k], ensure_ascii=False)
    with engine.begin() as c:
        c.execute(update(close_runs).where(close_runs.c.id == run_id).values(**fields))


def _close_run_dict(r):
    import json as _json
    d = dict(r)
    for k, empty in (("steps", []), ("result", {})):
        try:
            d[k] = _json.loads(d.get(k) or "null") or empty
        except ValueError:
            d[k] = empty
    return d


def get_close_run(run_id):
    with engine.begin() as c:
        r = c.execute(select(close_runs).where(close_runs.c.id == run_id)).mappings().first()
    return _close_run_dict(r) if r else None


def close_runs_of_week(week_from, limit=5):
    with engine.begin() as c:
        return [_close_run_dict(r) for r in c.execute(
            select(close_runs).where(close_runs.c.week_from == week_from)
            .order_by(close_runs.c.id.desc()).limit(limit)).mappings().all()]


def last_close_run(week_from, mode="apply", status="done"):
    """The newest run of this kind for the week, however many others came after it."""
    with engine.begin() as c:
        r = c.execute(select(close_runs).where(close_runs.c.week_from == week_from, close_runs.c.mode == mode,
                                               close_runs.c.status == status)
                      .order_by(close_runs.c.id.desc()).limit(1)).mappings().first()
    return _close_run_dict(r) if r else None


def close_run_active(hours=3, plan_minutes=20):
    """The close run that is queued or running now, if any. One stuck for longer than `hours`
    is treated as dead (its runner was cancelled before it could say so) and does not count.
    A plan runs inside the web process and takes about a minute, so a plan still 'running'
    after `plan_minutes` died with a restart and must not hold the page for three hours."""
    now = datetime.now(_TZ_BKK).replace(tzinfo=None)
    since = (now - timedelta(hours=hours)).isoformat(timespec="seconds")
    plan_since = (now - timedelta(minutes=plan_minutes)).isoformat(timespec="seconds")
    with engine.begin() as c:
        r = c.execute(select(close_runs)
                      .where(close_runs.c.status.in_(("queued", "running")),
                             close_runs.c.created_at >= since,
                             (close_runs.c.mode != "plan") | (close_runs.c.created_at >= plan_since))
                      .order_by(close_runs.c.id.desc()).limit(1)).mappings().first()
    return _close_run_dict(r) if r else None


def week_waiting_counts(date_from, date_to):
    """What still stands between a week and closing it: rows not read yet (pending, which
    includes rows out with the batch reader), and read rows a person has not approved."""
    with engine.begin() as c:
        base = (select(func.count()).select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                .where(jobs.c.date_from == date_from, jobs.c.date_to == date_to))
        pending = c.execute(base.where(trips.c.status == "pending")).scalar() or 0
        review = c.execute(base.where(trips.c.status == "done", trips.c.committed == 0,
                                      jobs.c.driver_name != HOLDING_RIDER)).scalar() or 0
    return {"pending": pending, "review": review}


def week_closed(date_from) -> bool:
    with engine.begin() as c:
        return bool(c.execute(select(week_locks.c.date_from)
                              .where(week_locks.c.date_from == date_from)).first())


def pool_albums(drive_ids):
    """drive_id -> ชื่ออัลบั้มที่ส่งมา (เท่าที่ pool บันทึกไว้)"""
    ids = [i for i in drive_ids if i]
    if not ids:
        return {}
    with engine.begin() as c:
        return {r[0]: r[1] for r in c.execute(
            select(pool_sources.c.drive_id, pool_sources.c.album)
            .where(pool_sources.c.drive_id.in_(ids))).all()}


# ---------- ingest support ----------

def already_ingested(drive_ids):
    ids = list(drive_ids)
    if not ids:
        return set()
    with engine.begin() as c:
        return {r[0] for r in c.execute(select(ingested_files.c.drive_id)
                                        .where(ingested_files.c.drive_id.in_(ids))).all()}


def move_trips_to_job(trip_ids, job_id, fields=None) -> int:
    """Hand these trips to another rider without touching what they say.

    The fare, the distance, the two places and the picture were all read correctly; the only
    thing wrong is whose week they were counted in. Re-reading them would cost a Gemini call
    each and could come back with different numbers, so the row is left exactly as it is and
    only its owner changes. The ingested_files note moves with it, or the next round would
    report the picture against a job that no longer holds it.

    `fields` (as set_trip_fields takes) is what the new week writes on the rows, in the same
    transaction: a round that died between the two left rows in next week dated in this one."""
    ids = [int(i) for i in trip_ids]
    if not ids:
        return 0
    with engine.begin() as c:
        if fields:
            _write_trip_fields(c, fields)
        n = c.execute(update(trips).where(trips.c.id.in_(ids)).values(job_id=job_id)).rowcount
        c.execute(update(ingested_files).where(ingested_files.c.trip_id.in_(ids))
                  .values(job_id=job_id))
        return n or 0


def record_ingested(drive_id, name, job_id, trip_id):
    with engine.begin() as c:
        c.execute(insert(ingested_files).values(
            drive_id=drive_id, name=name, job_id=job_id, trip_id=trip_id, ingested_at=_now()))


def create_ingested_trip(job_id, drive_id, file_name, image_bytes, mime, source_url=None,
                         image_hash=None, source_album=None, trip_date=None) -> int:
    """The row for a Drive picture and the record that it was taken, in one transaction.

    Written as three separate commits, a round killed between them left a pending row with no
    record: the next round then saw its sha1 as 'already read', filed the real picture as a
    re-send, and the row stayed pending with nothing to retry it from, which also blocked the
    week's close for good."""
    with engine.begin() as c:
        tid = c.execute(insert(trips).values(
            job_id=job_id, file_name=file_name, image_blob=image_bytes, image_mime=mime,
            status="pending", committed=0, auto_approved=0, source_url=source_url,
            image_hash=image_hash, source_album=source_album,
            trip_date=trip_date)).inserted_primary_key[0]
        c.execute(insert(ingested_files).values(
            drive_id=drive_id, name=file_name, job_id=job_id, trip_id=tid, ingested_at=_now()))
        return tid


def mark_orphan_bottom_duplicates(job_id) -> int:
    """A code-less lower half that never paired is either (a) the other half of a trip already
    counted — its amount matches an approved row in the same job, so flag it as a duplicate for
    a person to delete — or (b) a genuine trip whose upper half is missing, which may pass.
    Team rule 2026-08-25: separate the two automatically instead of holding both."""
    with engine.begin() as c:
        orphans = c.execute(select(trips.c.id, trips.c.file_name, trips.c.net_earnings,
                                   trips.c.base_fare, trips.c.note)
                            .where(trips.c.job_id == job_id, trips.c.status == "done",
                                   trips.c.committed == 0, trips.c.kind == "bottom",
                                   trips.c.merged_into.is_(None),
                                   trips.c.booking_code.is_(None),
                                   trips.c.duplicate_of.is_(None))).mappings().all()
        if not orphans:
            return 0
        approved = c.execute(select(trips.c.id, trips.c.file_name, trips.c.net_earnings,
                                    trips.c.base_fare)
                             .where(trips.c.job_id == job_id, trips.c.committed == 1)).mappings().all()
        n = 0
        for o in orphans:
            amt = o["net_earnings"] if o["net_earnings"] is not None else o["base_fare"]
            if amt is None or KEPT in (o["note"] or ""):
                continue
            twin = next((a for a in approved
                         if (a["net_earnings"] is not None and abs(a["net_earnings"] - amt) <= 0.01)
                         or (a["base_fare"] is not None and abs(a["base_fare"] - amt) <= 0.01)), None)
            if not twin:
                continue  # no counted twin — a real trip missing its upper half; let it pass
            msg = f"ครึ่งล่างของงานที่อนุมัติแล้ว ({twin['file_name']}) — รูปเกิน ลบได้"
            note = f"{msg} | {o['note']}" if o["note"] else msg
            c.execute(update(trips).where(trips.c.id == o["id"])
                      .values(duplicate_of=twin["id"], note=note))
            n += 1
        return n


# A booking code Grab printed in full names exactly one trip, so it settles the question on its
# own. Below this length the reader may have cut it short — 'รหัสการจอง' wraps onto a second line,
# and 1,169 of the 12,177 codes on file came back under 15 characters — so a short code is a hint,
# not an identity, and has to agree on fare and clock time before anything is called a repeat.
DUP_FULL_CODE = 15
SUSPECT = "สงสัยว่าซ้ำ"     # same_trip.SUSPECT: a note carrying it is never parked automatically
KEPT = "กู้คืนโดยผู้ใช้"    # a person said "not a repeat": the round leaves the row to people from then on
NOT_USED = "คนกดไม่ใช้"     # a person took this row out of the work; see set_not_used

# What a row must carry before it may go to the customer, with the reason the queue shows when it
# does not. Passenger Fare (THB) in the customer's file is passenger_paid, and a slip taken with
# 'ค่าโดยสารของผู้โดยสารทั้งหมด' folded shut does not print it: nothing on the picture gives it
# back (passenger_total guessed it right on 28% of cars). Fiat 2026-12-06: such a trip is never
# approved, by the round or by a person, until someone types the figure from an unfolded picture.
CUSTOMER_REQUIRED = (
    ("passenger_paid", "ไม่มี Passenger Fare (ยอดที่ผู้โดยสารชำระ) — หัวข้อ 'ค่าโดยสารของผู้โดยสารทั้งหมด' "
                       "พับไว้ในรูป: ขอรูปที่กางหัวข้อแล้วกรอกยอด หรือกดไม่ใช้งานนี้"),
)


# The customer's file has a base-fare column; W50 approved 36 rows with it empty (2026-12-16). Kept
# apart from CUSTOMER_REQUIRED, whose one reason the queue and the refill tools read as 'no Passenger
# Fare'.
NO_BASE = "ไม่มีค่ารอบ (ค่าโดยสารพื้นฐาน) — กรอกจากรูปก่อนอนุมัติ"


def customer_gap(row):
    """Why this row cannot go to the customer (the reason of the first field CUSTOMER_REQUIRED names
    that it lacks), or None. Every approve path, the round's release sweep and the close's audit
    ask this one question."""
    return next((why for field, why in CUSTOMER_REQUIRED if row.get(field) is None), None)


def trip_key(row):
    """The one answer to 'is this the same trip?': two rows are the same trip when their keys are
    equal. A full code is the key on its own; a short one needs the fare and clock time too.
    None for a row without a code, which is never anyone's repeat."""
    code = (row.get("booking_code") or "").strip().upper()
    if not code:
        return None
    if len(code) >= DUP_FULL_CODE:
        return (code,)
    return (code, row.get("base_fare"), row.get("trip_time"))


def committed_twins(rows, week, exclude_ids=()):
    """{trip_key: approved row} for every row of `rows` already approved in `week`
    (date_from, date_to), any rider. The rows in exclude_ids are not their own twins."""
    keys = {trip_key(r) for r in rows} - {None}
    if not keys:
        return {}
    with engine.begin() as c:
        found = c.execute(
            select(trips.c.id, trips.c.job_id, trips.c.file_name, trips.c.booking_code,
                   trips.c.base_fare, trips.c.trip_time)
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(trips.c.committed == 1,
                   func.upper(trips.c.booking_code).in_({k[0] for k in keys}),
                   jobs.c.date_from == week[0], jobs.c.date_to == week[1])
            .order_by(trips.c.id)).mappings().all()
    out = {}
    for t in found:
        if t["id"] not in exclude_ids and trip_key(t) in keys:
            out.setdefault(trip_key(t), dict(t))
    return out


def _twin_filter(q, code, base_fare, trip_time):
    return q if len(code) >= DUP_FULL_CODE else q.where(trips.c.base_fare == base_fare,
                                                        trips.c.trip_time == trip_time)


def _approved_twin(c, row, week):
    """The approved trip this row repeats — any rider, the SAME week.

    The rule has moved twice. Until 2026-09-05 only the same rider inside one week counted; Ops
    then asked for every repeat to come out, any rider, any week. On 2026-09-14 the customer
    ruled that a slip counted in an earlier week is work again in a later one, and since 2026-12-14
    a trip counted in any week is counted once (discard_counted_elsewhere). This answers for one
    week only. Whichever rider handed the slip in, inside one week the approved copy stays —
    'first in wins' by construction.

    week = (date_from, date_to) of the row's own job."""
    code = row["booking_code"]
    if not code:
        return None
    q = (select(trips.c.id, trips.c.file_name, trips.c.committed,
                trips.c.net_earnings, trips.c.base_fare)
         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
         .where(trips.c.committed == 1, trips.c.booking_code == code,
                jobs.c.date_from == week[0], jobs.c.date_to == week[1]))
    q = _twin_filter(q, code, row.get("base_fare"), row.get("trip_time"))
    return c.execute(q.order_by(trips.c.id)).mappings().first()


def _job_week(c, job_id):
    r = c.execute(select(jobs.c.date_from, jobs.c.date_to).where(jobs.c.id == job_id)).first()
    return (r[0], r[1]) if r else (None, None)


def discard_settled_duplicates(job_id) -> int:
    """A repeat whose twin is already approved for the SAME amount needs no human: the money
    reached the workbook once and this row is just the extra photo. Two shapes qualify — a row
    already marked duplicate_of inside its job, and a row whose booking code is approved under
    the same rider and week somewhere else (the rider's photos landed in two folders). Team rule 2026-08-27 (Ops:
    fewest possible clicks) — park it as status='duplicate', which drops it out of the queue and
    every done-based view while the row, its note and its image stay for the record.

    A duplicate whose amount DISAGREES with its twin stays in the queue on purpose: the same
    booking code with different money is a real question, not a stray screenshot."""
    def amount(r):
        return r["net_earnings"] if r["net_earnings"] is not None else r["base_fare"]

    with engine.begin() as c:
        week = _job_week(c, job_id)
        rows = c.execute(select(trips.c.id, trips.c.duplicate_of, trips.c.net_earnings,
                                trips.c.base_fare, trips.c.trip_time, trips.c.note,
                                trips.c.booking_code)
                         .where(trips.c.job_id == job_id, trips.c.status == "done",
                                trips.c.committed == 0,
                                trips.c.duplicate_of.isnot(None)
                                | trips.c.booking_code.isnot(None))).mappings().all()
        if not rows:
            return 0
        twins = {t["id"]: t for t in c.execute(
            select(trips.c.id, trips.c.file_name, trips.c.committed,
                   trips.c.net_earnings, trips.c.base_fare)
            .where(trips.c.id.in_([r["duplicate_of"] for r in rows if r["duplicate_of"]]))).mappings().all()}
        n = 0
        for r in rows:
            if SUSPECT in (r["note"] or "") or KEPT in (r["note"] or ""):
                continue                                   # held on looser evidence, or kept by a person
            twin = twins.get(r["duplicate_of"]) if r["duplicate_of"] else _approved_twin(c, r, week)
            if not twin or not twin["committed"]:
                continue                                   # twin not approved — decide together
            a, b = amount(r), amount(twin)
            if a is None or b is None or abs(a - b) > 0.01:
                continue                                   # same code, different money — ask a person
            msg = f"ทิ้งอัตโนมัติ: ซ้ำกับ {twin['file_name']} ที่อนุมัติแล้ว (ยอด {a:,.0f} ตรงกัน)"
            c.execute(update(trips).where(trips.c.id == r["id"])
                      .values(status="duplicate", note=f"{msg} | {r['note']}" if r["note"] else msg))
            n += 1
        return n


DISCARD_SEEN_KEY = "discarded_seen_id"


def discarded_duplicates(limit=200, everything=False):
    """The auto-discard log — newest first, for the panel on the review queue.

    Only what has piled up since the log was last cleared. Ops 2026-09-05: the 145 rows sitting
    there were three weeks of settled repeats nobody was going to look at again, and a counter
    that only ever grows stops being read. Clearing hides, never deletes — everything=True still
    shows the lot, and the rows keep their note, their image and their restore button."""
    by_hand = trips.c.note.contains(NOT_USED, autoescape=True)
    out_of_work = (trips.c.status == "duplicate") | ((trips.c.status == "voided") & by_hand)
    q = (select(*TRIP_COLS, jobs.c.driver_name)
         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
         .where(out_of_work))
    if not everything:
        seen = state_get(DISCARD_SEEN_KEY)
        if seen:
            q = q.where((trips.c.id > int(seen)) | by_hand)     # the id says when it was read, not when it was taken out
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(q.order_by(trips.c.id.desc()).limit(limit)).mappings().all()]
        hidden = c.execute(select(func.count()).select_from(trips).where(out_of_work)).scalar() or 0
    return {"rows": rows, "hidden": max(0, hidden - len(rows)) if not everything else 0}


def clear_discarded_log() -> int:
    """Start the count again from here. Returns how many rows this hides."""
    with engine.begin() as c:
        top = c.execute(select(func.max(trips.c.id))
                        .where(trips.c.status == "duplicate")).scalar()
        n = c.execute(select(func.count()).select_from(trips)
                      .where(trips.c.status == "duplicate")).scalar() or 0
    if top:
        state_set(DISCARD_SEEN_KEY, top)
    return n


def void_trips(ids, why: str) -> int:
    """Park rows that should never have existed: out of the workbook, out of the queue, kept.

    Not 'duplicate' — a duplicate is one photo of a trip that did happen. These are two halves of
    two different trips stitched into one picture, so the trip they describe never took place and
    there is nothing to reconcile or approve. Every view selects status == 'done', so 'voided'
    disappears from all of them at once; committed=0 takes them out of the delivered file the
    next time it is written. The row, its note and its image stay for the record — see
    restore_voided()."""
    if not ids:
        return 0
    with engine.begin() as c:
        r = c.execute(update(trips).where(trips.c.id.in_(list(ids)))
                      .values(status="voided", committed=0,
                              note=func.coalesce(trips.c.note + " | ", "") + why))
        _release_parked_copies(c, list(ids))       # reads duplicate_of, which the next line clears
        _release_dup_flags(c, list(ids))
        return r.rowcount


def _release_parked_copies(c, voided_ids) -> int:
    """Copies parked as repeats of a row that is now voided go back to the queue.

    _release_dup_flags frees rows still waiting; a copy the round already parked
    (status='duplicate') kept that status, and when the voided row was the only live copy of its
    code in the week the trip was billed nowhere and shown to nobody — often the later, correct
    pairing (verify-duplicate-guard, 2026-10-31). A parked copy is matched by booking code in the
    same week, since the round parks against a twin without recording it. When another live copy
    of the code is still in the week, the parked ones stay parked."""
    j = trips.join(jobs, jobs.c.id == trips.c.job_id)
    gone = {(code, wf, wt) for code, wf, wt in c.execute(
        select(trips.c.booking_code, jobs.c.date_from, jobs.c.date_to).select_from(j)
        .where(trips.c.id.in_(voided_ids), trips.c.booking_code.isnot(None))).all()}
    n = 0
    for code, wf, wt in gone:
        week_jobs = select(jobs.c.id).where(jobs.c.date_from == wf, jobs.c.date_to == wt)
        live = c.execute(select(func.count()).select_from(trips)
                         .where(trips.c.booking_code == code, trips.c.status == "done",
                                trips.c.job_id.in_(week_jobs))).scalar()
        if live:
            continue
        n += c.execute(update(trips)
                       .where(trips.c.booking_code == code, trips.c.status == "duplicate",
                              trips.c.job_id.in_(week_jobs))
                       .values(status="done", committed=0, duplicate_of=None,
                               note=func.coalesce(trips.c.note + " | ", "")
                               + "กลับเข้าคิว: แถวที่เคยซ้ำด้วยถูก void")).rowcount or 0
    # a copy parked in another week points at the voided row itself (discard_counted_elsewhere)
    mine = {tid: wf for tid, wf in c.execute(
        select(trips.c.id, jobs.c.date_from).select_from(j).where(trips.c.id.in_(voided_ids))).all()}
    for tid, code, orig, wf in c.execute(
            select(trips.c.id, trips.c.booking_code, trips.c.duplicate_of, jobs.c.date_from).select_from(j)
            .where(trips.c.status == "duplicate", trips.c.duplicate_of.in_(voided_ids))).all():
        if wf == mine.get(orig):
            continue
        live = c.execute(select(func.count()).select_from(j)
                         .where(trips.c.booking_code == code, trips.c.status == "done",
                                (trips.c.committed == 1) | (jobs.c.date_from == wf))).scalar()
        if not live:
            n += c.execute(update(trips).where(trips.c.id == tid)
                           .values(status="done", committed=0, duplicate_of=None,
                                   note=func.coalesce(trips.c.note + " | ", "")
                                   + "กลับเข้าคิว: แถวที่เคยซ้ำด้วยถูก void")).rowcount or 0
    return n


def _release_dup_flags(c, voided_ids) -> int:
    """A row held back as a repeat of one of these is not a repeat of anything any more.

    duplicate_of is stored, not recomputed, so voiding the twin leaves the good row pointing at
    a corpse and sitting in the queue for ever. Three of them turned up the round after the first
    clean-up — all of them the LATER, correct pairing, blocked by the wrong one it replaced."""
    n = c.execute(update(trips)
                  .where(trips.c.duplicate_of.in_(voided_ids))
                  .values(duplicate_of=None,
                          note=func.coalesce(trips.c.note + " | ", "")
                          + "ปลดธงซ้ำ: แถวที่เคยชนถูกพักไปแล้ว")).rowcount or 0
    return n


def release_dup_flags_pointing_at_voided() -> int:
    """Repair for rows voided before _release_dup_flags existed."""
    with engine.begin() as c:
        dead = [r[0] for r in c.execute(
            select(trips.c.id).where(trips.c.status == "voided")).all()]
        return _release_dup_flags(c, dead) if dead else 0


def restore_voided(trip_id) -> bool:
    """Undo one void — back into the queue for a person to look at."""
    with engine.begin() as c:
        r = c.execute(update(trips)
                      .where(trips.c.id == trip_id, trips.c.status == "voided")
                      .values(status="done",
                              note=func.coalesce(trips.c.note + " | ", "") + "กู้คืนโดยผู้ใช้"))
        return r.rowcount > 0


def restore_refusal(trip_id):
    """Why this parked row cannot be put back, or None. Its booking code is approved in its week
    under another row: back in the queue it could never be approved (approve_trip refuses it)
    and the next round would park it again, so it would only go round in circles."""
    with engine.begin() as c:
        r = c.execute(select(trips.c.id, trips.c.job_id, trips.c.booking_code, trips.c.base_fare,
                             trips.c.trip_time).where(trips.c.id == trip_id)).mappings().first()
        if not r or not r["booking_code"]:
            return None
        twin = _approved_twin(c, r, _job_week(c, r["job_id"]))
    if twin and twin["id"] != trip_id:
        return (f"เลขจองนี้นับไปแล้วในสัปดาห์นี้ ({twin['file_name']}) — เก็บไว้ไม่ได้ "
                "ถ้าใบที่นับไปแล้วผิด ให้เอาใบนั้นออกจากงานก่อน แล้วค่อยกดเก็บใบนี้")
    return None


def restore_discarded(trip_id) -> bool:
    """Put a row taken out of the work back in the queue — the undo behind the log panel's button.
    The note carries KEPT, so the round never flags, parks or approves it again on its own."""
    with engine.begin() as c:
        r = c.execute(update(trips)
                      .where(trips.c.id == trip_id,
                             (trips.c.status == "duplicate")
                             | ((trips.c.status == "voided") & trips.c.note.contains(NOT_USED, autoescape=True)))
                      .values(status="done", duplicate_of=None,
                              note=func.coalesce(trips.c.note, "") + " | " + KEPT))
        return r.rowcount > 0


def _approved_at_fares(c, week, fares):
    """This week's approved rows at these base fares, with what same_trip compares."""
    return [dict(t) for t in c.execute(
        select(trips.c.id, trips.c.file_name, trips.c.booking_code, trips.c.base_fare,
               trips.c.distance_km, trips.c.pickup_text, trips.c.dropoff_text, trips.c.trip_time)
        .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
        .where(trips.c.committed == 1, trips.c.base_fare.in_(fares),
               jobs.c.date_from == week[0], jobs.c.date_to == week[1])).mappings().all()]


def set_not_used(trip_id, reason="ไม่ใช่งาน"):
    """A person takes a waiting row out of the work. Nothing is removed (Fiat 2026-11-18: nothing
    is deleted, so everything stays visible): a repeat is parked as 'duplicate', anything else is
    'voided' with `reason` on its note, and the row keeps its note, its picture and its way back
    (restore_discarded).

    Returns the new status, or None when the row is not one a person can take out."""
    import same_trip
    with engine.begin() as c:
        r = c.execute(select(trips.c.id, trips.c.job_id, trips.c.status, trips.c.committed, trips.c.note,
                             trips.c.duplicate_of, trips.c.booking_code, trips.c.base_fare,
                             trips.c.distance_km, trips.c.pickup_text, trips.c.dropoff_text,
                             trips.c.trip_time).where(trips.c.id == trip_id)).mappings().first()
        if not r or r["committed"] or r["status"] not in ("done", "error"):
            return None
        week = _job_week(c, r["job_id"])
        twin, other_week = None, {}
        if r["duplicate_of"]:
            twin = c.execute(select(trips.c.file_name).where(trips.c.id == r["duplicate_of"],
                                                             trips.c.status == "done")).mappings().first()
        if not twin and r["booking_code"]:
            twin = _approved_twin(c, r, week)
        if not twin and r["base_fare"] is not None:
            twin = same_trip.find_twin(dict(r), _approved_at_fares(c, week, [r["base_fare"]]))[0]
        if not twin and r["booking_code"]:
            # counted in another week (discard_counted_elsewhere): this row is one more copy of it, and
            # points at the counted one so that voiding that row brings this one back
            twin = counted_elsewhere(c, [dict(r)], week).get(trip_id, (None,))[0]
            other_week = {"duplicate_of": twin["id"]} if twin else {}
        status = "duplicate" if twin else "voided"
        why = f"{NOT_USED}: ซ้ำกับ {twin['file_name']}" if twin else f"{NOT_USED}: {reason}"
        c.execute(update(trips).where(trips.c.id == trip_id)
                  .values(status=status, note=f"{why} | {r['note']}" if r["note"] else why, **other_week))
        # Only a row that is no trip at all frees what was held against it. A repeat leaves its
        # twin counting the trip, and releasing 'parked copies of its code' released the row
        # itself whenever the twin's code was read a letter differently: W48 lost four rows
        # back to the queue that way, and 'approve all that pass' counted them twice.
        if status == "voided":
            _release_parked_copies(c, [trip_id])
            _release_dup_flags(c, [trip_id])
        return status


def _is_repeat(row, seen) -> bool:
    """Is this trip among `seen` (a set of trip_key)? See _approved_twin for the rule."""
    key = trip_key(row)
    return key is not None and key in seen


HOLDING_RIDER = "(รออ่าน)"     # a job that only holds pictures until they are read and filed


def _hold_suspects(c, job_id, rows):
    """Ids of `rows` still free to approve. A row that is the same trip as one approved this week,
    or as one approved just before it in this batch, by same_trip's looser evidence (a code that
    differs by a letter or two, or the same route, distance and fare) is not approved: it is
    pointed at that row and noted SUSPECT, and waits for a person (W46, 2026-11-11)."""
    import same_trip
    fares = {r["base_fare"] for r in rows if r["base_fare"] is not None}
    if not fares:
        return [r["id"] for r in rows]
    week = _job_week(c, job_id)
    approved = _approved_at_fares(c, week, fares)
    free = []
    for r in rows:
        twin, k = same_trip.find_twin(r, approved + free)
        if twin is None:
            free.append(r)
            continue
        msg = f"{same_trip.SUSPECT}: {same_trip.REASON[k]} กับ {twin['file_name']} — ดูรูปคู่กัน ถ้าเที่ยวเดียวกันให้กดไม่ใช้งานนี้"
        c.execute(update(trips).where(trips.c.id == r["id"])
                  .values(duplicate_of=twin["id"], note=f"{msg} | {r['note']}" if r["note"] else msg))
    return [r["id"] for r in free]


def counted_elsewhere(c, rows, week, earlier=False):
    """{row id: (its counted row in another week, exact)} for the rows whose trip is already counted
    there. exact = the same trip_key; otherwise same_trip's CODE evidence (a code cut short or read a
    letter or two differently). earlier=True looks at the weeks before this one only."""
    return match_counted(rows, counted_candidates(c, rows, week, earlier))


def counted_candidates(c, rows, week, earlier=False):
    """The counted rows of other weeks that could be one of `rows`: one query, nothing else, so a
    caller can let go of the connection before matching. A whole week's matching took Render
    minutes, the transaction sat open meanwhile, and the server dropped it: the close plan of W50
    failed twice on its COMMIT (2026-12-19)."""
    codes = {r["booking_code"] for r in rows if r["booking_code"]}
    if not codes:
        return []
    other = jobs.c.date_from < week[0] if earlier else jobs.c.date_from != week[0]
    return [dict(t) for t in c.execute(
        select(trips.c.id, trips.c.file_name, trips.c.booking_code, trips.c.base_fare, trips.c.net_earnings,
               trips.c.distance_km, trips.c.pickup_text, trips.c.dropoff_text, trips.c.trip_time,
               trips.c.customer_image, jobs.c.date_from)
        .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
        .where(trips.c.committed == 1, other,
               trips.c.booking_code.in_(codes)
               | (trips.c.base_fare.in_({r["base_fare"] for r in rows if r["base_fare"] is not None})
                  & trips.c.distance_km.in_({r["distance_km"] for r in rows if r["distance_km"] is not None})))
        .order_by(trips.c.id)).mappings().all()]


def match_counted(rows, counted):
    """counted_elsewhere's answer from counted_candidates' rows, without the database.

    same_trip's CODE needs the same base fare and, when both rows have one, the same distance, so a
    row is only held against the candidates of its own fare and distance (or with no distance).
    Held against every candidate of its fare, a week of 4,410 rows ran into millions of checks."""
    import same_trip
    by_key, by_fare, by_trip, no_km = {}, {}, {}, {}
    for t in counted:
        by_key.setdefault(trip_key(t), t)
        if t["base_fare"] is None:
            continue
        fare = round(t["base_fare"], 2)
        by_fare.setdefault(fare, []).append(t)
        if t["distance_km"] is None:
            no_km.setdefault(fare, []).append(t)
        else:
            by_trip.setdefault((fare, round(t["distance_km"], 2)), []).append(t)
    out = {}
    for r in rows:
        if not r["booking_code"]:
            continue
        twin = by_key.get(trip_key(r))
        near = None
        if not twin and r["base_fare"] is not None:
            fare = round(r["base_fare"], 2)
            pool = (by_fare.get(fare, ()) if r["distance_km"] is None else
                    sorted(by_trip.get((fare, round(r["distance_km"], 2)), []) + no_km.get(fare, []),
                           key=lambda t: t["id"]))
            near = next((t for t in pool if same_trip.kind(r, t) == same_trip.CODE), None)
        if twin or near:
            out[r["id"]] = (twin or near, bool(twin))
    return out


def discard_counted_elsewhere(job_id) -> int:
    """Park the waiting rows of a job whose trip another week already counted. Returns how many.

    The customer had ruled that such a slip is work again (2026-09-14). W50 then approved 178 trips
    they had already been sent, and Fiat ordered them out, for good, on 2026-12-14. Same terms as
    discard_settled_duplicates: the same code for the same money is parked, anything less certain
    waits for a person beside the row it repeats, and a row a person put back (KEPT) is theirs."""
    import same_trip
    with engine.begin() as c:
        week = _job_week(c, job_id)
        rows = [dict(r) for r in c.execute(
            select(trips.c.id, trips.c.booking_code, trips.c.base_fare, trips.c.net_earnings, trips.c.distance_km,
                   trips.c.pickup_text, trips.c.dropoff_text, trips.c.trip_time, trips.c.note)
            .where(trips.c.job_id == job_id, trips.c.status == "done", trips.c.committed == 0,
                   trips.c.duplicate_of.is_(None))).mappings().all() if KEPT not in (r["note"] or "")]
        parked = 0
        for tid, (twin, exact) in counted_elsewhere(c, rows, week).items():
            r = next(x for x in rows if x["id"] == tid)
            a, b = (x["net_earnings"] if x["net_earnings"] is not None else x["base_fare"] for x in (r, twin))
            where = f"{twin['file_name']} ที่นับแล้วในสัปดาห์ {twin['date_from']}"
            values = {"duplicate_of": twin["id"]}
            if exact and a is not None and b is not None and abs(a - b) <= 0.01:
                msg = f"ทิ้งอัตโนมัติ: ซ้ำกับ {where} (ยอด {a:,.0f} ตรงกัน)"
                values["status"] = "duplicate"
                parked += 1
            else:
                why = "เลขจองเดียวกันแต่ยอดไม่ตรง" if exact else same_trip.REASON[same_trip.CODE]
                msg = f"{SUSPECT}: {why} กับ {where} — ดูรูปคู่กัน ถ้าเที่ยวเดียวกันให้กดไม่ใช้งานนี้"
            c.execute(update(trips).where(trips.c.id == tid)
                      .values(**values, note=f"{msg} | {r['note']}" if r["note"] else msg))
        return parked


def auto_approve_job(job_id, fresh_ids=()) -> dict:
    """Commit rows that passed every check (✓, not a duplicate, booking code unseen, nothing the
    customer's file needs missing); leave the rest for a person. Returns {approved, flagged}.

    fresh_ids = trips read in THIS round. A top half among them that has no lower half yet is
    held back for one round: Ops often drops the second screenshot moments later, and approving
    the lone top first writes a guessed base fare (and an estimated passenger fare) into the
    workbook. Anything older than this round is approved as usual, so nothing sticks."""

    job = get_job(job_id) or {}
    if (job.get("driver_name") or "") == HOLDING_RIDER:
        # the waiting room of the read-then-file mode: these rows belong to nobody yet, and a row
        # approved under '(รออ่าน)' would go to the customer with that as its rider's name
        return {"approved": 0, "flagged": 0, "discarded": 0}
    mark_orphan_bottom_duplicates(job_id)
    discarded = discard_settled_duplicates(job_id) + discard_counted_elsewhere(job_id)
    fresh_ids = set(fresh_ids or ())
    with engine.begin() as c:
        rows = c.execute(select(trips.c.id, trips.c.check_status, trips.c.duplicate_of,
                                trips.c.booking_code, trips.c.trip_date,
                                trips.c.trip_time, trips.c.kind,
                                trips.c.net_earnings, trips.c.base_fare, trips.c.file_name,
                                trips.c.note, trips.c.distance_km, trips.c.pickup_text,
                                trips.c.dropoff_text, trips.c.passenger_paid)
                         .where(trips.c.job_id == job_id, trips.c.status == "done",
                                trips.c.committed == 0)).mappings().all()
        paired = {r[0] for r in c.execute(select(trips.c.merged_into)
                                          .where(trips.c.job_id == job_id,
                                                 trips.c.merged_into.isnot(None))).all()}
        codes = [r["booking_code"] for r in rows if r["booking_code"]]
        seen = set()
        if codes:
            # Repeated work comes out; a trip another week counts went out above
            # (discard_counted_elsewhere). A booking code approved in this week is the same trip
            # whichever rider handed the slip in, and the approved copy stays. Short codes may be
            # truncated, so they only count as a repeat when the fare and clock time match too.
            week = _job_week(c, job_id)
            for t in c.execute(select(trips.c.booking_code, trips.c.base_fare, trips.c.trip_time)
                               .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                               .where(trips.c.committed == 1,
                                      trips.c.booking_code.in_(codes),
                                      jobs.c.date_from == week[0],
                                      jobs.c.date_to == week[1])).mappings().all():
                seen.add(trip_key(t))
        ok_ids = [r["id"] for r in rows
                  if r["check_status"] == "pass" and not r["duplicate_of"] and r["trip_date"]
                  # team rule 2026-08-25: balanced money is the bar — a missing booking code
                  # (some Grab screens don't show one) or km does NOT hold a row back. Stray
                  # lower halves are handled by mark_orphan_bottom_duplicates() above: the
                  # ones matching a counted trip carry duplicate_of and are excluded here.
                  and not _is_repeat(r, seen)
                  and not customer_gap(r)
                  and r["base_fare"] is not None
                  # a person put it back: they approve it, the round does not decide for them
                  and KEPT not in (r["note"] or "")
                  # a top half read this very round with no lower half yet: wait one round
                  and not (r["kind"] == "top" and r["id"] in fresh_ids and r["id"] not in paired)]
        # A code-less lower half whose amount equals a full/top row approved in the SAME batch is
        # that trip's other half, not a second trip. mark_orphan_bottom_duplicates() only compares
        # against rows already committed, so a pair arriving together walked straight past it and
        # the money landed in the workbook twice. Measured 2026-08-27, when a weaker model read
        # every upper half as a whole screenshot: 25 such pairs, ฿7,258, in a single round.
        by_id = {r["id"]: r for r in rows}

        def _amount(r):
            return r["net_earnings"] if r["net_earnings"] is not None else r["base_fare"]

        kept = []
        # `seen` holds codes approved BEFORE this round; two copies waiting side by side (e.g. both
        # freed when the row they repeated was voided) would otherwise be approved together. The
        # second waits; the next round parks it against the first (discard_settled_duplicates).
        batch = set()
        for tid in ok_ids:
            r = by_id[tid]
            if _is_repeat(r, batch):
                continue
            a = _amount(r)
            twin = None
            if r["kind"] == "bottom" and not r["booking_code"] and tid not in paired and a is not None:
                twin = next((by_id[o] for o in ok_ids
                             if o != tid and by_id[o]["kind"] in ("full", "top")
                             and _amount(by_id[o]) is not None
                             and abs(_amount(by_id[o]) - a) <= 0.01), None)
            if twin is None:
                kept.append(tid)
                if r["booking_code"]:
                    batch.add(trip_key(r))
                continue
            msg = f"ครึ่งล่างของ {twin['file_name']} ที่อนุมัติในรอบเดียวกัน (ยอด {a:,.0f} ตรงกัน) — ไม่นับซ้ำ"
            c.execute(update(trips).where(trips.c.id == tid)
                      .values(duplicate_of=twin["id"],
                              note=f"{msg} | {r['note']}" if r["note"] else msg))
        ok_ids = _hold_suspects(c, job_id, [by_id[t] for t in kept])

        if ok_ids:
            c.execute(update(trips).where(trips.c.id.in_(ok_ids))
                      .values(committed=1, auto_approved=1, image_blob=None))
            c.execute(update(trips).where(trips.c.merged_into.in_(ok_ids)).values(image_blob=None))
        remaining = c.execute(select(func.count()).select_from(trips)
                              .where(trips.c.job_id == job_id, trips.c.status == "done",
                                     trips.c.committed == 0)).scalar()
        c.execute(update(jobs).where(jobs.c.id == job_id)
                  .values(status="committed" if remaining == 0 else "review"))
        return {"approved": len(ok_ids), "flagged": len(rows) - len(ok_ids),
                "discarded": discarded}


def release_without_customer_fields(week_froms) -> list:
    """Approved rows of these weeks (their Mondays: the open ones, free_dup_seats.week_is_open) that
    lack what the customer's file needs (customer_gap) go back to the queue: committed=0, the reason
    added to the note, nothing else touched. Rows the round approved before the rule existed (W49:
    69) come back this way. A closed week is never touched, even when named. Running it again finds
    nothing, since a row back in the queue cannot be approved without the field.
    Returns [(trip id, job id), ...] released."""
    weeks = list(week_froms)
    if not weeks:
        return []
    missing = or_(*(trips.c[f].is_(None) for f, _why in CUSTOMER_REQUIRED))
    with engine.begin() as c:
        rows = c.execute(select(trips.c.id, trips.c.job_id, *(trips.c[f] for f, _why in CUSTOMER_REQUIRED))
                         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                         .where(trips.c.committed == 1, trips.c.status == "done", missing,
                                jobs.c.date_from.in_(weeks),
                                jobs.c.date_from.not_in(select(week_locks.c.date_from)))).mappings().all()
        by_why = {}
        for r in rows:
            by_why.setdefault(customer_gap(r), []).append(r["id"])
        for why, ids in by_why.items():
            c.execute(update(trips).where(trips.c.id.in_(ids))
                      .values(committed=0,
                              note=func.coalesce(trips.c.note + " | ", "") + f"กลับเข้าคิว: {why}"))
        job_ids = {r["job_id"] for r in rows}
        if job_ids:
            c.execute(update(jobs).where(jobs.c.id.in_(job_ids), jobs.c.status == "committed")
                      .values(status="review"))
    return [(r["id"], r["job_id"]) for r in rows]


def record_batch(name, model, trip_ids, run_id=None) -> None:
    """Remember a batch and mark the trips it holds, so nothing else touches them meanwhile."""
    with engine.begin() as c:
        jids = sorted({r[0] for r in c.execute(
            select(trips.c.job_id).where(trips.c.id.in_(trip_ids))).all()}) if trip_ids else []
        c.execute(insert(batch_jobs).values(
            name=name, model=model, run_id=run_id, n_trips=len(trip_ids),
            state="JOB_STATE_PENDING", created_at=_now(),
            job_ids=",".join(str(j) for j in jids) or None))
        if trip_ids:
            c.execute(update(trips).where(trips.c.id.in_(trip_ids)).values(batch_name=name))


def recent_batches(limit=20):
    """Every batch we have sent lately, newest first, with the riders each one carries — the
    page should be able to say which pile is where, not just how many images are out."""
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(
            select(batch_jobs).order_by(batch_jobs.c.created_at.desc()).limit(limit)
        ).mappings().all()]
        ids = sorted({int(j) for r in rows for j in (r.get("job_ids") or "").split(",") if j.strip()})
        names = {}
        if ids:
            names = {r[0]: r[1] for r in c.execute(
                select(jobs.c.id, jobs.c.driver_name).where(jobs.c.id.in_(ids))).all()}
    for r in rows:
        jids = [int(j) for j in (r.get("job_ids") or "").split(",") if j.strip()]
        r["riders"] = [names.get(j, f"job #{j}") for j in jids]
    return rows


def open_batches():
    """Batches submitted and not yet collected, oldest first."""
    with engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(batch_jobs).where(batch_jobs.c.finished_at.is_(None))
            .order_by(batch_jobs.c.created_at)).mappings().all()]


def close_batch(name, state, note=None) -> None:
    with engine.begin() as c:
        c.execute(update(batch_jobs).where(batch_jobs.c.name == name)
                  .values(state=state, finished_at=_now(), note=note))
        c.execute(update(trips).where(trips.c.batch_name == name).values(batch_name=None))


def touch_batch(name, state) -> None:
    with engine.begin() as c:
        c.execute(update(batch_jobs).where(batch_jobs.c.name == name).values(state=state))


def batch_trip_jobs(name):
    """(trip_id, job_id) still pending under this batch — what a collected result maps onto."""
    with engine.begin() as c:
        return [(r[0], r[1]) for r in c.execute(
            select(trips.c.id, trips.c.job_id).where(trips.c.batch_name == name)).all()]


def start_ingest_run() -> int:
    with engine.begin() as c:
        # a run that never finished = the previous job crashed mid-way — close it out so the
        # UI's "กำลังรัน" state (and the trigger button) don't stay stuck forever
        c.execute(update(ingest_runs).where(ingest_runs.c.finished_at.is_(None))
                  .values(finished_at=_now(), errors=ingest_runs.c.errors + 1,
                          notes="รอบนี้ไม่จบตามปกติ (ระบบล่มกลางทาง) — ดู log ใน GitHub Actions"))
        return c.execute(insert(ingest_runs).values(started_at=_now())).inserted_primary_key[0]


def update_ingest_run_progress(run_id, files_new=None, auto_approved=None, flagged=None,
                               files_total=None):
    """Live progress during a round (updated after every rider) — the UI polls this, and a
    cancelled round keeps its real partial numbers instead of zeros."""
    vals = {k: v for k, v in (("files_new", files_new), ("auto_approved", auto_approved),
                              ("flagged", flagged), ("files_total", files_total)) if v is not None}
    if not vals or run_id is None:
        return
    with engine.begin() as c:
        c.execute(update(ingest_runs).where(ingest_runs.c.id == run_id).values(**vals))


def finish_ingest_run(run_id, **stats):
    with engine.begin() as c:
        c.execute(update(ingest_runs).where(ingest_runs.c.id == run_id)
                  .values(finished_at=_now(), **stats))


def fail_ingest_run(run_id, note):
    """Stamp a round that died on an exception, unless it already finished."""
    with engine.begin() as c:
        c.execute(update(ingest_runs).where(ingest_runs.c.id == run_id,
                                            ingest_runs.c.finished_at.is_(None))
                  .values(finished_at=_now(), errors=func.coalesce(ingest_runs.c.errors, 0) + 1,
                          notes=note))


def normalize_booking_codes() -> int:
    """Strip whitespace the model inserted inside stored booking codes (it breaks dedup)."""
    with engine.begin() as c:
        r = c.execute(update(trips).where(trips.c.booking_code.like("% %"))
                      .values(booking_code=func.replace(trips.c.booking_code, " ", "")))
        return r.rowcount or 0


def stuck_pending_trips(closed=None):
    """(trip_id, job_id) rows left in 'pending' by a cancelled run — their files are already
    recorded as ingested so nothing would ever retry them without this.

    Rows a batch is still holding are NOT stuck: they carry batch_name and are waiting for an
    answer that has been paid for. Re-reading those live would pay twice.

    A row counts as recoverable when its image is either stored here or still on Drive — since
    photos stopped being kept in the database, the Drive copy is the usual one.

    A week somebody has closed is left alone here too: this path reads from the database, not
    from the Drive walk, so skipping the walk of a closed week was not enough — W37 was closed
    with 16 of these pending, every one of which would have become a trip in a delivered file."""
    if closed is None:
        closed = set(closed_weeks())
    with engine.begin() as c:
        rows = c.execute(select(trips.c.id, trips.c.job_id, jobs.c.date_from)
                         .join(jobs, jobs.c.id == trips.c.job_id)
                         .where(trips.c.status == "pending",
                                trips.c.batch_name.is_(None))
                         .where(trips.c.image_blob.isnot(None)
                                | trips.c.id.in_(select(ingested_files.c.trip_id)))).all()
        return [(r[0], r[1]) for r in rows if r[2] not in closed]


def jobs_missing_dates():
    """Jobs holding done rows with no trip_date = a cancelled round died before its
    spread_dates step; those rows can never auto-approve until the dates are filled."""
    with engine.begin() as c:
        return [r[0] for r in c.execute(
            select(func.distinct(trips.c.job_id))
            .where(trips.c.status == "done", trips.c.committed == 0,
                   trips.c.trip_date.is_(None))).all()]


def jobs_missing_pictures(week_froms):
    """Job ids holding an approved row with no customer picture, in the weeks starting week_froms.
    A row a person approves in the web gets its picture from the next round through this."""
    week_froms = list(week_froms)
    if not week_froms:
        return []
    with engine.begin() as c:
        return [r[0] for r in c.execute(
            select(func.distinct(trips.c.job_id))
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(trips.c.status == "done", trips.c.committed == 1, trips.c.customer_image.is_(None),
                   jobs.c.driver_name != HOLDING_RIDER,
                   jobs.c.date_from.in_(week_froms))).all()]


def open_image_issue_jobs():
    """Job ids whose customer-image upload failed and was never retried successfully."""
    with engine.begin() as c:
        rows = c.execute(select(ingest_issues.c.key)
                         .where(ingest_issues.c.resolved_run.is_(None),
                                ingest_issues.c.kind == "images")).all()
    out = []
    for (k,) in rows:
        try:
            out.append(int(k.split(":", 1)[1]))
        except (IndexError, ValueError):
            pass
    return out


def review_job_ids():
    with engine.begin() as c:
        return [r[0] for r in c.execute(select(jobs.c.id)
                                        .where(jobs.c.status == "review")).all()]


def stale_running_jobs():
    """Jobs still marked 'running' at the START of a round = a previous round was cancelled
    before their pair/approve steps (the concurrency lock guarantees no other round is live)."""
    with engine.begin() as c:
        return [r[0] for r in c.execute(select(jobs.c.id)
                                        .where(jobs.c.status == "running")).all()]


def jobs_dates(job_ids):
    with engine.begin() as c:
        rows = c.execute(select(jobs.c.id, jobs.c.date_from, jobs.c.date_to)
                         .where(jobs.c.id.in_(list(job_ids)))).all()
        return [(r[0], r[1], r[2]) for r in rows]


def find_job(driver_name, date_from, date_to, category=None, admin=None):
    """Existing job for this rider + week FROM THE SAME SOURCE FOLDER (ingest appends to it
    across runs). The folder identity matters: the same name can appear under several vehicle
    groups/admins — merging those into one job lost the group and mixed riders who share a name."""
    with engine.begin() as c:
        q = select(jobs.c.id).where(jobs.c.driver_name == driver_name,
                                    jobs.c.date_from == date_from,
                                    jobs.c.date_to == date_to)
        q = q.where(jobs.c.category.is_(None) if category is None else jobs.c.category == category)
        q = q.where(jobs.c.admin.is_(None) if admin is None else jobs.c.admin == admin)
        r = c.execute(q.order_by(jobs.c.id.desc()).limit(1)).first()
        return r[0] if r else None


def find_job_by_folder(drive_folder_id, date_from):
    """The job built from THIS Drive folder in this week — the identity that survives a rename.

    Ops fixes a mis-named folder at the source ('01' becomes '01 สมชาย'), and a name-only match
    would treat that as a new rider: a second job, the old one stuck with the wrong name, and
    the rider's week split in two."""
    if not drive_folder_id:
        return None
    with engine.begin() as c:
        r = c.execute(select(jobs.c.id).where(jobs.c.drive_folder_id == drive_folder_id,
                                              jobs.c.date_from == date_from)
                      .order_by(jobs.c.id.desc()).limit(1)).first()
        return r[0] if r else None


def attach_folder(job_id, drive_folder_id, driver_name=None, folder_name=None):
    """Record which Drive folder a job came from, and follow the folder's current name.

    Returns {"renamed": (old, new)} when the folder has been renamed since last round, so the
    round can say so — the workbook is rebuilt from these rows, so the fix reaches Sheet1 and
    the customer image names by itself."""
    out = {}
    with engine.begin() as c:
        j = c.execute(select(jobs.c.driver_name, jobs.c.drive_folder_id)
                      .where(jobs.c.id == job_id)).mappings().first()
        if not j:
            return out
        vals = {}
        if drive_folder_id and j["drive_folder_id"] != drive_folder_id:
            vals["drive_folder_id"] = drive_folder_id
        if driver_name and driver_name != j["driver_name"]:
            vals["driver_name"] = driver_name
            out["renamed"] = (j["driver_name"], driver_name)
        if folder_name:
            vals["folder_name"] = folder_name
        if vals:
            c.execute(update(jobs).where(jobs.c.id == job_id).values(**vals))
    return out


def seen_image_hashes(driver_name, date_from, date_to):
    """sha1 -> file_name of images already read for this rider+week (any folder) — lets ingest
    skip a byte-identical re-upload instead of paying to read it twice."""
    with engine.begin() as c:
        rows = c.execute(select(trips.c.image_hash, trips.c.file_name)
                         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                         .where(jobs.c.driver_name == driver_name,
                                jobs.c.date_from == date_from, jobs.c.date_to == date_to,
                                trips.c.image_hash.isnot(None))).all()
        return {r[0]: r[1] for r in rows}


def seen_image_hashes_week(date_from, date_to):
    """sha1 -> file_name of every picture already read in the week, whoever's folder it is in.

    Per rider was not enough once pictures are read in _พร้อมอ่าน and filed afterwards: a copy that
    reached the round after its original had been filed sat under '(รออ่าน)' while the original
    sat under a rider, and the two never met. 2W-Home Jabzaja's 24 copied pairs were caught on
    2026-09-22 only because their originals had not been filed yet."""
    with engine.begin() as c:
        rows = c.execute(select(trips.c.image_hash, trips.c.file_name)
                         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                         .where(jobs.c.date_from == date_from, jobs.c.date_to == date_to,
                                trips.c.image_hash.isnot(None))).all()
        return {r[0]: r[1] for r in rows}


def record_skipped_copies(rows):
    """rows: dicts with the skipped_copies columns except found_at. A ref already recorded is
    left as it was. Returns how many were new."""
    rows = [r for r in rows if r.get("ref")]
    if not rows:
        return 0
    with engine.begin() as c:
        have = set()
        refs = list({r["ref"] for r in rows})
        for i in range(0, len(refs), 500):
            have |= {x[0] for x in c.execute(select(skipped_copies.c.ref)
                                             .where(skipped_copies.c.ref.in_(refs[i:i + 500]))).all()}
        new, seen = [], set()
        for r in rows:
            if r["ref"] in have or r["ref"] in seen:
                continue
            seen.add(r["ref"])
            new.append({**{k: r.get(k) for k in ("ref", "week_from", "album", "file_name", "drive_id",
                                                  "same_as", "same_as_album", "kind")},
                        "found_at": _now()})
        if new:
            c.execute(insert(skipped_copies), new)
        return len(new)


def skipped_copies_for_week(date_from):
    with engine.begin() as c:
        return [dict(r) for r in c.execute(select(skipped_copies)
                                           .where(skipped_copies.c.week_from == date_from)
                                           .order_by(skipped_copies.c.album, skipped_copies.c.file_name))
                .mappings().all()]


def name_shared_in_group(driver_name, date_from, date_to, category, job_id):
    """True when ANOTHER job in the same week + vehicle group carries the same display name
    (two riders under different admins with identical names → exports need an -Admin suffix)."""
    with engine.begin() as c:
        n = c.execute(select(func.count()).select_from(jobs).where(
            jobs.c.driver_name == driver_name, jobs.c.date_from == date_from,
            jobs.c.date_to == date_to, jobs.c.category == category,
            jobs.c.id != job_id)).scalar()
        return bool(n)


def get_trip(trip_id):
    with engine.begin() as c:
        r = c.execute(select(*TRIP_COLS).where(trips.c.id == trip_id)).mappings().first()
        return dict(r) if r else None


def set_trip_image(trip_id, image_bytes, mime="image/jpeg") -> None:
    """Store an image for a row that is waiting on a person — the only reason to keep one."""
    if not image_bytes:
        return
    with engine.begin() as c:
        c.execute(update(trips).where(trips.c.id == trip_id)
                  .values(image_blob=image_bytes, image_mime=mime))


def _not_holding():
    """Rows the waiting room holds are read but nobody's yet: the next step of the same round files
    and approves them, so a picture kept for them is thrown away minutes later (W47 #522: 94
    downloaded and stored, 75 s, all approved the same round). Kept once filed, if still waiting."""
    return trips.c.job_id.notin_(select(jobs.c.id).where(jobs.c.driver_name == HOLDING_RIDER))


def waiting_trip_ids(job_id, among=None):
    """Rows of this job that still need a person — the ones whose image is worth keeping."""
    with engine.begin() as c:
        q = select(trips.c.id).where(trips.c.job_id == job_id, trips.c.status == "done",
                                     trips.c.committed == 0, trips.c.image_blob.is_(None),
                                     _not_holding())
        if among:
            q = q.where(trips.c.id.in_(list(among)))
        return [r[0] for r in c.execute(q).all()]


def retryable_error_trips(limit=60, closed=None):
    """(trip_id, job_id) rows the reader failed on that still have their original on Drive.

    Batch results carry per-request failures — 'service unavailable', 'deadline expired' — which
    are Gemini having a moment, not anything wrong with the slip. Nothing retried those, so the
    trip sat in 'error' for good and its money never reached the workbook.

    Rows of a week somebody has closed are not offered: the file is with the customer and a
    successful re-read would add a trip to it. W37 was closed at 1,470 a group with 12 of these
    still sitting in 'error', and every round after would have put them back in."""
    if closed is None:
        closed = set(closed_weeks())
    with engine.begin() as c:
        rows = c.execute(
            select(trips.c.id, trips.c.job_id, jobs.c.date_from)
            .join(jobs, jobs.c.id == trips.c.job_id)
            .where(trips.c.status == "error",
                   trips.c.id.in_(select(ingested_files.c.trip_id)))
            .order_by(trips.c.id)).all()
    return [(r[0], r[1]) for r in rows if r[2] not in closed][:limit]


def settled_batch_issue_keys():
    """Open 'batch:<trip>' complaints whose row is no longer in error.

    A row can be mended by any of three paths (the retry, the stuck-pending sweep, a person in
    the app) and only the first of them closed the complaint, so 12 cards sat on the dashboard
    naming rows that had been read hours earlier."""
    with engine.begin() as c:
        keys = [r[0] for r in c.execute(
            select(ingest_issues.c.key).where(ingest_issues.c.resolved_run.is_(None),
                                              ingest_issues.c.key.like("batch:%"))).all()]
        if not keys:
            return []
        ids = {int(k.split(":", 1)[1]) for k in keys if k.split(":", 1)[1].isdigit()}
        if not ids:
            return []
        broken = {r[0] for r in c.execute(
            select(trips.c.id).where(trips.c.id.in_(ids), trips.c.status == "error")).all()}
    return [k for k in keys if k.split(":", 1)[1].isdigit() and int(k.split(":", 1)[1]) not in broken]


def error_trips_in_closed_weeks(closed=None):
    """(trip_id, job_id) rows stuck in 'error' inside a week nobody will read again.

    They are not a fault anybody can act on — the week is delivered — so the round closes their
    complaint instead of leaving it on the dashboard for good."""
    if closed is None:
        closed = set(closed_weeks())
    if not closed:
        return []
    with engine.begin() as c:
        rows = c.execute(
            select(trips.c.id, trips.c.job_id, jobs.c.date_from)
            .join(jobs, jobs.c.id == trips.c.job_id)
            .where(trips.c.status == "error")).all()
    return [(r[0], r[1]) for r in rows if r[2] in closed]


def waiting_trips_without_image():
    """(trip_id, job_id) rows a person has to look at that carry no picture.

    A collection run from the web app cannot reach Drive, so its leftovers land here; the next
    round with Drive credentials fetches them, or the review queue shows a row with nothing to
    look at."""
    with engine.begin() as c:
        return [(r[0], r[1]) for r in c.execute(
            select(trips.c.id, trips.c.job_id)
            .where(trips.c.status == "done", trips.c.committed == 0,
                   trips.c.image_blob.is_(None), _not_holding(),
                   trips.c.id.in_(select(ingested_files.c.trip_id)))).all()]


def drive_ids_for_trips(trip_ids):
    """trip_id -> Drive file id, for fetching an original that was never stored."""
    if not trip_ids:
        return {}
    with engine.begin() as c:
        return {r[1]: r[0] for r in c.execute(
            select(ingested_files.c.drive_id, ingested_files.c.trip_id)
            .where(ingested_files.c.trip_id.in_(list(trip_ids)))).all()}


def get_trip_image(trip_id, part=1):
    """(bytes, mime) or None — blobs are cleared after commit. part=2 -> merged bottom half."""
    with engine.begin() as c:
        if part == 2:
            r = c.execute(select(trips.c.image_blob, trips.c.image_mime)
                          .where(trips.c.merged_into == trip_id).order_by(trips.c.id).limit(1)).first()
        else:
            r = c.execute(select(trips.c.image_blob, trips.c.image_mime)
                          .where(trips.c.id == trip_id)).first()
        if not r or r[0] is None:
            return None
        return bytes(r[0]), r[1] or "image/jpeg"


def _waiting_ids(c, ids):
    """The ids among `ids` still waiting for a person: read, not approved."""
    return {r[0] for r in c.execute(select(trips.c.id).where(
        trips.c.id.in_(list(ids)), trips.c.status == "done", trips.c.committed == 0))}


def keep_review_pictures(pictures: dict) -> int:
    """{trip_id: jpeg} → stored for the rows still waiting. Every stored picture whose row is no
    longer waiting goes. Returns how many are stored now."""
    with engine.begin() as c:
        held = [r[0] for r in c.execute(select(review_pictures.c.trip_id))]
        waiting = _waiting_ids(c, set(held) | set(pictures))
        gone = [i for i in held if i not in waiting]
        if gone:
            c.execute(delete(review_pictures).where(review_pictures.c.trip_id.in_(gone)))
        for tid, jpeg in pictures.items():
            if tid in waiting and tid not in held:
                c.execute(insert(review_pictures).values(trip_id=tid, jpeg=jpeg, made_at=_now()))
        return c.execute(select(func.count()).select_from(review_pictures)).scalar()


def review_picture_ids() -> set:
    with engine.begin() as c:
        return {r[0] for r in c.execute(select(review_pictures.c.trip_id))}


def get_review_picture(trip_id):
    """The comparison picture of a row that is still waiting, or None."""
    with engine.begin() as c:
        if not _waiting_ids(c, [trip_id]):
            return None
        r = c.execute(select(review_pictures.c.jpeg).where(review_pictures.c.trip_id == trip_id)).first()
        return bytes(r[0]) if r else None


def queue_trash_move(drive_id, date_from, date_to, rider, trip_id=None) -> bool:
    """Ask the next round to move a deleted row's picture. Asking twice is asking once."""
    with engine.begin() as c:
        if c.execute(select(trash_moves.c.drive_id).where(trash_moves.c.drive_id == drive_id)).first():
            return False
        c.execute(insert(trash_moves).values(drive_id=drive_id, trip_id=trip_id, date_from=date_from,
                                             date_to=date_to, rider=rider, asked_at=_now()))
        return True


def rows_using_picture(drive_id, except_trip=None) -> list:
    """Ids of rows whose picture is this Drive file, other than except_trip."""
    with engine.begin() as c:
        q = select(trips.c.id).where(trips.c.source_url.contains(drive_id, autoescape=True))
        if except_trip is not None:
            q = q.where(trips.c.id != except_trip)
        return [r[0] for r in c.execute(q)]


def pending_trash_moves():
    with engine.begin() as c:
        return [dict(r) for r in c.execute(select(trash_moves).where(trash_moves.c.done_at.is_(None))
                                           .order_by(trash_moves.c.asked_at)).mappings()]


def finish_trash_move(drive_id, result):
    with engine.begin() as c:
        c.execute(update(trash_moves).where(trash_moves.c.drive_id == drive_id)
                  .values(done_at=_now(), result=result))


def trip_image_source(trip_id, part=1):
    """Where the picture of this row lives on Drive, for when the database no longer holds it.

    The database is not the picture store — Drive is. A blob is only there so a reviewer can see
    the slip before deciding, and it is dropped the moment the row is approved. Rows parked as
    repeats or voided keep theirs for no reason at all, which is most of what the database
    weighs. Clearing them is only safe because this exists: the row still knows its Drive file,
    so the picture can always be fetched again."""
    with engine.begin() as c:
        q = (select(trips.c.source_url).where(trips.c.merged_into == trip_id)
             .order_by(trips.c.id).limit(1) if part == 2
             else select(trips.c.source_url).where(trips.c.id == trip_id))
        return c.execute(q).scalar()


def set_notes(notes: dict) -> None:
    """{trip_id: note} in one transaction: one write per row was a round trip per row."""
    if not notes:
        return
    from sqlalchemy import bindparam
    try:
        with engine.begin() as c:
            c.execute(update(trips).where(trips.c.id == bindparam("tid")).values(note=bindparam("txt")),
                      [{"tid": int(k), "txt": v} for k, v in notes.items()])
    except Exception:  # noqa: BLE001 — the rows already have their rider; never fail the filing here
        for k, v in notes.items():
            update_trip(int(k), {"note": v})


def set_trip_fields(values: dict) -> None:
    """{trip_id: {field: value}}, the same fields on every row, in one transaction."""
    if values:
        with engine.begin() as c:
            _write_trip_fields(c, values)


def _write_trip_fields(c, values):
    from sqlalchemy import bindparam
    keys = sorted(set(TRIP_EDITABLE + _SYSTEM_FIELDS) & set(next(iter(values.values()))))
    c.execute(update(trips).where(trips.c.id == bindparam("tid"))
              .values({k: bindparam(f"v_{k}") for k in keys}),
              [{"tid": int(i), **{f"v_{k}": f[k] for k in keys}} for i, f in values.items()])


def update_trip(trip_id, fields: dict):
    allowed = set(TRIP_EDITABLE + _SYSTEM_FIELDS)
    vals = {k: v for k, v in fields.items() if k in allowed}
    if not vals:
        return
    with engine.begin() as c:
        c.execute(update(trips).where(trips.c.id == trip_id).values(**vals))


def trips_from_album(prefix):
    """Every row built from a stitched picture of this album, whatever state it is in.

    query_trips() answers with finished work only, and the rows that matter here are the ones
    still out at the model — which is exactly why they cannot be left behind: a result arriving
    for a picture that no longer exists writes a trip nobody can check."""
    with engine.begin() as c:
        rows = c.execute(
            select(trips.c.id, trips.c.job_id, trips.c.file_name, trips.c.status,
                   trips.c.committed, jobs.c.driver_name, jobs.c.category)
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(trips.c.file_name.startswith(prefix, autoescape=True))).mappings().all()
    return [dict(r) for r in rows]


def delete_trips(trip_ids):
    """Remove specific approved rows the team has judged to be repeats, with their merged halves.
    Used for the shapes no rule can settle safely — e.g. a lower half counted as its own trip,
    where only the picture proves it belongs to the trip beside it. Returns what was removed."""
    out = []
    with engine.begin() as c:
        for tid in trip_ids:
            r = c.execute(select(trips.c.id, trips.c.job_id, trips.c.file_name, trips.c.net_earnings,
                                 trips.c.committed, jobs.c.driver_name)
                          .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                          .where(trips.c.id == tid)).mappings().first()
            if not r:
                out.append({"id": tid, "found": False})
                continue
            kids = [x[0] for x in c.execute(select(trips.c.id)
                                            .where(trips.c.merged_into == tid)).all()]
            c.execute(delete(trips).where(trips.c.id.in_([tid, *kids])))
            c.execute(delete(ingested_files).where(ingested_files.c.trip_id.in_([tid, *kids])))
            out.append({"id": tid, "found": True, "driver_name": r["driver_name"],
                        "file_name": r["file_name"], "net": r["net_earnings"] or 0,
                        "job_id": r["job_id"], "halves": len(kids)})
    return out


def find_job_duplicate(job_id, booking_code, exclude_id, base_fare=None, trip_time=None):
    """Earlier trip in the same job that is the same trip (trip_key), or None. Only a row still
    standing counts: a voided or parked earlier copy would otherwise hold the new one forever."""
    if not booking_code:
        return None
    with engine.begin() as c:
        q = (select(trips.c.id, trips.c.file_name)
             .where(trips.c.job_id == job_id, trips.c.booking_code == booking_code,
                    trips.c.status == "done", trips.c.id < exclude_id))
        q = _twin_filter(q, booking_code, base_fare, trip_time)
        r = c.execute(q.order_by(trips.c.id).limit(1)).mappings().first()
        return dict(r) if r else None


def query_trips(date_from=None, date_to=None, driver=None, committed_only=True, job_id=None):
    """Rows for export / the data view, joined with the job's driver name."""
    q = (select(*TRIP_COLS, jobs.c.driver_name, jobs.c.category, jobs.c.admin, jobs.c.id.label("job_id_"))
         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
         .where(trips.c.status == "done"))
    if committed_only:
        q = q.where(trips.c.committed == 1)
    if job_id is not None:
        q = q.where(trips.c.job_id == job_id)
    if date_from:
        q = q.where(trips.c.trip_date >= date_from)
    if date_to:
        q = q.where(trips.c.trip_date <= date_to)
    if driver:
        q = q.where(jobs.c.driver_name.ilike(f"%{driver}%"))
    # one continuous log: week block first, then rider, then day
    q = q.order_by(jobs.c.date_from, jobs.c.driver_name, trips.c.trip_date, trips.c.trip_time, trips.c.id)
    with engine.begin() as c:
        return [dict(r) for r in c.execute(q).mappings().all()]


def list_drivers():
    with engine.begin() as c:
        return [r[0] for r in c.execute(select(jobs.c.driver_name).distinct()
                                        .order_by(jobs.c.driver_name)).all()]


# ---------- Phase C: dashboard / data view / review queue ----------

def _trip_join(where_committed=None):
    # The waiting room of the read-then-file mode is not a rider and its rows are not for a
    # person to look at: they have been read and are waiting to be filed, which the round does
    # by itself. Leaving them in put 47 rows in the review queue and drew a group card called
    # 'อัปโหลดมือ' on the dashboard (2026-09-17).
    q = (select(*TRIP_COLS, jobs.c.driver_name)
         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
         .where(trips.c.status == "done", jobs.c.driver_name != HOLDING_RIDER))
    if where_committed is not None:
        q = q.where(trips.c.committed == where_committed)
    return q


def summary(date_from=None, date_to=None):
    """Aggregates for the dashboard — computed in Python; a few tens of thousands of rows is fine."""
    q = (select(trips.c.trip_date, trips.c.committed, trips.c.net_earnings, trips.c.distance_km,
                trips.c.check_status, trips.c.duplicate_of, trips.c.surge, trips.c.payment_method,
                jobs.c.driver_name)
         .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
         .where(trips.c.status == "done"))
    if date_from:
        q = q.where(trips.c.trip_date >= date_from)
    if date_to:
        q = q.where(trips.c.trip_date <= date_to)
    with engine.begin() as c:
        rows = c.execute(q).mappings().all()

    weeks, riders = {}, {}
    tot = {"trips": 0, "approved": 0, "waiting": 0, "net": 0.0, "km": 0.0, "surge": 0, "cash": 0,
           "failed": 0, "duplicates": 0}
    for r in rows:
        if r["trip_date"]:
            y, w, _ = datetime.strptime(r["trip_date"], "%Y-%m-%d").isocalendar()
            wk = f"{y}-W{w:02d}"
        else:
            wk = "ไม่ระบุ"
        for bucket, key in ((weeks, wk), (riders, r["driver_name"])):
            b = bucket.setdefault(key, {"trips": 0, "approved": 0, "waiting": 0, "net": 0.0,
                                        "km": 0.0, "surge": 0, "failed": 0, "duplicates": 0,
                                        "riders": set()})
            b["trips"] += 1
            b["riders"].add(r["driver_name"])
            if r["trip_date"]:
                b.setdefault("dates", set()).add(r["trip_date"])
            if r["committed"]:
                b["approved"] += 1
                b["net"] += r["net_earnings"] or 0
                b["km"] += r["distance_km"] or 0
            else:
                b["waiting"] += 1
            b["surge"] += 1 if r["surge"] else 0
            b["failed"] += 1 if r["check_status"] == "fail" else 0
            b["duplicates"] += 1 if r["duplicate_of"] else 0
        tot["trips"] += 1
        if r["committed"]:
            tot["approved"] += 1
            tot["net"] += r["net_earnings"] or 0
            tot["km"] += r["distance_km"] or 0
        else:
            tot["waiting"] += 1
        tot["surge"] += 1 if r["surge"] else 0
        tot["cash"] += 1 if r["payment_method"] == "CASH" else 0
        # both were already read from the row and thrown away; the page needs them to say
        # whether the money on screen can be trusted
        tot["failed"] += 1 if r["check_status"] == "fail" else 0
        tot["duplicates"] += 1 if r["duplicate_of"] else 0

    def pack(d, key_name):
        out = []
        for k, b in d.items():
            out.append({key_name: k,
                        **{x: b[x] for x in ("trips", "approved", "waiting", "surge", "failed", "duplicates")},
                        "net": round(b["net"], 2), "km": round(b["km"], 2), "riders": len(b["riders"])})
        return out

    by_week = sorted(pack(weeks, "week"), key=lambda x: x["week"], reverse=True)
    for w, b in zip(by_week, [weeks[x["week"]] for x in by_week]):
        w["date_from"] = min(b["dates"]) if b.get("dates") else None
        w["date_to"] = max(b["dates"]) if b.get("dates") else None
    by_rider = sorted(pack(riders, "driver_name"), key=lambda x: -x["net"])
    tot["net"] = round(tot["net"], 2)
    tot["km"] = round(tot["km"], 2)
    return {"totals": tot, "by_week": by_week, "by_rider": by_rider}


def search_trips(date_from=None, date_to=None, driver=None, status="all", q=None,
                 limit=50, offset=0):
    """Paginated rows for the data view. status: all | approved | waiting."""
    base = _trip_join({"approved": 1, "waiting": 0}.get(status))
    # A row with no date yet belongs to the week of its job: it waits in คิวตรวจ for one, and the
    # date filter alone hid it from รอตรวจ (run drive5, 2026-10-31). Dated rows filter by their date.
    undated = trips.c.trip_date.is_(None)
    if date_from:
        base = base.where((trips.c.trip_date >= date_from) | (undated & (jobs.c.date_to >= date_from)))
    if date_to:
        base = base.where((trips.c.trip_date <= date_to) | (undated & (jobs.c.date_from <= date_to)))
    if driver:
        base = base.where(jobs.c.driver_name == driver)
    if q:
        like = f"%{q.strip()}%"
        base = base.where(trips.c.booking_code.ilike(like) | trips.c.file_name.ilike(like)
                          | trips.c.customer_image.ilike(like)
                          | trips.c.pickup_text.ilike(like) | trips.c.dropoff_text.ilike(like))
    with engine.begin() as c:
        total = c.execute(select(func.count()).select_from(base.subquery())).scalar()
        rows = c.execute(base.order_by(trips.c.trip_date.desc(), trips.c.trip_time.desc(), trips.c.id.desc())
                         .limit(limit).offset(offset)).mappings().all()
        return [dict(r) for r in rows], total


def rider_styles(week_id) -> dict:
    """{rider name: style} for everyone in this week who has settled on one."""
    with engine.begin() as c:
        return {r[0]: r[1] for r in c.execute(
            select(rider_style.c.rider, rider_style.c.style)
            .where(rider_style.c.week_id == week_id)).all()}


def rider_styles_save(week_id, mapping) -> int:
    """Record the style of riders who did not have one. Never changes a rider's mind."""
    rows = [{"week_id": week_id, "rider": k, "style": v, "decided_at": _now()}
            for k, v in (mapping or {}).items()]
    if not rows:
        return 0
    with engine.begin() as c:
        known = {r[0] for r in c.execute(select(rider_style.c.rider).where(
            rider_style.c.week_id == week_id,
            rider_style.c.rider.in_([r["rider"] for r in rows]))).all()}
        rows = [r for r in rows if r["rider"] not in known]
        if rows:
            c.execute(rider_style.insert(), rows)
    return len(rows)


def name_pool_load(rows) -> int:
    """Replace the pool with `rows` of (name, wheel, kind[, driver_id[, first_pick]]).
    Returns how many went in."""
    with engine.begin() as c:
        c.execute(name_pool.delete())
        now = _now()
        c.execute(name_pool.insert(), [{"name": r[0].strip(), "wheel": r[1], "kind": r[2], "added_at": now,
                                        "driver_id": r[3] if len(r) > 3 else None,
                                        "first_pick": 1 if len(r) > 4 and r[4] else None}
                                       for r in rows if r[0] and r[0].strip()])
        return c.execute(select(func.count()).select_from(name_pool)).scalar() or 0


def driver_ids() -> dict:
    """{'ตฤณ Win': '0001'}: the customer's driver id per rider as the folders and the workbook
    name them, name then kind. 'ตฤณ Win' and 'ตฤณ Taxi' are two people with two ids."""
    with engine.begin() as c:
        rows = c.execute(select(name_pool.c.name, name_pool.c.kind, name_pool.c.driver_id)
                         .where(name_pool.c.driver_id.isnot(None))).all()
    return {f"{n} {k}": d for n, k, d in rows}


def name_pool_for(wheel):
    """[(display name, kind)] for one wheel count, ordered so a run is repeatable."""
    with engine.begin() as c:
        rows = c.execute(select(name_pool.c.name, name_pool.c.kind)
                         .where(name_pool.c.wheel == wheel)
                         .order_by(name_pool.c.name, name_pool.c.kind)).all()
    return [(r[0], r[1]) for r in rows]


def name_pool_first() -> set:
    """{'ตฤณ Taxi'}: the names Ops marked 'ใช้ก่อน', as the folders name them."""
    with engine.begin() as c:
        rows = c.execute(select(name_pool.c.name, name_pool.c.kind)
                         .where(name_pool.c.first_pick == 1)).all()
    return {f"{n} {k}" for n, k in rows}


def state_get(key, default=None):
    with engine.begin() as c:
        r = c.execute(select(app_state.c.value).where(app_state.c.key == key)).first()
        return r[0] if r else default


def state_set(key, value):
    with engine.begin() as c:
        vals = {"value": None if value is None else str(value), "updated_at": _now()}
        n = c.execute(app_state.update().where(app_state.c.key == key).values(**vals)).rowcount
        if not n:
            c.execute(app_state.insert().values(key=key, **vals))


WALK_KEY = "walked_folders"


def walk_cache_load() -> dict:
    """{drive folder id: modifiedTime} for folders a past round read with nothing left new."""
    import json as _json
    raw = state_get(WALK_KEY)
    try:
        got = _json.loads(raw) if raw else {}
        return got if isinstance(got, dict) else {}
    except Exception:                                            # noqa: BLE001
        return {}


def walk_cache_save(mapping: dict) -> None:
    import json as _json
    state_set(WALK_KEY, _json.dumps(mapping, separators=(",", ":")))


def committed_fingerprint() -> str:
    """One cheap line that changes whenever the workbook would come out different: a row added,
    a row approved, a figure edited, a row handed to another job, or its service changed.
    Five numbers instead of 13,000 rows.

    The last two were missing on 2026-09-10. The chip audit rewrote Service Type on 603 rows
    and the rehome and carry moved 1,236 rows to other jobs, and the round after them said
    'ไม่มีอะไรเปลี่ยนตั้งแต่รอบก่อน' and left the wrong workbook on Drive: not one of the three
    numbers had moved. The sum of job ids moves when any row changes owner; the Saver count
    moves when any tier flips (a symmetric swap is the one shape it misses, and nothing here
    produces one)."""
    with engine.begin() as c:
        r = c.execute(select(func.count(), func.max(trips.c.id), func.sum(trips.c.net_earnings),
                             func.sum(trips.c.job_id),
                             func.sum(case((trips.c.service_type.like("Saver%"), 1), else_=0)))
                      .where(trips.c.committed == 1)).first()
    return f"{r[0] or 0}|{r[1] or 0}|{round(float(r[2] or 0), 2)}|{r[3] or 0}|{r[4] or 0}"


def week_fingerprint(date_from, date_to) -> str:
    """committed_fingerprint for one week, plus the picture names: a week's file shows each
    row's picture name and Order ID, and those are given after approval, so a renamed picture
    has to make the file come out different too."""
    with engine.begin() as c:
        r = c.execute(select(func.count(), func.max(trips.c.id), func.sum(trips.c.net_earnings),
                             func.sum(trips.c.base_fare), func.sum(trips.c.job_id),
                             func.sum(case((trips.c.service_type.like("Saver%"), 1), else_=0)),
                             func.count(trips.c.customer_image),
                             func.sum(func.length(trips.c.customer_image)))
                      .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                      .where(trips.c.committed == 1, trips.c.status == "done",
                             jobs.c.date_from == date_from, jobs.c.date_to == date_to)).first()
    return "|".join(str(round(float(x), 2)) if x is not None else "0" for x in r)


def review_queue():
    """Every done-but-unapproved row across all jobs, oldest job first.
    Adds seen_in_job: the job that already approved this trip in the same week (why auto-approve
    held it). A trip approved in another week is work again (customer, 2026-09-14)."""
    q = _trip_join(0).add_columns(jobs.c.date_from.label("wk_from"), jobs.c.date_to.label("wk_to"))
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(q.order_by(trips.c.job_id, trips.c.id)).mappings().all()]
    by_week = {}
    for r in rows:
        by_week.setdefault((r["wk_from"], r["wk_to"]), []).append(r)
    for week, group in by_week.items():
        twins = committed_twins(group, week)
        for r in group:
            twin = twins.get(trip_key(r))
            r["seen_in_job"] = twin["job_id"] if twin else None
            r["seen_trip"] = twin["id"] if twin else None      # its picture goes beside this one
    return rows


def review_queue_count() -> int:
    """How many rows wait for a person: the tab badge, without building the whole queue."""
    with engine.begin() as c:
        return c.execute(select(func.count()).select_from(_trip_join(0).subquery())).scalar() or 0


def approve_trip(trip_id) -> dict:
    """Approve a single row (after a person looked at it) and sync its job's status."""
    with engine.begin() as c:
        t = c.execute(select(trips.c.id, trips.c.job_id, trips.c.status, trips.c.trip_date,
                             trips.c.booking_code, trips.c.base_fare, trips.c.trip_time,
                             trips.c.distance_km, trips.c.pickup_text, trips.c.dropoff_text,
                             trips.c.passenger_paid)
                      .where(trips.c.id == trip_id)).mappings().first()
        if not t:
            return {"error": "not found"}
        if t["status"] != "done":
            return {"error": "ยังอ่านไม่เสร็จ"}
        if not t["trip_date"]:
            return {"error": "ยังไม่ได้ระบุวันที่"}
        if gap := customer_gap(t):
            return {"error": gap}
        if t["base_fare"] is None:
            return {"error": NO_BASE}
        # money guard: this trip is already approved in the same week — approving it again is the
        # exact path that put 52 duplicate rows in the workbook. Any rider, as the round counts a
        # repeat (customer 2026-09-14); it checked the same rider only until verify-duplicate-guard
        # showed rider A's copy approved by hand next to rider B's (2026-10-31). This guard is also
        # what keeps อนุมัติทุกแถวที่ตัวเลขผ่าน from approving two copies in one press.
        if t["booking_code"]:
            jm = c.execute(select(jobs.c.date_from, jobs.c.date_to)
                           .where(jobs.c.id == t["job_id"])).mappings().first()
            q = (select(trips.c.file_name)
                 .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
                 .where(trips.c.committed == 1,
                        trips.c.booking_code == t["booking_code"],
                        jobs.c.date_from == jm["date_from"],
                        jobs.c.date_to == jm["date_to"],
                        trips.c.id != trip_id))
            q = _twin_filter(q, t["booking_code"], t["base_fare"], t["trip_time"])
            twin = c.execute(q.limit(1)).scalar()
            if twin:
                return {"error": f"เที่ยวนี้อนุมัติไปแล้วในสัปดาห์เดียวกัน ({twin}) — "
                                 f"ถ้าเป็นรูปซ้ำให้กดลบแทน"}
            # The same trip under a code read a letter or two differently at Grab's line break:
            # the round holds it (_hold_suspects), and a person's press let it through. W48 counted
            # four trips twice that way (2026-11-24). Only the strong evidence refuses; a regular
            # commute repeats a route, never a code.
            import same_trip
            if t["base_fare"] is not None:
                near, kind = same_trip.find_twin(
                    dict(t), _approved_at_fares(c, (jm["date_from"], jm["date_to"]), [t["base_fare"]]))
                if near is not None and kind == same_trip.CODE:
                    return {"error": f"เที่ยวนี้น่าจะอนุมัติไปแล้วในสัปดาห์เดียวกัน ({near['file_name']}): "
                                     f"{same_trip.REASON[kind]} — ดูรูปคู่กัน ถ้าเที่ยวเดียวกันให้กดไม่ใช้งานนี้"}
        c.execute(update(trips).where(trips.c.id == trip_id)
                  .values(committed=1, auto_approved=0, image_blob=None))
        c.execute(update(trips).where(trips.c.merged_into == trip_id).values(image_blob=None))
        remaining = c.execute(select(func.count()).select_from(trips)
                              .where(trips.c.job_id == t["job_id"], trips.c.status == "done",
                                     trips.c.committed == 0)).scalar()
        c.execute(update(jobs).where(jobs.c.id == t["job_id"])
                  .values(status="committed" if remaining == 0 else "review"))
        return {"ok": True, "job_id": t["job_id"], "job_done": remaining == 0}


def list_ingest_runs(limit=10):
    with engine.begin() as c:
        return [dict(r) for r in c.execute(select(ingest_runs).order_by(ingest_runs.c.id.desc())
                                           .limit(limit)).mappings().all()]


def resolve_issue(key, run_id=None) -> None:
    """Close one open issue — the job it complained about has been dealt with."""
    with engine.begin() as c:
        c.execute(update(ingest_issues)
                  .where(ingest_issues.c.key == key, ingest_issues.c.resolved_run.is_(None))
                  .values(resolved_run=run_id or 0, resolved_at=_now()))


def record_pool_run(mode, week, counts, summary, report) -> int:
    """One row per pool.py run; `counts` = dict(n_images, n_pairs, n_long, n_leftover, n_duplicates)."""
    import json as _json
    with engine.begin() as c:
        return c.execute(insert(pool_runs).values(
            started_at=report.get("started_at") or _now(), finished_at=_now(), mode=mode, week=week,
            summary=summary, report=_json.dumps(report, ensure_ascii=False),
            **{k: counts.get(k, 0) for k in ("n_images", "n_pairs", "n_long", "n_leftover", "n_duplicates")}
        )).inserted_primary_key[0]


def pool_ocr_cache_load(hashes) -> dict:
    """Only the rows asked for, in chunks — the whole table would be megabytes across the wire
    every round, and Neon free counts every byte against 5 GB a month."""
    import json as _json
    hashes = list(hashes)
    out = {}
    if not hashes:
        return out
    with engine.begin() as c:
        for i in range(0, len(hashes), 500):
            part = hashes[i:i + 500]
            for h, info in c.execute(select(pool_ocr_cache.c.hash, pool_ocr_cache.c.info)
                                     .where(pool_ocr_cache.c.hash.in_(part))).all():
                out[h] = _json.loads(info)
    return out


def pool_md5_load(drive_ids) -> dict:
    """{drive file id: md5} — what a past round worked out about pictures still in the pool.

    The OCR verdict is kept under the md5 of the bytes, which is right: the same picture read
    twice must not be read twice. But finding the md5 meant downloading the picture, so a round
    downloaded 404 pictures to discover it needed to look at 88. A Drive file's bytes do not
    change under it, so the id is a safe way in."""
    import json as _json
    ids = [f"id:{i}" for i in drive_ids]
    out = {}
    for k, v in pool_ocr_cache_load(ids).items():
        md5 = (v or {}).get("md5") if isinstance(v, dict) else None
        if md5:
            out[k[3:]] = md5
    return out


def pool_md5_save(mapping: dict) -> None:
    pool_ocr_cache_save({f"id:{i}": {"md5": h} for i, h in (mapping or {}).items() if h})


def pool_ocr_cache_prune(days: int = 30) -> int:
    """Forget images nobody has met for a while — a paired half is filed away and never
    inspected again, so its verdict is dead weight."""
    cutoff = (datetime.now(_TZ_BKK) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with engine.begin() as c:
        return c.execute(pool_ocr_cache.delete().where(pool_ocr_cache.c.created_at < cutoff)).rowcount or 0


def pool_ocr_cache_save(entries: dict) -> None:
    """entries = {md5: info}; hashes already present are left alone."""
    import json as _json
    if not entries:
        return
    with engine.begin() as c:
        have = {r[0] for r in c.execute(select(pool_ocr_cache.c.hash)
                                        .where(pool_ocr_cache.c.hash.in_(list(entries)))).all()}
        rows = [{"hash": h, "info": _json.dumps(v, ensure_ascii=False), "created_at": _now()}
                for h, v in entries.items() if h not in have and v is not None]
        if rows:
            c.execute(insert(pool_ocr_cache), rows)


def recent_pool_runs(limit=10, with_report=False):
    cols = [c for c in pool_runs.c if with_report or c.name != "report"]
    with engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(*cols).order_by(pool_runs.c.id.desc()).limit(limit)).mappings().all()]


def note_issue(key, kind, message, run_id=None) -> None:
    """Record ONE issue without touching the others.

    sync_ingest_issues() resolves everything it was not handed, which is right at the end of a
    round and wrong anywhere else — the web app knows about one job, not about the whole list."""
    with engine.begin() as c:
        row = c.execute(select(ingest_issues.c.id, ingest_issues.c.times_seen)
                        .where(ingest_issues.c.key == key,
                               ingest_issues.c.resolved_run.is_(None))).mappings().first()
        if row:
            c.execute(update(ingest_issues).where(ingest_issues.c.id == row["id"])
                      .values(message=message, last_run=run_id,
                              times_seen=(row["times_seen"] or 1) + 1))
        else:
            c.execute(insert(ingest_issues).values(
                key=key, kind=kind, message=message,
                first_run=run_id, last_run=run_id, times_seen=1))


def sync_ingest_issues(run_id, issues):
    """issues = [(key, kind, message)] seen this run. Open issues seen again get their counter
    bumped; new ones are inserted; open ones NOT seen are auto-resolved (row kept as history).
    'process' issues resolve only when their trip is fixed or deleted, since a failed trip is
    not retried by later runs."""
    seen = {key: (kind, msg) for key, kind, msg in issues}
    with engine.begin() as c:
        open_rows = c.execute(select(ingest_issues)
                              .where(ingest_issues.c.resolved_run.is_(None))).mappings().all()
        open_by_key = {r["key"]: r for r in open_rows}
        for key, (kind, msg) in seen.items():
            row = open_by_key.get(key)
            if row:
                c.execute(update(ingest_issues).where(ingest_issues.c.id == row["id"])
                          .values(last_run=run_id, message=msg,
                                  times_seen=(row["times_seen"] or 1) + 1))
            else:
                c.execute(insert(ingest_issues).values(
                    key=key, kind=kind, message=msg,
                    first_run=run_id, last_run=run_id, times_seen=1))
        for key, row in open_by_key.items():
            if key in seen:
                continue
            if row["kind"] == "process":
                try:
                    tid = int(key.split(":", 1)[1])
                except ValueError:
                    tid = None
                if tid is not None:
                    t = c.execute(select(trips.c.status).where(trips.c.id == tid)).first()
                    if t and t[0] == "error":
                        continue  # still broken — keep open
            c.execute(update(ingest_issues).where(ingest_issues.c.id == row["id"])
                      .values(resolved_run=run_id, resolved_at=_now()))


def list_ingest_issues(limit=100):
    """Open issues first (newest first), then recently resolved history."""
    with engine.begin() as c:
        rows = c.execute(select(ingest_issues)
                         .order_by(ingest_issues.c.resolved_run.isnot(None),
                                   ingest_issues.c.id.desc())
                         .limit(limit)).mappings().all()
        return [dict(r) for r in rows]


# ---------- half-screenshot pairing ----------

def done_trips_for_pairing(job_id):
    """Minimal rows needed to pair top/bottom halves (done, not yet merged)."""
    with engine.begin() as c:
        rows = c.execute(select(trips.c.id, trips.c.file_name, trips.c.kind, trips.c.net_earnings,
                                trips.c.base_fare, trips.c.bonus, trips.c.turbo,
                                trips.c.booking_code, trips.c.merged_into)
                         .where(trips.c.job_id == job_id, trips.c.status == "done")).mappings().all()
        return [dict(r) for r in rows]


def has_merged_child(trip_id) -> bool:
    with engine.begin() as c:
        return bool(c.execute(select(func.count()).select_from(trips)
                              .where(trips.c.merged_into == trip_id)).scalar())


def merge_bottom_into_top(bottom_id, top_id, fields: dict):
    """Fold a bottom-half trip into its top half: copy fields, hide the bottom row."""
    with engine.begin() as c:
        vals = {k: v for k, v in fields.items() if k in set(TRIP_EDITABLE + _SYSTEM_FIELDS)}
        if vals:
            c.execute(update(trips).where(trips.c.id == top_id).values(**vals))
        c.execute(update(trips).where(trips.c.id == bottom_id, trips.c.status == "done")
                  .values(status="merged", merged_into=top_id))


def done_trips_for_dating(job_id, only_missing=True):
    q = (select(trips.c.id, trips.c.file_name)
         .where(trips.c.job_id == job_id, trips.c.status == "done", trips.c.committed == 0))
    if only_missing:
        q = q.where(trips.c.trip_date.is_(None))
    with engine.begin() as c:
        return [dict(r) for r in c.execute(q).mappings().all()]


def trips_with_images(job_id, approved_only=False):
    """Done trips of a job with their image blobs — the merged bottom half's blob attached as
    `bottom_blob`. Only useful while blobs exist (before approval clears them).

    approved_only: the rows the customer's file holds, the only ones that get a delivered picture."""
    q = select(trips.c.id, trips.c.file_name, trips.c.trip_date, trips.c.trip_time,
               trips.c.customer_image, trips.c.image_blob, trips.c.source_url
               ).where(trips.c.job_id == job_id, trips.c.status == "done")
    if approved_only:
        q = q.where(trips.c.committed == 1)
    with engine.begin() as c:
        rows = c.execute(q).mappings().all()
        bottoms = {r["merged_into"]: (r["id"], r["image_blob"], r["source_url"]) for r in c.execute(
            select(trips.c.id, trips.c.merged_into, trips.c.image_blob, trips.c.source_url)
            .where(trips.c.job_id == job_id, trips.c.status == "merged")).mappings().all()}
    out = []
    for r in rows:
        b = bottoms.get(r["id"])
        out.append({"id": r["id"], "file_name": r["file_name"], "trip_date": r["trip_date"],
                    "trip_time": r["trip_time"],
                    "customer_image": r["customer_image"], "source_url": r["source_url"],
                    "top_blob": bytes(r["image_blob"]) if r["image_blob"] else None,
                    "bottom_id": b[0] if b else None,
                    "bottom_blob": bytes(b[1]) if b and b[1] else None,
                    "bottom_source_url": b[2] if b else None})
    return out


def trips_of_job(job_id):
    """Every row of one job, whatever state — id, file_name, service_type, status, note."""
    with engine.begin() as c:
        return [dict(r) for r in c.execute(
            select(trips.c.id, trips.c.file_name, trips.c.service_type, trips.c.status,
                   trips.c.committed, trips.c.note).where(trips.c.job_id == job_id)).mappings().all()]


def set_job_category(job_id, category) -> None:
    with engine.begin() as c:
        c.execute(update(jobs).where(jobs.c.id == job_id).values(category=category))


def get_job_meta(job_id):
    with engine.begin() as c:
        r = c.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
        return dict(r) if r else None


def customer_images_in_week(date_from, date_to):
    """Every customer picture name already handed out in one week, across all of its jobs.

    A picture is named for its rider and week ('WK36-สมชาย4.jpg'), but the number used to be
    chosen from one job's rows. rehome and carry give a rider a second and third job inside one
    week, and each of them started again at 1: 513 names in W36 belonged to two rows or three,
    and 211 of those appeared in a single day. The number has to be picked against the week.

    Finished rows only. A voided trip keeps the name it was given, and that number has to go
    back into the pool: the picture it made is still on Drive, and the next trip to take the
    number uploads over it. Counting voided rows here would leave that stale file there for
    good, and the customer would see a gap in the numbering.
    """
    with engine.begin() as c:
        return [r[0] for r in c.execute(
            select(trips.c.customer_image)
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(jobs.c.date_from == date_from, jobs.c.date_to == date_to,
                   trips.c.status == "done", trips.c.customer_image.isnot(None))).all()]


def drive_ids_for_job(job_id):
    """trip_id -> Drive file id (for re-downloading originals after blobs were cleared)."""
    with engine.begin() as c:
        return {r[1]: r[0] for r in c.execute(select(ingested_files.c.drive_id, ingested_files.c.trip_id)
                                              .where(ingested_files.c.job_id == job_id)).all()}


def jobs_overview():
    """Every job with its week, vehicle group, admin and row counts — for asking questions about
    the roster: who appears in which group, week after week."""
    with engine.begin() as c:
        counts = {r[0]: (r[1], r[2]) for r in c.execute(
            select(trips.c.job_id, func.count(),
                   func.sum(case((trips.c.status == "done", 1), else_=0)))
            .group_by(trips.c.job_id)).all()}
        rows = c.execute(select(jobs.c.id, jobs.c.driver_name, jobs.c.date_from, jobs.c.date_to,
                                jobs.c.category, jobs.c.admin, jobs.c.folder_name, jobs.c.status)
                         .order_by(jobs.c.id)).mappings().all()
    out = []
    for r in rows:
        n_all, n_done = counts.get(r["id"], (0, 0))
        out.append({**dict(r), "images": n_all, "trips": n_done or 0})
    return out


def week_group_counts(date_from, date_to):
    """{vehicle group: approved rows} for one week — what the week already owes the customer.

    Repeats and voided rows are left out: they are on nobody's bill, so they must not make a
    group look full to the pool. Rows still in the review queue are left out too (Fiat
    2026-11-12): most of W46's turned out unusable, and counting them ahead held 6 good Standard
    Bike rows in _พร้อมอ่าน as "group full". If they are approved later and the group goes over,
    the close carries the excess on; the close refuses to start while the queue is not empty.

    A row counts in the group its Service Type names, as the customer and the scorecard count
    it, not in its job's folder: W38 had 4 Standard Bike rows in 2 W Saver folders, so the pool
    saw Saver full at 1,466 and sent 4 of the 20 trips Ops uploaded to fill it into W39
    (2026-09-21). A row with no known service counts by its folder. Rows still waiting in
    _พร้อมอ่าน are not counted here: file_after_read files them against this room."""
    from pipeline import car_is_standard
    group_of = {"Saver Bike": "2 W Saver", "Standard Bike": "2 W Standard",
                "Standard Car": "4 W Standard", "Saver Car": "4 W Standard"}
    with engine.begin() as c:
        rows = c.execute(
            select(trips.c.service_type, jobs.c.category, func.count())
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(jobs.c.date_from == date_from, jobs.c.date_to == date_to,
                   trips.c.status == "done", trips.c.committed == 1,
                   or_(jobs.c.driver_name.is_(None), jobs.c.driver_name != "(รออ่าน)"))
            .group_by(trips.c.service_type, jobs.c.category)).all()
    out = {}
    for svc, cat, n in rows:
        g = group_of.get(car_is_standard((svc or "").strip())) or (cat or "").strip()
        out[g] = out.get(g, 0) + n
    return out


def week_scorecard(date_from, date_to, target=None):
    """What a week looks like against what the customer bought — one pass, read only.

    Every fault W37 hid until somebody went looking is counted here instead: a group over or
    under its target, a row with no delivered picture, two rows sharing one picture name (the
    'cant find match receipt' Norm Asia reported), and a row whose own halves disagree — the
    big green figure on the top half must equal the fare plus the incentives printed on the
    bottom one, which held for 4,399 of W37's 4,410 rows and failed on ten mis-paired ones."""
    import config as _cfg
    from pipeline import car_is_standard
    target = _cfg.WEEKLY_TARGET_PER_GROUP if target is None else target
    t = trips.c
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(
            select(t.id, t.status, t.committed, t.service_type, t.customer_image, t.net_earnings,
                   t.base_fare, t.bonus, t.turbo, t.tolls, jobs.c.category, jobs.c.driver_name)
            .select_from(trips.join(jobs, jobs.c.id == trips.c.job_id))
            .where(jobs.c.date_from == date_from, jobs.c.date_to == date_to)).mappings().all()]
    out = {"rows": len(rows), "by_service": {}, "over": {}, "under": {}, "no_picture": 0,
           "shared_picture": 0, "halves_disagree": [], "error": 0, "pending": 0, "staged": {}}
    seen_pic = {}
    n = lambda v: v or 0                                          # noqa: E731
    for r in rows:
        if r["status"] == "error":
            out["error"] += 1
        elif r["status"] == "pending":
            out["pending"] += 1
        if r["status"] != "done":
            continue
        # one car product: an old 'Saver Car' row counts as Standard Car, as week_group_counts
        # and the overview count it (Fiat 2026-10-31: "Saver Car ให้นับเป็น Standard Car")
        svc = car_is_standard((r["service_type"] or "?").strip())
        if (r["driver_name"] or "") == HOLDING_RIDER:
            # read, but still in the week's _พร้อมอ่าน: on nobody's bill yet and never pictured.
            # W38 counted 15 of them as the car group over target and 19 as unpictured rows, and
            # the page sent people to look for an upload fault (2026-09-21). Said on their own.
            out["staged"][svc] = out["staged"].get(svc, 0) + 1
            continue
        if r["committed"]:              # the queue is not counted (Fiat 2026-11-12), as on every page
            out["by_service"][svc] = out["by_service"].get(svc, 0) + 1
        pic = r["customer_image"]
        if pic:
            seen_pic[pic] = seen_pic.get(pic, 0) + 1
        elif r["committed"]:            # a row still waiting is not pictured until it is approved
            out["no_picture"] += 1
        ride = n(r["base_fare"]) + n(r["bonus"]) + n(r["turbo"])
        green = n(r["net_earnings"])
        if abs(green - ride) > 0.01 and abs(green - ride - n(r["tolls"])) > 0.01:
            out["halves_disagree"].append((r["id"], round(green - ride, 2)))
    out["shared_picture"] = sum(v - 1 for v in seen_pic.values() if v > 1)
    for svc, have in out["by_service"].items():
        if svc in ("Saver Bike", "Standard Bike", "Standard Car"):
            (out["over"] if have > target else out["under"])[svc] = abs(have - target)
            if have == target:
                out["over"].pop(svc, None), out["under"].pop(svc, None)
    return out


def jobs_by_week():
    """{(date_from, date_to): [job meta...]} for every job — used by --exports-only."""
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(select(jobs).order_by(jobs.c.id)).mappings().all()]
    out = {}
    for j in rows:
        out.setdefault((j["date_from"], j["date_to"]), []).append(j)
    return out


# ---------- Drive links + weekly overview (Phase D UI) ----------

def record_drive_file(week, kind, drive_id, name=None, ref=""):
    key = f"{week}|{kind}|{ref}"
    with engine.begin() as c:
        c.execute(delete(drive_files).where(drive_files.c.key == key))
        c.execute(insert(drive_files).values(key=key, week=week, kind=kind, ref=str(ref),
                                             drive_id=str(drive_id), name=name, updated_at=_now()))


def drive_links():
    with engine.begin() as c:
        return [dict(r) for r in c.execute(select(drive_files)).mappings().all()]


def latest_ingest_run():
    with engine.begin() as c:
        r = c.execute(select(ingest_runs).order_by(ingest_runs.c.id.desc()).limit(1)).mappings().first()
        return dict(r) if r else None


def weeks_overview():
    """Jobs grouped by week → category → rider, with per-job counts and Drive links."""
    done = func.sum(case((trips.c.status == "done", 1), else_=0)).label("done")
    waiting = func.sum(case(((trips.c.status == "done") & (trips.c.committed == 0), 1), else_=0)).label("waiting")
    approved = func.sum(case(((trips.c.status == "done") & (trips.c.committed == 1), 1), else_=0)).label("approved")
    auto = func.sum(case(((trips.c.status == "done") & (trips.c.auto_approved == 1), 1), else_=0)).label("auto")
    errors = func.sum(case((trips.c.status == "error", 1), else_=0)).label("errors")
    pending = func.sum(case((trips.c.status == "pending", 1), else_=0)).label("pending")
    images = func.sum(case((trips.c.status != "x", 1), else_=0)).label("images")
    net = func.sum(case(((trips.c.status == "done") & (trips.c.committed == 1), trips.c.net_earnings), else_=0)).label("net")
    q = (select(jobs, done, waiting, approved, auto, errors, pending, images, net)
         .select_from(jobs.outerjoin(trips, trips.c.job_id == jobs.c.id))
         # the waiting room is a step in the round, not a rider and not a group the customer buys
         .where(jobs.c.driver_name != HOLDING_RIDER)
         .group_by(*jobs.c).order_by(jobs.c.date_from.desc(), jobs.c.category, jobs.c.driver_name))
    with engine.begin() as c:
        rows = [dict(r) for r in c.execute(q).mappings().all()]
    links = drive_links()
    by_week_links = {}
    for l in links:
        by_week_links.setdefault(l["week"], {})[(l["kind"], l["ref"])] = l
    weeks = {}
    for j in rows:
        y, w, _ = datetime.strptime(j["date_from"], "%Y-%m-%d").isocalendar()
        wk = f"{y}-W{w:02d}"
        W = weeks.setdefault(wk, {"week": wk, "date_from": j["date_from"], "date_to": j["date_to"],
                                  "riders": 0, "images": 0, "trips": 0, "approved": 0, "auto": 0,
                                  "waiting": 0, "errors": 0, "pending": 0, "net": 0.0,
                                  "xlsx": None, "folder": None, "groups": {}})
        L = by_week_links.get(wk, {})
        if ("xlsx", "") in L:
            W["xlsx"] = L[("xlsx", "")]["drive_id"]
        if ("week_folder", "") in L:
            W["folder"] = L[("week_folder", "")]["drive_id"]
        j["rider_folder"] = L.get(("rider_folder", str(j["id"])), {}).get("drive_id")
        j["net"] = round(j["net"] or 0, 2)
        for k in ("riders", "images", "trips", "approved", "auto", "waiting", "errors", "pending"):
            W[k] += 1 if k == "riders" else (j["done"] if k == "trips" else (j[k] or 0))
        W["net"] = round(W["net"] + (j["net"] or 0), 2)
        W["groups"].setdefault(j["category"] or "อัปโหลดมือ", []).append(j)
    out = list(weeks.values())
    for W in out:
        W["groups"] = [{"category": k, "jobs": v} for k, v in W["groups"].items()]
    return out
