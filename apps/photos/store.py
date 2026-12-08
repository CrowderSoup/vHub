"""Where display copies live: vUpload in production, a local folder otherwise.

vUpload (internal, http://vupload:8080; its API.md) takes a file in three
steps: create an upload (gets a presigned Spaces PUT URL), PUT the bytes,
complete. Reading is a 5-minute presigned GET, so vHub fetches the bytes and
serves them itself at a stable, cacheable address. `open` streams them, so a
photo is passed on chunk by chunk rather than held in memory whole.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import requests
from django.conf import settings

log = logging.getLogger(__name__)

CHUNK = 64 * 1024


@dataclass
class Download:
    """A file being read: its chunks, its size if known, and close(), which
    must be called once done (or abandoned)."""

    chunks: Iterator[bytes]
    length: int | None
    close: Callable[[], None]


class StoreError(Exception):
    def __init__(self, message, code="error", status=0):
        super().__init__(message)
        self.code = code
        self.status = status


class VUploadStore:
    def __init__(self, base_url: str, key: str, timeout: float = 10):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {key}"
        # Spaces gets no vUpload key.
        self.bare = requests.Session()

    def _call(self, method, path, *, json=None, params=None, ok=()):
        # vUpload restarts in place on deploy, so a refused connection gets one retry.
        for attempt in (1, 2):
            try:
                resp = self.session.request(
                    method, self.base_url + path, json=json, params=params, timeout=self.timeout
                )
                break
            except requests.ConnectionError as exc:
                if attempt == 2:
                    raise StoreError(f"vUpload unreachable: {exc}", "unreachable") from exc
            except requests.RequestException as exc:
                raise StoreError(f"vUpload unreachable: {exc}", "unreachable") from exc
        if resp.status_code in ok:
            return None
        if resp.status_code >= 400:
            try:
                err = resp.json()["error"]
                code, message = err["code"], err["message"]
            except (ValueError, KeyError, TypeError):
                code, message = "error", resp.text[:200]
            raise StoreError(f"vUpload {resp.status_code} {code}: {message}", code, resp.status_code)
        return resp.json() if resp.content else None

    def put(self, *, owner: str, filename: str, content_type: str, data: bytes) -> str:
        created = self._call(
            "POST",
            "/v1/uploads",
            json={"owner": owner, "filename": filename, "content_type": content_type, "size": len(data)},
        )
        file_id = created["file"]["id"]
        try:
            resp = self.bare.request(
                created.get("upload_method", "PUT"),
                created["upload_url"],
                data=data,
                headers=created.get("upload_headers") or {},
                timeout=60,
            )
        except requests.RequestException as exc:
            raise StoreError(f"upload to Spaces failed: {exc}", "upload_failed") from exc
        if resp.status_code >= 300:
            raise StoreError(f"Spaces refused the upload: {resp.status_code}", "upload_failed", resp.status_code)
        self._call("POST", f"/v1/files/{file_id}/complete")
        return file_id

    def get(self, file_id: str) -> bytes:
        url = self._call("GET", f"/v1/files/{file_id}/url", params={"disposition": "inline"})["url"]
        try:
            resp = self.bare.get(url, timeout=30)
        except requests.RequestException as exc:
            raise StoreError(f"download from Spaces failed: {exc}", "download_failed") from exc
        if resp.status_code != 200:
            raise StoreError(f"Spaces answered {resp.status_code}", "download_failed", resp.status_code)
        return resp.content

    def open(self, file_id: str) -> Download:
        """The file, streaming: the status is checked here, the body is read
        as the chunks are."""
        url = self._call("GET", f"/v1/files/{file_id}/url", params={"disposition": "inline"})["url"]
        try:
            # Identity: WebP is already compressed, and Content-Length only
            # matches iter_content() when nothing is being decompressed.
            resp = self.bare.get(url, headers={"Accept-Encoding": "identity"}, timeout=30, stream=True)
        except requests.RequestException as exc:
            raise StoreError(f"download from Spaces failed: {exc}", "download_failed") from exc
        if resp.status_code != 200:
            resp.close()
            raise StoreError(f"Spaces answered {resp.status_code}", "download_failed", resp.status_code)
        length = None if resp.headers.get("Content-Encoding") else resp.headers.get("Content-Length")
        return Download(resp.iter_content(CHUNK), int(length) if length and length.isdigit() else None, resp.close)

    def delete(self, file_id: str) -> None:
        self._call("DELETE", f"/v1/files/{file_id}", ok=(404,))

    def usage(self, owner: str) -> dict:
        return self._call("GET", f"/v1/owners/{owner}/usage")


class LocalStore:
    """Development and tests: files in PHOTO_LOCAL_DIR."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, file_id: str) -> Path:
        if not file_id.isalnum():
            raise StoreError("bad file id", "not_found", 404)
        return self.root / file_id

    def put(self, *, owner: str, filename: str, content_type: str, data: bytes) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        file_id = secrets.token_hex(16)
        self._path(file_id).write_bytes(data)
        return file_id

    def get(self, file_id: str) -> bytes:
        try:
            return self._path(file_id).read_bytes()
        except FileNotFoundError as exc:
            raise StoreError("no such file", "not_found", 404) from exc

    def open(self, file_id: str) -> Download:
        try:
            f = self._path(file_id).open("rb")
        except FileNotFoundError as exc:
            raise StoreError("no such file", "not_found", 404) from exc
        try:
            size = os.fstat(f.fileno()).st_size
        except Exception:
            f.close()
            raise
        return Download(iter(lambda: f.read(CHUNK), b""), size, f.close)

    def delete(self, file_id: str) -> None:
        self._path(file_id).unlink(missing_ok=True)

    def usage(self, owner: str) -> dict:
        files = list(self.root.glob("*")) if self.root.exists() else []
        return {"bytes": sum(f.stat().st_size for f in files), "files": len(files), "limit_bytes": None}


# One VUploadStore per settings pair for the life of the process so its
# requests.Sessions aren't leaked per request (matching apps/sources).
_stores: dict[tuple[str, str], VUploadStore] = {}


def get_store():
    if settings.VUPLOAD_URL and settings.VUPLOAD_APP_KEY:
        key = (settings.VUPLOAD_URL, settings.VUPLOAD_APP_KEY)
        store = _stores.get(key)
        if store is None:
            store = _stores[key] = VUploadStore(*key)
        return store
    return LocalStore(settings.PHOTO_LOCAL_DIR)
