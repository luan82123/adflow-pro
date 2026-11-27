# AdFlow — bộ template Jinja thiết kế lại (drop-in)

Giao diện mới cho app AdFlow (Flask + Jinja). **Chỉ đổi markup/CSS**: mọi endpoint `url_for`, form action, tên field, hidden input,
id/class JS dùng, biến Jinja và filter backend cần đều giữ nguyên. Không cần sửa `app.py` cho 12 màn hiện có.

Stack: Tailwind đã kèm tại `static/js/tailwind.js` + `static/css/design-tokens.css` (class `af-*`). Bỏ Bootstrap CSS/JS.
Màu chính `#FE2C55`, nền `#F3F4F6`, UI tiếng Việt, bố cục kiểu TikTok Ads Manager (TopBar + SideNav trái).

## 1. Cách cắm vào app
```
cp -r jinja/templates/*  <app>/templates/
mkdir -p <app>/static/css && cp jinja/static/css/design-tokens.css <app>/static/css/
```
* App gốc tạo `Flask(__name__, template_folder=resource_path('templates'))` và không khai báo `static_folder`, nên Flask phục vụ
  `/static/<path>` từ thư mục `static/` cạnh module `app` (trong exe là `_MEIPASS/static`). Khi build PyInstaller chỉ cần đóng gói
  thêm `static/` (vd. `--add-data "static;static"`). Không phải sửa code; nếu muốn chắc chắn có thể thêm
  `static_folder=resource_path('static')` (tuỳ chọn).
* Cần Internet để tải Tailwind CDN (app vốn đã cần mạng để gọi TikTok). Muốn offline: build Tailwind CLI ra `static/css/app.css`
  `base.html` đã nạp `/static/js/tailwind.js`. Không dùng CDN.
* File mới chỉ dùng nội bộ: `_macros.html` (macro `has_ep`, `adv_status`), `_assets_tabs.html` (tab Người dùng/Pixel).

## 2. Kiểm tra
```
cd jinja && python3 -m venv .venv && .venv/bin/pip install flask playwright && .venv/bin/python -m playwright install chromium
.venv/bin/python render_check.py            # render 47 case × 2 app (có / không có route mới) — 94 lần, 0 lỗi
.venv/bin/python render_check.py --screens  # + chụp screens/*.png 1280px + Playwright JS checks (mục 6.6)
python3 compat_check.py                     # so với template gốc: thiếu name/id/url_for/confirm/hook nào -> exit 1
```
`screens/html/*.html` = HTML đã render của từng case.

## 3. Endpoint
**Đang có trong app.py (giữ nguyên, template dùng):** `index`, `settings`, `login`, `quit_app`, `refresh`, `refresh_all`, `rename`,
`delete`, `export_csv`, `templates_list`, `template_edit`, `template_duplicate`, `template_delete`, `bulk_prepare`, `bulk_start`,
`jobs_list`, `job_view`, `job_api`, `job_retry`, `job_run_real`, `job_export`, `static`.
(Có trong app nhưng không template nào gọi: `callback`, `manual_code` — form POST về chính nó, `ping`, `api_advertisers`.)

**Route mới cho các trang mới (chưa có backend):**

| Method | URL | endpoint | Template / form fields |
|---|---|---|---|
| GET | `/assets/users` | `assets_users` | `assets_users.html` — context: `bcs`, `advertisers`, `invites`, (`roles`, `plan_locked`) |
| POST | `/assets/users/invite` | `assets_users_invite` | `bc_id`, `email`, `role`, `ids` (nhiều advertiser_id), `action` = `dry_run`\|`run` |
| GET | `/assets/pixels` | `assets_pixels` | `assets_pixels.html` — context: `bcs`, `advertisers`, `bc_pixels`, `pixel_links`, (`plan_locked`) |
| POST | `/assets/pixels/share` | `assets_pixels_share` | `bc_id`, `pixel_id`, `ids`, `action` = `dry_run`\|`run` |
| POST | `/assets/pixels/unlink` | `assets_pixels_unlink` | `advertiser_id`, `pixel_id` |
| GET | `/license` | `license_page` | `license.html` — context: `license` {status, plan, key_masked, expires_at, seats_used, seats, machine_id}, (`plans`, `features`) |
| POST | `/license/activate` | `license_activate` | `license_key` |

