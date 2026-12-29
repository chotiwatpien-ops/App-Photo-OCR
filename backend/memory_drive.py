# -*- coding: utf-8 -*-
"""A Drive held in memory, for the tests: the interface of drive_client.DriveClient that a round uses."""
import hashlib
from datetime import datetime, timezone


class MemoryDrive:
    """A picture keeps its id when it moves, as on Google Drive (a LocalDrive id is its path)."""

    def __init__(self):
        self.folders, self.files, self.n = {}, {}, 0

    def _id(self):
        self.n += 1
        return f"id{self.n}"

    def list_folders(self, parent):
        now = datetime.now(timezone.utc).isoformat()
        return [{"id": i, "name": n, "mtime": now} for i, (p, n) in self.folders.items() if p == parent]

    def ensure_folder(self, parent, name):
        found = next((i for i, v in self.folders.items() if v == (parent, name)), None)
        if found is None:
            found = self._id()
            self.folders[found] = (parent, name)
        return found

    def list_images(self, parent):
        return [{"id": i, "name": n, "mime": "image/jpeg", "url": None}
                for i, (p, n, _b) in self.files.items() if p == parent]

    def folders_in(self, parents):
        return [{"id": i, "name": n, "parent": p} for i, (p, n) in self.folders.items() if p in parents]

    def images_in(self, parents):
        return [{"id": i, "parent": p} for i, (p, _n, _b) in self.files.items() if p in parents]

    def upload_file(self, parent, name, data, _mime):
        """A second file of the same name takes the first one's place, as DriveClient's does."""
        i = next((f for f, (p, n, _b) in self.files.items() if (p, n) == (parent, name)), None) or self._id()
        self.files[i] = (parent, name, data)
        return i

    create_file = upload_file

    def upload_xlsx(self, parent, name, data):
        return self.upload_file(parent, name, data, "")

    def download(self, fid):
        return self.files[fid][2]

    def md5(self, fid):
        return hashlib.md5(self.files[fid][2]).hexdigest()

    def file_meta(self, fid):
        return {"id": fid, "parents": [(self.folders.get(fid) or self.files[fid])[0]]}

    def move_file(self, fid, dest):
        assert dest in self.folders, dest
        self.files[fid] = (dest, *self.files[fid][1:])

    def path(self, fid):
        node, parts = self.files[fid][0], []
        while node in self.folders:
            node, name = self.folders[node]
            parts.append(name)
        return "/".join(reversed(parts))
