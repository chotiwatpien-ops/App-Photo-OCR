# -*- coding: utf-8 -*-
"""Google Drive access for ingest — plus a local-folder stand-in for testing without Drive.

Both expose the same tiny interface:
    list_folders(parent_id) -> [{id, name}]
    list_images(parent_id)  -> [{id, name, mime, url}]
    download(file_id)       -> bytes
    upload_xlsx(parent_id, name, data) -> file id   (overwrites a same-named file)
"""
import hashlib
import io
import json
import os
import threading
from pathlib import Path

IMAGE_MIMES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
EXT_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


PARENTS_PER_QUERY = 40      # what fits one Drive query: 40 ids are about 2,000 characters


def _quoted(name: str) -> str:
    """A name as a Drive query string literal. Album names are typed by admins and can hold an
    apostrophe: unescaped, it ends the literal and Drive answers 400, which stopped the pool step
    on every round for a day and left four car albums unread."""
    return "'" + name.replace("\\", "\\\\").replace("'", "\\'") + "'"


class DriveClient:
    """Service-account client. Share the Inbox/Exports folders with the service account email."""

    SCOPES = ["https://www.googleapis.com/auth/drive"]

    def __init__(self, service_account_json: str = None, oauth_token_json: str = None):
        """Prefers a user OAuth token (can WRITE to a personal Drive); falls back to a service
        account (read-only in practice — Google gives service accounts no storage quota)."""
        from googleapiclient.discovery import build

        self._local = threading.local()  # googleapiclient/httplib2 objects are not thread-safe
        creds = None
        tok = oauth_token_json or os.environ.get("DRIVE_OAUTH_TOKEN_JSON")
        if tok:
            from google.oauth2.credentials import Credentials
            info = json.loads(tok) if tok.strip().startswith("{") else json.loads(Path(tok).read_text(encoding="utf-8"))
            creds = Credentials.from_authorized_user_info(info, self.SCOPES)
            self.mode = "oauth"
        else:
            from google.oauth2 import service_account
            raw = service_account_json or os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]
            info = json.loads(raw) if raw.strip().startswith("{") else json.loads(Path(raw).read_text(encoding="utf-8"))
            creds = service_account.Credentials.from_service_account_info(info, scopes=self.SCOPES)
            self.mode = "service_account"
        self._creds = creds
        self._build = build

    @property
    def svc(self):
        """A Drive API client per thread, so uploads/downloads can run in parallel safely."""
        s = getattr(self._local, "svc", None)
        if s is None:
            s = self._local.svc = self._build("drive", "v3", credentials=self._creds, cache_discovery=False)
        return s

    def _list(self, q, fields):
        """Every listing, one page at a time, through the same retry as the writes.

        This was the one path that reached Drive without it, and it is the most-called one of
        the lot — list_folders and list_images both come through here. A run that holds a
        connection open for an hour outlives it: run #129 died in the pool step and the
        wrong-wheel apply died on its very last read, after every file had already been moved
        and every customer picture rebuilt, both with 'EOF occurred in violation of protocol'.
        A dropped socket is not a missing folder, and it should not read as one."""
        out, token = [], None
        while True:
            def _page(tok=token):
                return self.svc.files().list(
                    q=q, fields=f"nextPageToken, files({fields})", pageSize=1000, pageToken=tok,
                    supportsAllDrives=True, includeItemsFromAllDrives=True).execute()

            resp = self._retry(_page)
            out.extend(resp.get("files", []))
            token = resp.get("nextPageToken")
            if not token:
                return out

    def list_folders(self, parent_id):
        # modifiedTime rides along: Drive stamps a folder when a file is added to or removed
        # from it, which is how a round can tell that a rider folder holds exactly what it held
        # last time and skip listing it. It costs nothing to ask for.
        rows = self._list(f"'{parent_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false",
                          "id, name, modifiedTime")
        return [{"id": r["id"], "name": r["name"], "mtime": r.get("modifiedTime")} for r in rows]

    def list_images(self, parent_id):
        rows = self._list(f"'{parent_id}' in parents and trashed=false", "id, name, mimeType, webViewLink")
        return [{"id": r["id"], "name": r["name"], "mime": r["mimeType"], "url": r.get("webViewLink")}
                for r in rows if r["mimeType"] in IMAGE_MIMES]

    def _in_many(self, parent_ids, which, fields):
        """One listing over many folders: a whole week in about ten calls instead of one per rider."""
        out = []
        for i in range(0, len(parent_ids), PARENTS_PER_QUERY):
            any_of = " or ".join(f"'{p}' in parents" for p in parent_ids[i:i + PARENTS_PER_QUERY])
            out += self._list(f"({any_of}) and {which} and trashed=false", f"{fields}, parents")
        return out

    def folders_in(self, parent_ids):
        rows = self._in_many(parent_ids, "mimeType='application/vnd.google-apps.folder'", "id, name")
        return [{"id": r["id"], "name": r["name"], "parent": r["parents"][0]} for r in rows]

    def images_in(self, parent_ids):
        return [{"id": r["id"], "parent": r["parents"][0]}
                for r in self._in_many(parent_ids, "mimeType contains 'image/'", "id")]

    def _retry(self, fn, tries=3):
        """Transient Drive faults (timeouts, half-reads, 502s) killed 32 files in one stormy
        round — one attempt per file is not enough. Retry with backoff and a fresh API client
        (a broken SSL session lives inside the cached per-thread client)."""
        import time
        last = None
        for attempt in range(tries):
            try:
                return fn()
            except Exception as e:  # noqa: BLE001 - network faults come in many shapes
                last = e
                self._local.svc = None  # rebuild the thread's client on next use
                time.sleep(2 * (attempt + 1))
        raise last

    def download(self, file_id) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        def _dl():
            buf = io.BytesIO()
            req = self.svc.files().get_media(fileId=file_id, supportsAllDrives=True)
            dl = MediaIoBaseDownload(buf, req)
            done = False
            while not done:
                _, done = dl.next_chunk()
            return buf.getvalue()

        return self._retry(_dl)

    def md5(self, file_id):
        """md5 of the bytes Drive holds for a file right now, without downloading them."""
        def _get():
            return self.svc.files().get(fileId=file_id, fields="md5Checksum",
                                        supportsAllDrives=True).execute()
        return self._retry(_get).get("md5Checksum")

    def ensure_folder(self, parent_id, name) -> str:
        """Id of child folder `name`, created if missing."""
        def _ensure():
            q = (f"'{parent_id}' in parents and name={_quoted(name)} and "
                 f"mimeType='application/vnd.google-apps.folder' and trashed=false")
            found = self._list(q, "id")
            if found:
                return found[0]["id"]
            meta = {"name": name, "parents": [parent_id], "mimeType": "application/vnd.google-apps.folder"}
            return self.svc.files().create(body=meta, fields="id", supportsAllDrives=True).execute()["id"]
        return self._retry(_ensure)

    def upload_file(self, parent_id, name, data: bytes, mime: str) -> str:
        """Create or overwrite `name` inside the folder."""
        from googleapiclient.http import MediaIoBaseUpload

        def _up():
            media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime, resumable=False)
            existing = self._list(f"'{parent_id}' in parents and name={_quoted(name)} and trashed=false", "id")
            if existing:
                fid = existing[0]["id"]
                self.svc.files().update(fileId=fid, media_body=media, supportsAllDrives=True).execute()
                return fid
            meta = {"name": name, "parents": [parent_id], "mimeType": mime}
            return self.svc.files().create(body=meta, media_body=media, fields="id",
                                           supportsAllDrives=True).execute()["id"]

        return self._retry(_up)

    def upload_xlsx(self, parent_id, name, data: bytes) -> str:
        return self.upload_file(parent_id, name, data, XLSX_MIME)

    def replace_content(self, file_id, data: bytes, mime: str) -> None:
        """New bytes for a file that keeps its id, name and folder (rows point at the id)."""
        from googleapiclient.http import MediaIoBaseUpload

        def _rep():
            media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime, resumable=False)
            self.svc.files().update(fileId=file_id, media_body=media, supportsAllDrives=True).execute()

        self._retry(_rep)

    def create_file(self, parent_id, name, data: bytes, mime: str) -> str:
        """Always a new file, even when one of that name is already there.

        upload_file's overwrite is right for the workbook and wrong for a stitched trip: two
        trips are two files whatever they are called, and a name is not a reason to lose one.
        Drive keeps same-named files side by side; ingest tells them apart by content."""
        from googleapiclient.http import MediaIoBaseUpload

        def _mk():
            media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime, resumable=False)
            meta = {"name": name, "parents": [parent_id], "mimeType": mime}
            return self.svc.files().create(body=meta, media_body=media, fields="id",
                                           supportsAllDrives=True).execute()["id"]

        return self._retry(_mk)

    def file_meta(self, file_id) -> dict:
        """{id, name, parents} of one file or folder — where a rider folder sits today."""
        def _get():
            return self.svc.files().get(fileId=file_id, fields="id, name, parents",
                                        supportsAllDrives=True).execute()
        r = self._retry(_get)
        return {"id": r["id"], "name": r.get("name"), "parents": r.get("parents", [])}

    def rename_file(self, file_id, new_name) -> None:
        """Give a file another name, where it is — same id, same folder, same bytes."""
        self._retry(lambda: self.svc.files().update(fileId=file_id, body={"name": new_name},
                                                    fields="id", supportsAllDrives=True).execute())

    def move_file(self, file_id, new_parent_id) -> None:
        """Re-parent a file (no copy, no delete — the same file id ends up in the new folder)."""
        def _mv():
            meta = self.svc.files().get(fileId=file_id, fields="parents", supportsAllDrives=True).execute()
            self.svc.files().update(fileId=file_id, addParents=new_parent_id,
                                    removeParents=",".join(meta.get("parents", [])),
                                    fields="id", supportsAllDrives=True).execute()
        self._retry(_mv)

    def images_modified_since(self, since_rfc3339, limit=100):
        """Every image this token can see that was touched after a moment, newest first.

        Walking the Inbox tree costs 600-odd list calls and five minutes, and four rounds out of
        four lately found nothing to do. This is the same question in ONE call. It searches the
        whole Drive rather than a subtree — Drive cannot filter by ancestor — so it answers with
        more than the Inbox; the caller checks the ids it gets back against what it has already
        ingested, which is exact. Returning a full page means 'too many to judge'."""
        def _q():
            return self.svc.files().list(
                q=f"mimeType contains 'image/' and trashed=false and modifiedTime > '{since_rfc3339}'",
                fields="files(id, name)", pageSize=limit, orderBy="modifiedTime desc",
                supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        return [{"id": r["id"], "name": r.get("name")} for r in self._retry(_q).get("files", [])]

    def folders_modified_since(self, since_rfc3339, limit=20):
        """Folders touched after a moment — the other half of 'is there anything new'.

        Moving a file into a folder does not change the file's modifiedTime, so a folder Ops
        filled with pictures that already existed elsewhere is invisible to the image probe.
        The folder itself is always new. One more call, and a round stops being able to skip
        past a delivery."""
        def _q():
            return self.svc.files().list(
                q=("mimeType = 'application/vnd.google-apps.folder' and trashed=false "
                   f"and modifiedTime > '{since_rfc3339}'"),
                fields="files(id, name)", pageSize=limit, orderBy="modifiedTime desc",
                supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        return [{"id": r["id"], "name": r.get("name")} for r in self._retry(_q).get("files", [])]


class LocalDrive:
    """Same interface over a local directory tree — for testing ingest without Google."""

    def __init__(self, root):
        self.root = Path(root)

    def list_folders(self, parent_id):
        p = Path(parent_id)
        # nanoseconds, because Drive's own stamp has milliseconds: a whole-second stamp would
        # call a folder unchanged when a file landed in it the same second it was read
        return [{"id": str(d), "name": d.name, "mtime": str(d.stat().st_mtime_ns)}
                for d in sorted(p.iterdir()) if d.is_dir()]

    def list_images(self, parent_id):
        p = Path(parent_id)
        return [{"id": str(f), "name": f.name, "mime": EXT_MIME[f.suffix.lower()], "url": f.as_uri()}
                for f in sorted(p.iterdir()) if f.is_file() and f.suffix.lower() in EXT_MIME]

    def folders_in(self, parent_ids):
        return [{"id": f["id"], "name": f["name"], "parent": p} for p in parent_ids for f in self.list_folders(p)]

    def images_in(self, parent_ids):
        return [{"id": f["id"], "parent": p} for p in parent_ids for f in self.list_images(p)]

    def download(self, file_id) -> bytes:
        return Path(file_id).read_bytes()

    def md5(self, file_id):
        return hashlib.md5(Path(file_id).read_bytes()).hexdigest()

    def ensure_folder(self, parent_id, name) -> str:
        p = Path(parent_id) / name
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def upload_file(self, parent_id, name, data: bytes, mime: str) -> str:
        out = Path(parent_id)
        out.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
        return str(out / name)

    def upload_xlsx(self, parent_id, name, data: bytes) -> str:
        return self.upload_file(parent_id, name, data, XLSX_MIME)

    def replace_content(self, file_id, data: bytes, mime: str) -> None:
        Path(file_id).write_bytes(data)

    def create_file(self, parent_id, name, data: bytes, mime: str) -> str:
        """A filesystem cannot hold two files of one name, so the second gets ' (2)' — the
        point is the same: nothing already there is written over."""
        out = Path(parent_id)
        out.mkdir(parents=True, exist_ok=True)
        stem, ext = (name.rsplit(".", 1) + [""])[:2]
        p, i = out / name, 1
        while p.exists():
            i += 1
            p = out / (f"{stem} ({i}).{ext}" if ext else f"{stem} ({i})")
        p.write_bytes(data)
        return str(p)

    def file_meta(self, file_id) -> dict:
        p = Path(file_id)
        return {"id": str(p), "name": p.name, "parents": [str(p.parent)]}

    def rename_file(self, file_id, new_name) -> None:
        src = Path(file_id)
        src.rename(src.with_name(new_name))

    def move_file(self, file_id, new_parent_id) -> None:
        src = Path(file_id)
        dst = Path(new_parent_id)
        dst.mkdir(parents=True, exist_ok=True)
        src.rename(dst / src.name)