Kiểu dữ liệu chi tiết nằm trong comment đầu mỗi template (`TODO(backend)`). Mọi biến đều optional — thiếu thì trang vẫn render (bảng rỗng).
TikTok API gợi ý: mời user → `/bc/asset/assign/` (asset_type ADVERTISER, advertiser_role ADMIN/OPERATOR/ANALYST);
pixel → `/bc/pixel/link/update/` hoặc `/bc/asset/assign/` asset_type PIXEL (cần dev xác nhận theo docs v1.3).

**Cơ chế guard (không cần sửa backend):** `base.html` / các trang mới gọi macro `ui.has_ep('<endpoint>')`. Macro dùng
`has_endpoint(name)` nếu context có (tuỳ chọn, thêm bằng context_processor), nếu không thì đọc `request.url_rule.map.iter_rules()`.
Endpoint chưa có → menu hiện “Sắp có” (không link), form `action="#"` và nút gửi `disabled` + cảnh báo vàng.
Lưu ý: trên trang lỗi 404 (`request.url_rule` = None) menu Tài sản/Gói hiện “Sắp có”.

**Khoá menu theo gói (`locked_features`, mọi trang qua `base.html`):** tuỳ chọn, iterable các nav key bị khoá theo gói bản quyền:
`accounts` | `templates` | `jobs` | `assets` | `settings` (chấp nhận cả tên endpoint `index`, `templates_list`, `jobs_list`, `assets_users`). Mặc định rỗng.
Mục bị khoá: chữ/icon mờ (class `is-locked`), badge 🔒 (`.af-nav-lock` trong `design-tokens.css`; ở nav thu gọn badge nằm góc icon), `title="Cần nâng cấp gói"`,
link trỏ về `url_for('license_page')` nếu route đó tồn tại, ngược lại giữ link gốc. Mục “Gói & bản quyền” không bao giờ bị khoá; mục chưa có route vẫn hiện “Sắp có” (không badge).
App gốc (`license.py` chỉ có `check_license()` đúng/sai, `app.py` không có khái niệm gói/feature) nên tên key là đề xuất; nên đưa vào bằng context_processor,
vd. `return {'locked_features': plan_locked_nav(current_plan)}`. Mỗi `<a>` trong sidenav có thêm `data-nav-key`. Menu ngang trên mobile chưa có badge.
Kiểm thử: case `index_nav_locked`, `template_edit_nav_locked` (nav thu gọn); ảnh `screens/nav_locked.png`, `screens/nav_locked_compact.png`.

**Biến tuỳ chọn khác:** `app_mode` ('MOCK'|'SANDBOX'|'LIVE') → badge ở TopBar và bật segmented “Chế độ chạy” ở Cài đặt (cần thêm POST
endpoint, vd. `settings_mode`, field `app_mode` — hiện control disabled + “Sắp có”). `app_id`, `redirect_uri` truyền vào `settings.html` → hiện ô read-only.

