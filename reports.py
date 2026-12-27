"""QL-29: bảng chỉ số 3 cấp (Chiến dịch / Nhóm QC / Quảng cáo) + chọn cột + khoảng ngày + xuất CSV/XLSX.

Chỉ đọc (GET /report/integrated/get/, v1.3 BASIC AUCTION). Không đụng Guard / tiền.
- Tài khoản gom lô 5 (giới hạn v1.3), đọc song song 3 lô qua bộ giới hạn chung của app (tiktok_api).
- Lô nhiều TK bị từ chối tham số (40002) thì đọc lại từng TK (adapter cho khác biệt v1.3/v2.0).
- Ngày tính theo múi giờ của từng tài khoản (TikTok tự áp khi multi_adv_report_in_utc_time = false).
- Tổng theo TỪNG tiền tệ, không cộng chéo. «-» từ TikTok là N/A, không phải 0.
- Báo cáo API (đồng bộ) có thể lệch nhẹ so với file tải ở Ads Manager (bất đồng bộ) — ghi rõ trên UI.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from xml.sax.saxutils import escape

from redact import redact

VN = timezone(timedelta(hours=7))
API_VERSION = "v1.3"
BATCH = 5
PARALLEL = 3
MAX_DAYS = 365
TTL_TODAY = 15 * 60
TTL_PAST = 24 * 3600
ROW_LIMIT = 20000

LEVELS = {
    "campaign": {"data_level": "AUCTION_CAMPAIGN", "dimension": "campaign_id", "label": "Chiến dịch", "name": "campaign_name"},
    "adgroup": {"data_level": "AUCTION_ADGROUP", "dimension": "adgroup_id", "label": "Nhóm QC", "name": "adgroup_name"},
    "ad": {"data_level": "AUCTION_AD", "dimension": "ad_id", "label": "Quảng cáo", "name": "ad_name"},
}

# code → (nhãn VN, kiểu, có phải tiền không, cộng dồn được không)
METRICS = {
    "spend": ("Chi tiêu", "money", True, True),
    "impressions": ("Hiển thị", "int", False, True),
    "clicks": ("Lượt nhấp", "int", False, True),
    "ctr": ("CTR (%)", "pct", False, False),
    "cpc": ("CPC", "money", True, False),
    "cpm": ("CPM", "money", True, False),
    "conversion": ("Chuyển đổi", "int", False, True),
    "cost_per_conversion": ("Chi phí/chuyển đổi", "money", True, False),
    "conversion_rate": ("Tỷ lệ chuyển đổi (%)", "pct", False, False),
    "reach": ("Tiếp cận", "int", False, False),
    "frequency": ("Tần suất", "ratio", False, False),
    "complete_payment_roas": ("ROAS (thanh toán)", "ratio", False, False),
    "video_play_actions": ("Lượt phát video", "int", False, True),
    "video_watched_2s": ("Xem video 2s", "int", False, True),
    "video_watched_6s": ("Xem video 6s", "int", False, True),
}
# Cột từ máy chủ tracking (tracking.py). Để riêng vì TikTok không nhận các mã này làm metric.
TRACK_METRICS = {
    "t_clicks": ("Click tracking", "int", False, True),
    "t_orders": ("Đơn", "int", False, True),
    "t_approved": ("Đơn duyệt", "int", False, True),
    "t_payout": ("Hoa hồng", "money", True, True),
    "t_profit": ("Lãi/lỗ", "money", True, True),
    "t_roi": ("ROI (%)", "pct", False, False),
}
ALL_METRICS = {**METRICS, **TRACK_METRICS}
DEFAULT_COLUMNS = [
    "spend", "impressions", "clicks", "ctr", "cpc", "cpm", "conversion", "cost_per_conversion",
    "conversion_rate", "reach", "frequency", "complete_payment_roas", "video_watched_2s", "video_watched_6s",
]
PRESETS = {
    "today": "Hôm nay",
    "yesterday": "Hôm qua",
    "7d": "7 ngày qua",
    "30d": "30 ngày qua",
    "this_month": "Tháng này",
    "custom": "Tùy chọn",
}


class ReportError(Exception):
    pass


# ---------------- ngày ----------------

def today_vn() -> date:
    return datetime.now(VN).date()


def resolve_range(preset: str, start: str = "", end: str = "", today: date | None = None) -> tuple[str, str, str]:
    """Trả (start, end, preset). Lỗi thì ReportError với câu tiếng Việt."""
    today = today or today_vn()
    preset = preset if preset in PRESETS else "7d"
    if preset == "today":
        a = b = today
    elif preset == "yesterday":
        a = b = today - timedelta(days=1)
    elif preset == "7d":
        a, b = today - timedelta(days=7), today - timedelta(days=1)
    elif preset == "30d":
        a, b = today - timedelta(days=30), today - timedelta(days=1)
    elif preset == "this_month":
        a, b = today.replace(day=1), today
    else:
        try:
            a, b = date.fromisoformat(str(start or "")), date.fromisoformat(str(end or ""))
        except ValueError:
            raise ReportError("Ngày không hợp lệ. Dùng dạng năm-tháng-ngày.")
    if b < a:
        raise ReportError("Ngày kết thúc phải sau ngày bắt đầu.")
    if b > today + timedelta(days=1):
        raise ReportError("Không chọn ngày trong tương lai.")
    if (b - a).days + 1 > MAX_DAYS:
        raise ReportError(f"Khoảng ngày tối đa {MAX_DAYS} ngày.")
    return a.isoformat(), b.isoformat(), preset


# ---------------- cột ----------------

def clean_columns(values) -> list[str]:
    picked = [str(item) for item in (values or []) if str(item) in METRICS]
    seen = []
    for item in picked:
        if item not in seen:
            seen.append(item)
    return seen or list(DEFAULT_COLUMNS)


def load_columns(store, email: str, level: str) -> list[str]:
    raw = store.get_pref(email, f"report_columns:{level}", "")
    try:
        return clean_columns(json.loads(raw)) if raw else list(DEFAULT_COLUMNS)
    except ValueError:
        return list(DEFAULT_COLUMNS)


def save_columns(store, email: str, level: str, columns) -> list[str]:
    cleaned = clean_columns(columns)
    store.set_pref(email, f"report_columns:{level}", json.dumps(cleaned))
    return cleaned


# ---------------- giá trị ----------------

def to_number(value):
    """«-», rỗng, chữ → None (N/A). Số → float."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text in ("", "-", "--", "N/A", "null"):
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def fmt_value(code: str, value, currency: str = "") -> str:
    if value is None:
        return "—"
    kind = ALL_METRICS.get(code, ("", "ratio", False, False))[1]
    if kind == "int":
        return f"{int(round(value)):,}".replace(",", ".")
    if kind == "money":
        if str(currency).upper() == "VND":
            return f"{int(round(value)):,}".replace(",", ".")
        return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if kind == "pct":
        return f"{value:.2f}".replace(".", ",") + "%"
    return f"{value:.2f}".replace(".", ",")


