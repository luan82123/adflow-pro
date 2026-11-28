"""Version 3: tự cập nhật app.

Người bán đặt bản mới ở /admin/ban-moi của máy chủ tài khoản (phiên bản + link tải + SHA-256 của file .exe).
App tải bộ cài về thư mục dữ liệu, kiểm tra SHA-256 và đầu file PE («MZ»), rồi khi khách bấm «Cập nhật ngay»
thì chạy bộ cài im lặng (/S /UPDATE) và thoát; bộ cài chờ app đóng, cài đè (giữ dữ liệu V3) và mở lại app.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MAX_BYTES = 400 * 1024 * 1024
CHUNK = 256 * 1024
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_ID = re.compile(r"(?:/file/d/|[?&]id=)([A-Za-z0-9_-]{10,})")


def version_key(text: str) -> tuple[int, ...]:
    """«3.0.12+abc» → (3, 0, 12). Phần sau + / - (bản rc, sha) không dùng để so lớn nhỏ."""
    head = re.split(r"[+\-]", str(text or ""), maxsplit=1)[0]
    parts = [int(p) for p in re.findall(r"\d+", head)][:4]
    return tuple(parts + [0] * (3 - len(parts))) if parts else ()


def is_newer(latest: str, current: str) -> bool:
    """Chỉ cập nhật lên: số lớn hơn, hoặc cùng số nhưng khác bản build (vd 3.0.0+aaa → 3.0.0+bbb).
    Không bao giờ «cập nhật» về bản số nhỏ hơn (vd máy chủ còn ghi 2.x)."""
    latest, current = str(latest or ""), str(current or "")
    if not latest or latest == current or current.endswith("+dev"):
        return False
    lk, ck = version_key(latest), version_key(current)
    if not lk or not ck:
        return False
    if lk != ck:
        return lk > ck
    return True


def direct_url(url: str) -> str:
    """Link chia sẻ Google Drive → link tải thẳng file. Link khác giữ nguyên."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        return ""
    host = (parsed.hostname or "").lower()
    if host in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        match = _DRIVE_ID.search(url)
        if match:
            return f"https://drive.usercontent.google.com/download?id={match.group(1)}&export=download&confirm=t"
    return url


def can_self_update() -> bool:
    """Chỉ bản đóng gói chạy trên Windows mới tự cài được (bộ cài NSIS)."""
    if os.environ.get("ADFLOW_SELF_UPDATE") == "1":
        return True
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"


class Updater:
    """Trạng thái tải bản mới, an toàn khi gọi từ nhiều luồng."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.state: dict = {"status": "idle", "version": "", "done": 0, "total": 0, "error": "", "path": "", "notes": ""}

    def snapshot(self) -> dict:
        with self._lock:
            out = dict(self.state)
        out.pop("path", None)
        if out["total"]:
            out["percent"] = min(100, int(out["done"] * 100 / out["total"]))
        return out

    def _set(self, **changes) -> None:
        with self._lock:
            self.state.update(changes)

    def ready_path(self) -> Path | None:
        with self._lock:
            if self.state["status"] == "ready" and self.state["path"]:
                path = Path(self.state["path"])
                return path if path.is_file() else None
        return None

    def start(self, version: str, url: str, sha256: str, notes: str = "", opener=None) -> bool:
        """Bắt đầu tải nền nếu chưa tải/đang tải đúng bản này. Trả True nếu đã bắt đầu."""
        sha256 = str(sha256 or "").lower()
        link = direct_url(str(url or ""))
        if not version or not link or not SHA_RE.match(sha256):
            return False
        with self._lock:
            same = self.state["version"] == version
            if same and self.state["status"] in ("downloading", "ready", "installing"):
                return False
            self.state.update(status="downloading", version=version, done=0, total=0, error="", path="", notes=str(notes or "")[:500])
        target = self.folder / f"AdFlowPro-{re.sub(r'[^0-9A-Za-z.+_-]', '', version)}-CaiDat.exe"
        if self._verify(target, sha256):
            size = target.stat().st_size
            self._set(status="ready", path=str(target), done=size, total=size)
            return True
        self._thread = threading.Thread(target=self._download, args=(link, target, sha256, opener), daemon=True, name="adflow-update")
        self._thread.start()
        return True

    @staticmethod
    def _verify(path: Path, sha256: str) -> bool:
        if not path.is_file():
            return False
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            head = handle.read(2)
            digest.update(head)
            for block in iter(lambda: handle.read(CHUNK), b""):
                digest.update(block)
        return head == b"MZ" and digest.hexdigest() == sha256

    def _download(self, link: str, target: Path, sha256: str, opener=None) -> None:
        part = target.with_suffix(".part")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for old in self.folder.glob("AdFlowPro-*-CaiDat.*"):
                if old != target:
                    try:
                        old.unlink()
                    except OSError:
                        pass
            req = urllib.request.Request(link, headers={"User-Agent": "AdFlowPro-Updater"})
            fetch = opener or urllib.request.urlopen
            digest = hashlib.sha256()
            done = 0
            first = b""
            with fetch(req, timeout=60) as resp, part.open("wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                if total > MAX_BYTES:
                    raise ValueError("File bản mới quá lớn.")
                self._set(total=total)
                while True:
                    block = resp.read(CHUNK)
                    if not block:
                        break
                    if not first:
                        first = block[:2]
                    done += len(block)
                    if done > MAX_BYTES:
                        raise ValueError("File bản mới quá lớn.")
                    digest.update(block)
                    out.write(block)
                    self._set(done=done)
            if first != b"MZ":
                raise ValueError("Link tải không trả về file cài đặt (.exe). Kiểm tra link ở trang Bản mới (Google Drive phải để «Bất kỳ ai có đường liên kết»).")
            if digest.hexdigest() != sha256:
                raise ValueError("File tải về không khớp mã SHA-256 nên AdFlow không cài. Kiểm tra lại link và mã SHA-256 ở trang Bản mới.")
            os.replace(part, target)
            self._set(status="ready", path=str(target), done=done, total=done or total)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            try:
                part.unlink()
            except OSError:
                pass
            message = str(exc) if isinstance(exc, ValueError) else "Không tải được bản mới (mạng hoặc link). App sẽ thử lại sau."
            self._set(status="error", error=message)

    def launch_installer(self, runner=None) -> bool:
        """Chạy bộ cài im lặng chế độ cập nhật. Trả True nếu đã chạy (app phải tự thoát ngay sau đó)."""
        path = self.ready_path()
        if not path:
            return False
        args = [str(path), "/S", "/UPDATE"]
        if runner is not None:
            runner(args)
        else:
            flags = 0
            if sys.platform == "win32":
                flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(args, close_fds=True, creationflags=flags)
        self._set(status="installing")
        return True

    def wait(self, timeout: float = 30.0) -> None:
        if self._thread:
            self._thread.join(timeout)
        deadline = time.time() + timeout
        while self.snapshot()["status"] == "downloading" and time.time() < deadline:
            time.sleep(0.05)