## 4. Tóm tắt thay đổi từng template
| Template | Thay đổi | Giữ nguyên (đã kiểm bằng compat_check) |
|---|---|---|
| `base.html` | Bootstrap → Tailwind + tokens. TopBar (logo, badge `app_mode` tuỳ chọn, nút Thoát), SideNav trái (Tài khoản QC, Mẫu chiến dịch, Lịch sử chạy, Tài sản BC*, Gói & bản quyền*, Cài đặt; *guard theo endpoint), menu ngang trên mobile. Flash = `af-alert-*`, nút đóng bằng JS thuần (thay `data-bs-dismiss`). Thêm block `main_class`, `body_class`, `head`. | blocks `title/content/scripts`, `quit_app` + confirm, active theo `request.endpoint`, `get_flashed_messages(with_categories=true)` |
| `index.html` | Header + 4 KPI, card Kết nối BC, bảng kết nối, chip BC, toolbar lọc + thanh hành động chọn nhiều, bảng TKQC sticky header, highlight dòng đã chọn. Filter nghe thêm `change`. | `login` GET + `label`; `rename/refresh/delete/refresh_all` + confirm; ids `q f-bc f-status f-cur cnt-visible cnt-sel chk-all export-form bulk-form btn-export`; class `row-chk sel-form`; `data-bc/status/cur/text`; hidden `ids` qua JS; `template_id`; logic badge trạng thái |
| `templates_list.html` | Bảng `af-table`, badge chế độ/trạng thái, empty state. | `B.merged_template`, `B.CURRENCIES`, duplicate/delete + confirm |
| `template_edit.html` | (Xem thêm mục 6: bộ chọn mục tiêu 3 cột, field theo mục tiêu, khối Pixel.) Wizard kiểu Ads Manager: cột bước trái (1 Chiến dịch / 2 Nhóm QC / 3 Quảng cáo + mục con, scroll-spy), form giữa chia section, Tóm tắt sticky phải (cập nhật live bằng JS), footer sticky “Quay lại / Lưu mẫu”, SideNav thu gọn icon. `mode`, `objective`, `budget_level`, `placement`, `product_source`, `pixel_mode` là radio-card; 4 field đầu đổi từ `<select>` sang radio-card **cùng name/value**; tuổi + ngày dayparting thành pill checkbox. Cảnh báo dòng nội dung >100 ký tự (client). | **1 form POST multipart duy nhất**, toàn bộ field: `name mode objective status campaign_name adgroup_name ad_name budget_level budget_type bid_type budget_<CUR> bid_<CUR> placement locations age_groups gender languages smart_targeting schedule_type start_time end_time dayparting_enabled daypart_from daypart_to daypart_days optimization_event pixel_match identity_mode dark_post custom_display_name new_avatar keep_videos new_videos new_cover remove_cover ad_texts cta cta_language landing_url utm`; legacy banner; `errors` |
| `bulk_mapping.html` | Breadcrumb 3 bước, badge đếm sẵn sàng/bị chặn, dòng bị chặn tô vàng (`is-blocked`), checkbox “chọn tất cả”, đếm số TK sẽ chạy, footer sticky. | `bulk_start`, hidden `template_id`/`adv`, `include_<id>`, `pixel_<id>` (.pixel-sel, data-adv, data-events), `event_<id>` (id, data-selected), `identity_<id>` (value `type|id|bc|push`), `concurrency`, `action=dry_run|run` + confirm; JS pixel→event giữ nguyên |
| `jobs_list.html` | Badge loại/trạng thái, thanh tiến độ ok/lỗi, link CSV + Xem mỗi dòng (dùng `job_export` có sẵn). | cột, `job_view` link |
| `job_view.html` | Card tiến độ (thanh màu theo summary + text x/y), badge trạng thái động, bảng gọn. JS: map Bootstrap `text-bg-*` → `af-badge-*`. | ids `job-status summary rows btn-retry`; fetch `job_api`, poll 2s; `job_run_real` + confirm, `job_retry`, `job_export`; legacy banner |
| `settings.html` | 3 card (Kết nối TikTok, Ngân sách tối thiểu, Chế độ chạy “Sắp có”) + cột Dữ liệu/Hỗ trợ. Bỏ `<details>` “Nâng cao” → hiện luôn. | form POST `min_<lvl>_<CUR>`, `ready`, `data_dir`, `minimums` |
| `manual_code.html` | Card hỗ trợ. | form POST về chính nó, `redirect_text`, `label` |
| `auth_error.html` | Card lỗi có icon, details kỹ thuật. | `title message seller detail app_id redirect_uri`, links `login`/`index` |
| `bye.html` | Card căn giữa. | text |
| `_legacy_banner.html` | `af-alert-warning` + icon. | `B.LEGACY_DEADLINE`, nội dung |
| **Mới** `assets_users.html`, `assets_pixels.html`, `license.html` | Theo mockup E/F, extends base, guard endpoint, TODO context (mục 3). | — |
| **Mới** `_macros.html`, `_assets_tabs.html` | helper | — |

`design-tokens.css` = bản gốc ở `/workspace/adflow-pro-ux/design-tokens.css` + phần nối thêm “Jinja drop-in additions”
(shell/sidenav, alert, choice-card, pill, wizard grid, footer bar, nav thu gọn).