# ---------------- gọi API ----------------

def _metric_list(level: str, columns: list[str]) -> list[str]:
    names = [LEVELS[level]["name"]]
    if level in ("adgroup", "ad"):
        names.append("campaign_name")
    if level == "ad":
        names.append("adgroup_name")
    return names + [code for code in columns if code in METRICS]


def _fetch_batch(api, ids: list[str], level: str, start: str, end: str, metrics: list[str]) -> tuple[list[dict], list[dict]]:
    """Đọc mọi trang cho một lô. Trả (rows, errors)."""
    from tiktok_api import TikTokError

    info = LEVELS[level]
    rows: list[dict] = []
    page = 1
    while True:
        data = api.report_page(
            advertiser_ids=ids,
            data_level=info["data_level"],
            dimensions=[info["dimension"]],
            metrics=metrics,
            start_date=start,
            end_date=end,
            page=page,
            page_size=1000,
        )
        if not isinstance(data, dict):
            raise TikTokError("TikTok trả báo cáo không đúng định dạng.")
        for item in data.get("list") or []:
            dims = item.get("dimensions") or {}
            met = dict(item.get("metrics") or {})
            if len(ids) == 1 and not met.get("advertiser_id"):
                met["advertiser_id"] = ids[0]
            rows.append({"object_id": str(dims.get(info["dimension"]) or ""), "metrics": met})
        pinfo = data.get("page_info") or {}
        try:
            total = int(pinfo.get("total_page") or 1)
        except (TypeError, ValueError):
            total = 1
        if page >= total or page >= 50 or len(rows) >= ROW_LIMIT:
            break
        page += 1
    return rows, []


