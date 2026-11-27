"""QL-31: «Đọc lại từ TikTok» chạy nền, song song có giới hạn.

- Chỉ đọc (campaign/get, adgroup/get). Không gọi hàm ghi nào.
- Mỗi tài khoản có hạn riêng; tài khoản lỗi giữ bản lưu cũ (replace_campaign_cache chỉ chạy khi đọc đủ).
- Toàn bộ request đi qua bộ giới hạn chung của app trong tiktok_api (8 QPS / 500 QPM trên Live).
- Mặc định bỏ qua tài khoản Die / Chờ duyệt (người dùng chốt). «Chưa rõ» và «Hạn chế» vẫn đọc.
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import accstatus
from appconfig import env

WORKERS = 4
ACCOUNT_DEADLINE = 45.0
JOB_DEADLINE = 900.0
SKIP_GROUPS = {accstatus.DEAD, accstatus.PENDING}

_CANCEL: dict[str, threading.Event] = {}
_THREADS: dict[str, threading.Thread] = {}
_GUARD = threading.Lock()


def _float_env(name: str, default: float, low: float, high: float) -> float:
    raw = (env(name, "") or "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if low <= value <= high else default


def workers() -> int:
    return int(_float_env("ADFLOW_READ_WORKERS", WORKERS, 1, 8))


def plan_accounts(accounts: list[dict], *, include_inactive: bool) -> tuple[list[dict], list[dict]]:
    """Tách tài khoản sẽ đọc và tài khoản bỏ qua."""
    chosen, skipped = [], []
    for row in accounts:
        if not include_inactive and accstatus.group(row.get("status")) in SKIP_GROUPS:
            skipped.append(row)
        else:
            chosen.append(row)
    return chosen, skipped


def _entry(row: dict, state: str, **extra) -> dict:
    item = {
        "name": row.get("name") or str(row.get("advertiser_id")),
        "state": state,
        "error": "",
        "ms": 0,
        "status_group": accstatus.group(row.get("status")),
    }
    item.update(extra)
    return item


def run(store, api, accounts: list[dict], *, levels=("campaign", "adgroup"), job_id: str = "", cancel: threading.Event | None = None,
        account_deadline: float | None = None, job_deadline: float | None = None, max_workers: int | None = None,
        skipped: list[dict] | None = None) -> dict:
    """Đọc danh sách cho từng tài khoản. Trả {advertiser_id: entry}. Ghi tiến độ vào read_jobs nếu có job_id."""
    from bulkedit import _sync

    account_deadline = account_deadline or _float_env("ADFLOW_READ_ACCOUNT_DEADLINE", ACCOUNT_DEADLINE, 5, 600)
    job_deadline = job_deadline or _float_env("ADFLOW_READ_JOB_DEADLINE", JOB_DEADLINE, 10, 3600)
    cancel = cancel or threading.Event()
    lock = threading.Lock()
    per: dict[str, dict] = {}
    for row in skipped or []:
        per[str(row["advertiser_id"])] = _entry(row, "skipped", error="Bỏ qua: tài khoản không hoạt động. Giữ bản lưu cũ.")
    for row in accounts:
        per[str(row["advertiser_id"])] = _entry(row, "queued")

    def save(state: str | None = None) -> None:
        if job_id:
            with lock:
                snapshot = {key: dict(value) for key, value in per.items()}
            store.update_read_job(job_id, snapshot, state)

    def work(row: dict) -> None:
        adv = str(row["advertiser_id"])
        if cancel.is_set():
            with lock:
                per[adv].update(state="cancelled")
            return
        started = time.monotonic()
        with lock:
            per[adv].update(state="running", started=started)
        errors = []
        finished = 0
        for level in levels:
            if cancel.is_set():
                break
            message = _sync(store, api, adv, level)
            finished += 1
            if message:
                errors.append(message)
        if errors:
            state = "error"
        elif finished < len(levels):
            state = "cancelled"
        else:
            state = "ok"
        with lock:
            if per[adv]["state"] in ("running", "timeout"):
                per[adv].update(
                    state=state,
                    error=errors[0] if errors else ("Đã huỷ giữa chừng." if state == "cancelled" else ""),
                    ms=int((time.monotonic() - started) * 1000),
                )
        save()

    save()
    if not accounts:
        save("done")
        return per
    pool = ThreadPoolExecutor(max_workers=max_workers or workers(), thread_name_prefix="adflow-read")
    futures = {pool.submit(work, row): str(row["advertiser_id"]) for row in accounts}
    job_end = time.monotonic() + job_deadline
    pending = set(futures)
    final = "done"
    try:
        while pending:
            if cancel.is_set():
                final = "cancelled"
                break
            if time.monotonic() >= job_end:
                final = "timeout"
                break
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            now = time.monotonic()
            with lock:
                for value in per.values():
                    if value["state"] == "running" and now - value.get("started", now) > account_deadline:
                        value["state"] = "timeout"
                        value["error"] = f"Quá {int(account_deadline)} giây chưa đọc xong. Giữ bản lưu cũ."
            if done:
                save()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        with lock:
            for value in per.values():
                if value["state"] == "queued":
                    value["state"] = "cancelled" if final == "cancelled" else "timeout"
                    value["error"] = "Đã huỷ." if final == "cancelled" else "Hết thời gian của lượt đọc. Giữ bản lưu cũ."
                elif value["state"] == "running" and final != "done":
                    value["state"] = "timeout"
                    value["error"] = "Lượt đọc kết thúc trước khi tài khoản này xong. Giữ bản lưu cũ."
                value.pop("started", None)
        save(final)
    return per


def start(store, api, accounts: list[dict], *, level: str, actor: str, include_inactive: bool) -> str:
    """Tạo job và chạy trong luồng nền. Một lúc chỉ một job; job đang chạy thì trả id đó."""
    with _GUARD:
        current = store.running_read_job()
        if current and current["job_id"] in _THREADS and _THREADS[current["job_id"]].is_alive():
            return current["job_id"]
        if current:
            store.set_read_job_state(current["job_id"], "interrupted")
        chosen, skipped = plan_accounts(accounts, include_inactive=include_inactive)
        job_id = uuid.uuid4().hex[:16]
        initial = {str(row["advertiser_id"]): _entry(row, "queued") for row in chosen}
        for row in skipped:
            initial[str(row["advertiser_id"])] = _entry(row, "skipped", error="Bỏ qua: tài khoản không hoạt động. Giữ bản lưu cũ.")
        store.create_read_job(job_id, actor, level, [str(row["advertiser_id"]) for row in chosen], initial)
        event = threading.Event()
        _CANCEL[job_id] = event

        def body() -> None:
            try:
                run(store, api, chosen, job_id=job_id, cancel=event, skipped=skipped)
            except Exception:  # pragma: no cover - luồng nền không được làm sập app
                store.set_read_job_state(job_id, "error")
            finally:
                _CANCEL.pop(job_id, None)

        thread = threading.Thread(target=body, name=f"adflow-readjob-{job_id}", daemon=True)
        _THREADS[job_id] = thread
        thread.start()
        return job_id


def cancel(job_id: str) -> bool:
    event = _CANCEL.get(job_id)
    if not event:
        return False
    event.set()
    return True


def wait_for(job_id: str, timeout: float = 30.0) -> None:
    """Chỉ dùng trong test."""
    thread = _THREADS.get(job_id)
    if thread:
        thread.join(timeout)


def summary(job: dict | None) -> dict:
    if not job:
        return {}
    per = job.get("per_account") or {}
    states = [value.get("state") for value in per.values()]
    total = len([s for s in states if s != "skipped"])
    finished = len([s for s in states if s in ("ok", "error", "timeout", "cancelled")])
    failed = [
        {"advertiser_id": adv, "name": value.get("name"), "state": value.get("state"), "error": value.get("error")}
        for adv, value in per.items()
        if value.get("state") in ("error", "timeout")
    ]
    return {
        "job_id": job["job_id"],
        "state": job.get("state"),
        "level": job.get("level"),
        "total": total,
        "done": finished,
        "ok": states.count("ok"),
        "failed": failed,
        "skipped": states.count("skipped"),
        "running": job.get("state") == "running",
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
    }


def refresh_status(store, api, advertiser_ids: list[str] | None = None) -> dict:
    """QL-32: đọc lại trạng thái từ /advertiser/info/ theo lô 100. Chỉ đọc.

    Lô lỗi: giữ trạng thái cũ, đánh dấu «cũ» để UI cảnh báo. Không ghi đè bằng chuỗi rỗng.
    """
    from bulkedit import _utc_now
    from redact import redact
    from tiktok_api import TikTokError

    ids = [str(item) for item in (advertiser_ids or [row["advertiser_id"] for row in store.list_accounts()])]
    updated = 0
    failed = 0
    errors: list[str] = []
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        try:
            payload = api.advertiser_info(chunk) or {}
            rows = payload.get("list") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise TikTokError("TikTok không trả danh sách tài khoản.")
        except TikTokError as exc:
            message = redact(str(exc)) or "Không đọc được trạng thái."
            store.mark_account_status_error(chunk, message)
            failed += len(chunk)
            errors.append(message)
            continue
        found = {}
        for row in rows:
            if isinstance(row, dict) and row.get("advertiser_id") and row.get("status"):
                found[str(row["advertiser_id"])] = str(row["status"])
        missing = [adv for adv in chunk if adv not in found]
        if found:
            updated += store.update_account_status(found, _utc_now())
        if missing:
            store.mark_account_status_error(missing, "TikTok không trả trạng thái cho tài khoản này.")
            failed += len(missing)
    return {"updated": updated, "failed": failed, "errors": errors}