## 5. Giả định / điểm chưa chắc
* Context từng màn lấy theo `app.py` đã decompile (pycdc) + `rust/app.py`. Phần decompile lỗi (vd. `settings()` POST không thấy dòng
  `save_config`, `export_csv` vòng ghi CSV, `callback` try/finally, `storage.list_connections/list_advertisers/fetch_options_many`)
  không ảnh hưởng tên biến template; shape dữ liệu suy ra từ SQL schema + template gốc.
* `DEFAULT_TEMPLATE` ở bản pycdc bị tráo `utm`/`dark_post`; bản rust đúng (`utm` = chuỗi UTM, `dark_post` = 'ON') — render_check dùng bản rust.
* Radio-card thay select: nếu giá trị lưu không khớp option nào thì không radio nào được chọn → field không gửi → `form_to_template`
  giữ giá trị cũ (đúng logic `if k not in form: continue`). Với select cũ thì gửi option đầu tiên — khác biệt nhỏ, có lợi.
* `bulk_prepare` chỉ POST; render_check bật thêm GET riêng cho chế độ chụp màn hình.
* Pixel/identity/user API cho trang Tài sản BC chưa được nối — chỉ là UI + hợp đồng form.

## 6. Objective step (`template_edit.html`), mục tiêu kiểu Ads Manager + Pixel

> **Nguồn: bảng mục tiêu → thiết lập chính thức của cloud agent (`docs/OBJECTIVES.md`, nhận 20/11/2026).** UI giờ chạy theo **một bảng luật duy nhất**
> (`{% set default_rules %}` trong template, xuất ra `<script type="application/json" id="objective-rules">`; JS chỉ đọc bảng này).
> Backend gốc hiện chỉ chấp nhận `WEB_CONVERSIONS`/`TRAFFIC` (`builder.validate_template`), `form_to_template` chỉ đọc field cũ,
> còn `builder.py` tự suy `optimization_goal`/`billing_event` từ objective (CONVERT/OCPM hoặc CLICK/CPC) và gán cứng `promotion_type: WEBSITE`.
> Field mới dưới đây hiện bị backend bỏ qua (không lỗi). Cần mở rộng `form_to_template` + `builder` khi nối.

### 6.1 Bộ chọn mục tiêu
* Field: `objective` (radio-card, `required`), giữ đúng tên cũ.
* Context tuỳ chọn `objectives`; không truyền thì dùng danh sách mặc định trong template (`{% set default_objectives %}`):
```json
[{"key": "awareness", "label": "Nhận thức",
  "items": [{"key": "REACH", "label": "Tiếp cận", "desc": "…", "smart_plus": false, "icon": "reach"}]}]
```
`icon` (tuỳ chọn): `reach frequency traffic video community app lead web cart gmv`; không có thì dùng icon theo `key` viết thường, cuối cùng là icon mặc định.
`smart_plus` của item là tuỳ chọn: nếu thiếu, lấy `smart_plus` trong bảng luật (6.2).

| Nhóm | key | Nhãn | Smart+ |
|---|---|---|---|
| Nhận thức | `REACH` | Tiếp cận | — |
| Nhận thức | `RF_REACH` | Tiếp cận & tần suất | — |
| Cân nhắc | `TRAFFIC` | Lưu lượng truy cập | — |
| Cân nhắc | `VIDEO_VIEWS` | Lượt xem video | — |
| Cân nhắc | `ENGAGEMENT` | Tương tác cộng đồng | — |
| Cân nhắc | `APP_PROMOTION` | Quảng bá ứng dụng | ✔ |
| Cân nhắc | `LEAD_GENERATION` | Tạo khách hàng tiềm năng | ✔ |
| Chuyển đổi | `WEB_CONVERSIONS` | Chuyển đổi trên web | ✔ |
| Chuyển đổi | `PRODUCT_SALES` | Doanh số sản phẩm | — |
| Chuyển đổi | `GMV_MAX` | GMV Max | — (key chỉ dùng cho UI, xem 6.4) |

* Khi `mode=smart_plus`: mục tiêu không có Smart+ bị `disabled`, mờ đi và hiện “Không dùng với Smart+”. Nếu mục tiêu đang chọn không hợp lệ thì JS bỏ chọn và hiện thông báo vàng `#objective-msg`.
* Tóm tắt bên phải: “Mục tiêu”, “Nhóm mục tiêu”, “Tối ưu” (optimization goal), “Tính phí” (billing event). Cột bước: tên mục tiêu dưới “Chiến dịch”; các mục con ẩn/hiện theo luật.