def _fetch_group(api, ids: list[str], level: str, start: str, end: str, metrics: list[str]) -> tuple[list[dict], list[dict]]:
    from tiktok_api import TikTokError

    try:
        return _fetch_batch(api, ids, level, start, end, metrics)
    except TikTokError as exc:
        if len(ids) > 1 and str(exc.code) in ("40002", "40001"):
            rows, errors = [], []
            for adv in ids:
                try:
                    got, _ = _fetch_batch(api, [adv], level, start, end, metrics)
                    rows.extend(got)
                except TikTokError as one:
                    errors.append({"advertiser_id": adv, "error": redact(str(one)) or "Không đọc được báo cáo."})
            return rows, errors
        return [], [{"advertiser_id": adv, "error": redact(str(exc)) or "Không đọc được báo cáo."} for adv in ids]


def _cache_key(level, ids, start, end, metrics) -> str:
    raw = json.dumps([API_VERSION, level, sorted(ids), start, end, sorted(metrics)], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def fetch(store, api, accounts: list[dict], level: str, start: str, end: str, columns: list[str], *, refresh: bool = False) -> dict:
    """Đọc báo cáo cho danh sách TK. Trả {rows, errors, fetched_at, cached}."""
    if level not in LEVELS:
        raise ReportError("Cấp báo cáo không hợp lệ.")
    metrics = _metric_list(level, columns)
    by_id = {str(row["advertiser_id"]): row for row in accounts}
    ids = sorted(by_id)
    key = _cache_key(level, ids, start, end, metrics)
    if not refresh:
        hit = store.get_report_cache(key)
        if hit:
            payload = hit["payload"]
            payload["cached"] = True
            payload["fetched_at"] = hit["fetched_at"]
            return payload
    groups = [ids[i:i + BATCH] for i in range(0, len(ids), BATCH)]
    raw_rows: list[dict] = []
    errors: list[dict] = []
    if groups:
        with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="adflow-report") as pool:
            for got, errs in pool.map(lambda group: _fetch_group(api, group, level, start, end, metrics), groups):
                raw_rows.extend(got)
                errors.extend(errs)
    names = _cache_names(store, level)
    rows = []
    for item in raw_rows:
        met = item["metrics"]
        adv = str(met.get("advertiser_id") or "")
        account = by_id.get(adv) or {}
        currency = str(met.get("currency") or account.get("currency") or "")
        info = LEVELS[level]
        row = {
            "object_id": item["object_id"],
            "name": met.get(info["name"]) or names.get((adv, item["object_id"]), {}).get("name") or item["object_id"],
            "campaign_name": met.get("campaign_name") or names.get((adv, item["object_id"]), {}).get("campaign_name") or "",
            "adgroup_name": met.get("adgroup_name") or "",
            "advertiser_id": adv,
            "advertiser_name": account.get("name") or adv,
            "currency": currency,
            "values": {code: to_number(met.get(code)) for code in columns},
        }
        rows.append(row)
    for err in errors:
        account = by_id.get(err["advertiser_id"]) or {}
        err["name"] = account.get("name") or err["advertiser_id"]
    payload = {
        "rows": rows,
        "errors": errors,
        "truncated": len(rows) >= ROW_LIMIT,
        "start": start,
        "end": end,
        "level": level,
        "columns": columns,
    }
    ttl = TTL_TODAY if end >= today_vn().isoformat() else TTL_PAST
    fetched = store.put_report_cache(key, payload, ttl) if not errors else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    payload["cached"] = False
    payload["fetched_at"] = fetched
    return payload


def _cache_names(store, level: str) -> dict:
    if level not in ("campaign", "adgroup"):
        return {}
    found = {}
    for row in store.list_campaign_cache(level):
        try:
            raw = json.loads(row.get("raw_json") or "{}")
        except ValueError:
            raw = {}
        found[(str(row["advertiser_id"]), str(row["object_id"]))] = {"name": row.get("name") or "", "campaign_name": raw.get("campaign_name") or ""}
    return found


# ---------------- lọc + tổng ----------------

def filter_rows(rows: list[dict], q: str = "") -> list[dict]:
    query = (q or "").strip().casefold()
    if not query:
        return rows
    return [row for row in rows if query in f"{row['name']} {row['object_id']} {row.get('campaign_name') or ''}".casefold()]


