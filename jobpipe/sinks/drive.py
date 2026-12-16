"""Google Drive uploads (drive.file scope): a private folder the app creates, one subfolder per month.

Files are never shared; links open only for Teja's own account.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from jobpipe.sinks.google_auth import GoogleCreds

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"


class Drive:
    def __init__(self, creds: GoogleCreds, root_name: str, root_id: str | None = None) -> None:
        self.creds = creds
        self.root_name = root_name
        self.root_id = root_id
        self._folders: dict[str, str] = {}

    def _find_folder(self, name: str, parent: str | None) -> str | None:
        q = f"name = '{name}' and mimeType = '{FOLDER}' and trashed = false" + (f" and '{parent}' in parents" if parent else "")
        files = self.creds.request("GET", API, params={"q": q, "fields": "files(id)", "spaces": "drive"}).json().get("files", [])
        return files[0]["id"] if files else None

    def folder(self, name: str, parent: str | None = None) -> str:
        key = f"{parent}/{name}"
        if key not in self._folders:
            fid = self._find_folder(name, parent)
            if fid is None:
                meta = {"name": name, "mimeType": FOLDER, **({"parents": [parent]} if parent else {})}
                fid = self.creds.request("POST", API, json=meta, params={"fields": "id"}).json()["id"]
            self._folders[key] = fid
        return self._folders[key]

    def root(self) -> str:
        if not self.root_id:
            self.root_id = self.folder(self.root_name)
        return self.root_id

    def upload_pdf(self, path: Path, subfolder: str | None = None) -> tuple[str, str]:
        """Upload a PDF; returns (file id, view link)."""
        parent = self.folder(subfolder or date.today().strftime("%Y-%m"), self.root())
        meta = {"name": path.name, "parents": [parent], "mimeType": "application/pdf"}
        boundary = "jobpipe-boundary-7f3a"
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: application/pdf\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--".encode()
        resp = self.creds.request("POST", UPLOAD, params={"uploadType": "multipart", "fields": "id,webViewLink"},
                                  content=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        data = resp.json()
        return data["id"], data.get("webViewLink") or f"https://drive.google.com/file/d/{data['id']}/view"