### 6.2 Bảng luật mục tiêu → thiết lập (một nguồn duy nhất)
Có thể ghi đè bằng context `objective_rules` (cùng cấu trúc, dict theo key mục tiêu):
```
{ "<OBJECTIVE>": {
    "smart_plus": bool,
    "goals": [["<optimization_goal>", "<nhãn VI>", "<billing_event>"], …],   # phần tử đầu = mặc định
    "placements": ["tiktok" | "tiktok_pangle" | "automatic", …],             # 1 giá trị = bị khoá
    "bid_types": ["lowest" | "cost_cap"],                                     # lowest = BID_TYPE_NO_BID, cost_cap = BID_TYPE_CUSTOM
    "budget_types": ["daily" | "lifetime"],                                   # BUDGET_MODE_DAY / BUDGET_MODE_TOTAL
    "promotion_types": [["<value>", "<nhãn>"], …],                            # [] = ẩn + disable promotion_type
    "pixel": "required" | "optional" | "hidden" | {"field": "<tên field>", "map": {"<giá trị>": "required|hidden"}},
    "fields": ["sales_destination" | "app" | "lead" | "product" | "gmv" | "frequency_cap"],
    "schedule": "range",                    # tuỳ chọn: khoá schedule_type
    "required": ["end_time", "frequency_cap"],  # tuỳ chọn: thêm thuộc tính required
    "no_adgroup": true } }                  # tuỳ chọn: ẩn bước 2–3
```
Toàn cục: `no_custom_bid_goals = ["VALUE"]` → khi `optimization_goal=VALUE` thì option `cost_cap` bị tắt, nếu đang chọn thì chuyển về `lowest`, kèm gợi ý khoá.

| Mục tiêu | optimization_goal → billing_event | Vị trí | Giá thầu | Ngân sách | promotion_type | Pixel | Field thêm |
|---|---|---|---|---|---|---|---|
| `REACH` | REACH → CPM *(goal giả định)* | TikTok + Pangle (mặc định giữ TikTok; tắt Tự động) | cả hai | cả hai | — | ẩn | — |
| `RF_REACH` | REACH → CPM *(goal giả định)* | 🔒 TikTok | 🔒 cost_cap (BID_TYPE_CUSTOM) | 🔒 lifetime (TOTAL) | — | ẩn | `frequency_cap` (bắt buộc); 🔒 `schedule_type=range`, `end_time` bắt buộc; ghi chú Reservation |
| `TRAFFIC` | CLICK → CPC; TRAFFIC_LANDING_PAGE_VIEW → OCPM | TikTok / Tự động | cả hai | cả hai | WEBSITE / APP_ANDROID / APP_IOS | **tuỳ chọn** | — |
| `VIDEO_VIEWS` | ENGAGED_VIEW → CPV; ENGAGED_VIEW_FIFTEEN → CPV | 🔒 TikTok | cả hai | cả hai | — | ẩn | — |
| `ENGAGEMENT` | FOLLOWERS → OCPM; PROFILE_VIEWS → CPC | 🔒 TikTok | cả hai | cả hai | **không có** (ẩn + disabled) | ẩn | — |
| `APP_PROMOTION` | INSTALL / IN_APP_EVENT / VALUE → OCPM; CLICK → CPC *(billing giả định)* | TikTok / Tự động | cả hai (VALUE ⇒ không cost_cap) | cả hai | — | ẩn | `app_promotion_type` APP_INSTALL / APP_RETARGETING, `app_id` |
| `LEAD_GENERATION` | LEAD_GENERATION → OCPM *(giả định)* | TikTok / Tự động | cả hai | cả hai | — | **bắt buộc** khi `lead_destination=EXTERNAL_WEBSITE`, ẩn khi `INSTANT_FORM` | `lead_destination`, `lead_form_id` (chỉ INSTANT_FORM) |
| `WEB_CONVERSIONS` | CONVERT / VALUE → OCPM; CLICK → CPC | TikTok / Tự động | cả hai (VALUE ⇒ không cost_cap) | cả hai | — | **bắt buộc** | `sales_destination` WEBSITE / APP / WEB_AND_APP |
| `PRODUCT_SALES` | CONVERT / VALUE → OCPM; CLICK → CPC *(giả định)* | TikTok / Tự động | cả hai (VALUE ⇒ không cost_cap) | cả hai | WEBSITE / VIDEO_SHOPPING / LIVE_SHOPPING | **bắt buộc** khi `CATALOG`, ẩn khi `STORE` | `product_source` CATALOG / STORE, `catalog_id` (CATALOG), `store_id` (STORE) |
| `GMV_MAX` | — (không có ad group) | — | — (ẩn) | 🔒 daily | — | ẩn | `shopping_ads_type` PRODUCT / LIVE, `store_id`; **ẩn bước 2–3** |