def totals_by_currency(rows: list[dict], columns: list[str]) -> list[dict]:
    """Một dòng tổng cho mỗi tiền tệ. Chỉ số không cộng được thì tính lại từ tổng, còn lại để trống."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["currency"] or "?", []).append(row)
    out = []
    for currency in sorted(groups):
        items = groups[currency]
        sums: dict[str, float | None] = {}
        for code in ("spend", "impressions", "clicks", "conversion", "video_play_actions", "video_watched_2s", "video_watched_6s", "t_clicks", "t_orders", "t_approved", "t_payout", "t_profit"):
            vals = [r["values"].get(code) for r in items if r["values"].get(code) is not None]
            sums[code] = sum(vals) if vals else None
        values = {}
        for code in columns:
            if ALL_METRICS[code][3]:
                values[code] = sums.get(code)
            elif code == "ctr" and sums.get("clicks") is not None and sums.get("impressions"):
                values[code] = sums["clicks"] / sums["impressions"] * 100
            elif code == "cpc" and sums.get("spend") is not None and sums.get("clicks"):
                values[code] = sums["spend"] / sums["clicks"]
            elif code == "cpm" and sums.get("spend") is not None and sums.get("impressions"):
                values[code] = sums["spend"] / sums["impressions"] * 1000
            elif code == "cost_per_conversion" and sums.get("spend") is not None and sums.get("conversion"):
                values[code] = sums["spend"] / sums["conversion"]
            elif code == "conversion_rate" and sums.get("conversion") is not None and sums.get("clicks"):
                values[code] = sums["conversion"] / sums["clicks"] * 100
            elif code == "t_roi":
                # Chỉ lấy chi tiêu của các dòng có lãi/lỗ, không tính chiến dịch chưa gắn tracking.
                cost = sum(r["values"]["spend"] for r in items if r["values"].get("t_profit") is not None)
                values[code] = sums["t_profit"] / cost * 100 if cost else None
            else:
                values[code] = None  # reach/tần suất/ROAS không cộng được
        out.append({"currency": currency, "count": len(items), "values": values})
    return out


# ---------------- xuất ----------------

def table(rows: list[dict], columns: list[str], level: str) -> tuple[list[str], list[list]]:
    head = ["Tài khoản QC", "ID tài khoản", "Tiền tệ", LEVELS[level]["label"], "ID"]
    if level in ("adgroup", "ad"):
        head.append("Chiến dịch")
    head += [ALL_METRICS[code][0] for code in columns]
    body = []
    for row in rows:
        line = [row["advertiser_name"], row["advertiser_id"], row["currency"], row["name"], row["object_id"]]
        if level in ("adgroup", "ad"):
            line.append(row.get("campaign_name") or "")
        line += [row["values"].get(code) for code in columns]
        body.append(line)
    return head, body


def to_csv(rows: list[dict], columns: list[str], level: str, cell) -> bytes:
    import csv

    head, body = table(rows, columns, level)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([cell(item) for item in head])
    for line in body:
        # Số giữ nguyên: cell() thêm dấu nháy vào số âm (lãi/lỗ) và Excel sẽ coi là chữ.
        writer.writerow([value if isinstance(value, float) else cell("" if value is None else value) for value in line])
    return buffer.getvalue().encode("utf-8-sig")


def _col_name(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def to_xlsx(rows: list[dict], columns: list[str], level: str, sheet_title: str = "Bao cao") -> bytes:
    """XLSX tối giản bằng thư viện chuẩn (zip + XML). Chữ là inline string nên công thức không chạy."""
    head, body = table(rows, columns, level)
    lines = []
    for r_index, line in enumerate([head] + body, start=1):
        cells = []
        for c_index, value in enumerate(line):
            ref = f"{_col_name(c_index)}{r_index}"
            if isinstance(value, (int, float)) and not isinstance(value, bool) and r_index > 1:
                cells.append(f'<c r="{ref}"><v>{value!r}</v></c>')
            elif value is None or value == "":
                continue
            else:
                text = escape(str(value)).replace('"', "&quot;")
                style = ' s="1"' if r_index == 1 else ""
                cells.append(f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{text}</t></is></c>')
        lines.append(f'<row r="{r_index}">{"".join(cells)}</row>')
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f'<sheetData>{"".join(lines)}</sheetData></worksheet>'
    )
    title = escape(sheet_title[:31]) or "Bao cao"
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{title}" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'
        ),
        "xl/styles.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
            '<cellXfs count="2"><xf fontId="0"/><xf fontId="1" applyFont="1"/></cellXfs>'
            '</styleSheet>'
        ),
        "xl/worksheets/sheet1.xml": sheet,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()