Hành vi UI:
* `optimization_goal` là select dựng lại theo mục tiêu; `billing_event` hiện read-only (🔒) và gửi bằng `<input type=hidden name=billing_event>`.
* Khi luật chỉ cho 1 giá trị (vị trí / ngân sách / giá thầu / lịch), các lựa chọn khác bị `disabled` và hiện gợi ý vàng `🔒 Mục tiêu “…” chỉ cho phép: …` (`#placement-lock`, `#budget-lock`, `#bid-lock`, `#schedule-lock`). Đổi sang mục tiêu khác thì mở khoá. Giá trị hiện tại không hợp lệ thì tự chuyển sang giá trị đầu tiên được phép.
* Card vị trí “TikTok + Pangle” (`placement=tiktok_pangle`, **giá trị mới**) chỉ hiện với REACH; rời REACH thì quay về `tiktok`.
* Pixel: badge “Bắt buộc” (đỏ) / “Tuỳ chọn” (xám) ở tiêu đề khối; khi bắt buộc và có danh sách `bc_pixels` thì `pixel_id` có `required`.
* GMV Max: ẩn mục “Nhóm quảng cáo”/“Quảng cáo” ở cột bước + mọi section bước 2–3 (+ tên nhóm QC/QC, chiến lược giá thầu), toàn bộ input trong đó `disabled` (không submit); ngân sách khoá “Hằng ngày”; tóm tắt ghi “Không áp dụng”.
* Mọi khối ẩn ⇒ input `disabled` ⇒ không submit. Thuộc tính điều khiển: `data-rule-field`, `data-rule-field-any`, `data-hide-if="no_adgroup"`, `data-when="field=VAL …"`, `data-needs-pixel`, `data-show-for`, `data-show-pixel-mode`; control bị luật khoá mang `data-rule-disabled`, nút “Sắp có” mang `data-keep-disabled`.

### 6.3 Field mới (tên đề xuất)
| Field | Giá trị | Hiện khi |
|---|---|---|
| `optimization_goal` | theo bảng 6.2 | mọi mục tiêu trừ GMV_MAX (bản gốc **không có** field này — builder tự suy) |
| `billing_event` | CPM / CPC / OCPM / CPV (hidden, suy từ goal) | như trên |
| `promotion_type` | TRAFFIC: WEBSITE, APP_ANDROID, APP_IOS · PRODUCT_SALES: WEBSITE, VIDEO_SHOPPING, LIVE_SHOPPING | TRAFFIC, PRODUCT_SALES |
| `sales_destination` | WEBSITE / APP / WEB_AND_APP | WEB_CONVERSIONS |
| `app_promotion_type` | APP_INSTALL / APP_RETARGETING | APP_PROMOTION |
| `app_id` | select từ context `apps` [{app_id, name, platform}] hoặc input | APP_PROMOTION |
| `lead_destination` | INSTANT_FORM / EXTERNAL_WEBSITE | LEAD_GENERATION |
| `lead_form_id` | select từ `lead_forms` [{form_id, name}] + nút “Tạo biểu mẫu” (Sắp có) | LEAD_GENERATION + INSTANT_FORM |
| `product_source` | CATALOG / **STORE** (đổi từ `TIKTOK_SHOP`; giá trị cũ `TIKTOK_SHOP` đã lưu vẫn được chọn sẵn là STORE) | PRODUCT_SALES |
| `catalog_id` | select từ `catalogs` [{catalog_id, name}] hoặc input | PRODUCT_SALES + CATALOG |
| `store_id` | select từ `stores` [{store_id, name}] hoặc input. Có 2 control cùng tên (khối Product và khối GMV) nhưng chỉ 1 cái được bật tại một thời điểm | PRODUCT_SALES + STORE; GMV_MAX |
| `shopping_ads_type` | PRODUCT / LIVE | GMV_MAX |
| `frequency_cap` | số lần / người / 7 ngày, mặc định 3, `required` | RF_REACH |
| `placement` = `tiktok_pangle` | giá trị mới của field cũ | REACH |
| `pixel_mode`, `pixel_id`, `pixel_map[<adv_id>]` | xem 6.5 | khi pixel ≠ ẩn |

Bỏ: `app_optimization` (đề xuất ở vòng trước) → thay bằng `optimization_goal`. Bỏ ô `frequency_cap` cho `REACH` (bảng chính thức chỉ yêu cầu ở RF_REACH).
Field cũ dùng lại với giá trị bị khoá: `budget_type`, `bid_type`, `schedule_type`, `end_time` (required khi RF_REACH), `placement`.

### 6.4 Điểm trong bảng chưa map được lên form hiện có
* **GMV_MAX** không phải `objective_type` của `/campaign/create/` mà là API riêng `/gmv_max/campaign/create/` → backend cần nhánh riêng khi `objective=GMV_MAX` (không gọi adgroup/ad, không upload video). Giá trị `budget_level`, tiền tệ/ngân sách vẫn dùng chung; chưa có field ROAS mục tiêu / chọn sản phẩm của GMV Max (bảng không nêu).
* **REACH “TikTok + Pangle”**: form gốc chỉ có `tiktok`/`automatic` → thêm giá trị `tiktok_pangle`; `builder.py` hiện coi mọi giá trị ≠ `automatic` là `PLACEMENT_TIKTOK` → cần map `tiktok_pangle` → `["PLACEMENT_TIKTOK","PLACEMENT_PANGLE"]`. Bảng không nói Pangle là bắt buộc hay chỉ được phép, UI cho chọn TikTok hoặc TikTok + Pangle.
* **optimization_goal chưa có trong bảng** cho REACH / RF_REACH (dùng `REACH`→CPM), LEAD_GENERATION (dùng `LEAD_GENERATION`→OCPM), PRODUCT_SALES (dùng CONVERT/VALUE→OCPM, CLICK→CPC); billing của APP_PROMOTION (INSTALL/IN_APP_EVENT/VALUE→OCPM, CLICK→CPC) là giả định. Cần cloud agent xác nhận.
* **RF_REACH**: giá thầu cost cap dùng bảng `bid_<CUR>` có sẵn; mua đặt trước thật (R&F) còn cần ước tính/booking riêng — chưa có trong form.
* **sales_destination APP / WEB_AND_APP**: bảng không nói có cần `app_id` → hiện chưa hiện ô app cho WEB_CONVERSIONS.
* **Smart+ với APP_PROMOTION / LEAD_GENERATION**: backend gốc chỉ có luồng Smart+ cho WEB_CONVERSIONS (`builder.validate_template` từ chối khác) — UI cho chọn theo bảng, backend cần mở rộng.
* `landing_url` vẫn hiện với mọi mục tiêu (trừ GMV_MAX) vì backend gốc luôn kiểm tra URL; với VIDEO_VIEWS/ENGAGEMENT có hint “không bắt buộc trên TikTok”.

### 6.5 Khối “Pixel & sự kiện tối ưu”
Hiện/ẩn và Bắt buộc/Tuỳ chọn theo cột Pixel ở 6.2.
Context tuỳ chọn. **Luồng gốc không truyền TKQC đã chọn vào `template_edit`** (chỉ `bulk_mapping` có `opts`), nên backend phải truyền thêm các biến này. Nếu không truyền, khối hiện như thiết lập mặc định của mẫu kèm ghi chú “Chọn TKQC ở bước Tài khoản QC để tải pixel”:
```
accounts          = [{"id": "<advertiser_id>", "name": "…"}]
pixels_by_account = {"<advertiser_id>": [{"pixel_id": "…", "name": "…", "events": ["COMPLETE_PAYMENT", …]}]}   # [] = TKQC không có pixel
bc_pixels         = [{"pixel_id": "…", "name": "…", "events": […]}]      # pixel của BC, dùng cho chế độ single
```
(`pixel_name` cũng được chấp nhận thay cho `name`.) Giá trị đã lưu đọc từ `t.pixel_mode`, `t.pixel_id`, `t.pixel_map`.

| Field | Ý nghĩa |
|---|---|
| `pixel_mode` | `single` (một pixel cho mọi TKQC) \| `per_account` |
| `pixel_id` | single: pixel chọn từ `bc_pixels`. Nút “Chia sẻ pixel BC cho TKQC còn thiếu” là link tới `assets_pixels` nếu endpoint tồn tại, ngược lại bị tắt (Sắp có). Có hiện số TKQC đã chọn chưa có pixel này |
| `pixel_map[<adv_id>]` | per_account: một select mỗi TKQC từ `pixels_by_account`; danh sách rỗng thì hiện badge đỏ “Không có pixel” (không có field). Nút “Tự ghép theo tên” chấm điểm Jaccard theo token (đã bỏ dấu tiếng Việt), chứa nhau = 100, chọn điểm cao nhất, nếu không khớp thì lấy pixel đầu |
| `optimization_event` | **Field cũ, giữ tên.** Ban đầu là `B.OPT_EVENTS`. Khi có pixel: single dùng sự kiện của pixel đó; per_account dùng giao sự kiện của các pixel đã ghép, nếu giao rỗng thì dùng hợp + cảnh báo. Nhãn tiếng Việt: COMPLETE_PAYMENT, ADD_TO_CART, FORM/SUBMIT_FORM, INITIATE_CHECKOUT, PAGE_VIEW, CONTACT, SHOPPING (+ các key cũ ON_WEB_*); key lạ hiện nguyên văn |
| `pixel_match` | **Field cũ, giữ tên.** Mặc định của mẫu, dùng ở bước ghép |

Backend gợi ý: `pixel_map[...]` đọc bằng `{k[10:-1]: v for k, v in request.form.items() if k.startswith('pixel_map[')}`.
Tóm tắt: “Pixel” (1 pixel: tên / Riêng từng TKQC / Không cần), “Phủ pixel” (vd. `3/4 TKQC có pixel`), “Sự kiện”.

### 6.6 Kiểm thử
`render_check.py`: 45 case × 2 app = 90 render, 0 lỗi. Case template_edit: fallback (`template_edit`, `template_edit_new`), `template_edit_objectives_passed`, `template_edit_rules_passed` (context `objective_rules` ghi đè), 10 case `template_edit_obj_<KEY>` + `…_LEAD_GENERATION_website`, `…_PRODUCT_SALES_store`, `…_PRODUCT_SALES_legacy_tiktok_shop`, `…_GMV_MAX_live` (có `stores`), 3 case pixel. Assert: số goal render sẵn đúng theo bảng, JSON luật có mặt, STORE/EXTERNAL_WEBSITE/LIVE được chọn sẵn, `objective_rules` được dùng.
`--screens` chạy `run_js_checks` (Playwright click thật, 58 assert): Smart+ chỉ mở 3 mục tiêu; goal → billing (hiển thị, hidden field, tóm tắt); VALUE tắt cost_cap; từng mục tiêu: goal/promotion/placement khoá; LEAD 2 đích; PRODUCT_SALES 2 nguồn; pixel bắt buộc/tuỳ chọn/ẩn; RF_REACH khoá giá thầu/ngân sách/vị trí/lịch + `end_time`/`frequency_cap` required (form không hợp lệ khi thiếu ngày kết thúc) và mở khoá khi rời đi; GMV_MAX ẩn bước 2–3, mọi input trong đó disabled, FormData chỉ có 1 `store_id` + `shopping_ads_type`, quay lại thì bật lại; pixel single/per_account như trước.
Ảnh: `screens/objective_smart.png`, `objective_manual.png`, `objective_app_promotion.png`, `objective_rf_reach.png`, `objective_gmv_max.png`, `pixel_single.png`, `pixel_per_account.png`.
