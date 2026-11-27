# AdFlow Pro — Mục 3–8 sau RC (QL-28…QL-32), viết lại trên RC `0a75648`

Ngày 27/11/2026 (Asia/Saigon). Code nhánh sau RC cũ (c29ebc4, dd3b574, 6cd0abd, e34cae6…) **không có** trên máy bàn giao,
nên các mục này được **viết lại từ đầu** trên mã RC theo `adflow-pro-plan-ql28-32.md` và các lựa chọn user đã chốt.
Chưa qua review/QA độc lập; chưa build exe; chưa chạy Live.

Kiểm thử tự động: **853 passed / 1 skipped** (RC gốc: 665/1). Mọi test cũ vẫn xanh.

## Các mốc (git trong gói zip)

| SHA | Nội dung |
|---|---|
| `334bf30` | QL-31 + QL-32 |
| `893095b` | QL-30 + vá 2 lỗi nợ của RC |
| `c815b82` | QL-29 |
| `30055db` | QL-28 phần A (sự kiện pixel + chuyển đổi tùy chỉnh) |
| `05126ae` | QL-28 phần B (quảng cáo ảnh carousel) |

## QL-31 — «Đọc lại từ TikTok» nhanh
- Bộ giới hạn chung toàn app (`tiktok_api._AppRateLimiter`): Live **8 QPS / 500 QPM**, mock tắt. Ghi/dừng khẩn cấp đi **làn ưu tiên** (đọc luôn chừa 1 chỗ/giây và 20 chỗ/phút). Đổi bằng `ADFLOW_APP_QPS` / `ADFLOW_APP_QPM`.
- Nút «Đọc lại» = **job nền** (`readjob.py`, `POST /campaigns/refresh`), 4 luồng, hạn 45 s mỗi TK, 15 phút mỗi lượt, có **Huỷ**. Trang hỏi trạng thái job mỗi 1,5 s **chỉ khi người dùng vừa bấm đọc** (không tự làm mới dữ liệu).
- Chỉ đọc TK trong bộ lọc đang xem. **Mặc định bỏ qua TK Die / Chờ duyệt** (ô «Đọc cả TK không hoạt động»); «Chưa rõ» và «Hạn chế» vẫn đọc.
- Đọc gọn bằng `fields` (`LIST_FIELDS`). **TikTok từ chối `fields` (40002) thì tự quay về đọc đủ cột** tới khi tắt app. Đọc trước khi ghi (`_drift`) vẫn đủ cột như cũ.
- TK lỗi giữ bản lưu cũ; liệt kê **mọi** TK lỗi kèm giờ bản lưu. Giờ đọc riêng từng TK (`account_sync_meta`). TK đã đọc thành công mà rỗng thì không đọc lại mỗi lần mở trang.
- Trần 1.000 dòng/trang có **phân trang** thật (RC chỉ có câu chữ, không có trần).
- `GET /campaigns?refresh=1` cũ vẫn chạy (đọc song song trong request) để không vỡ link/no-JS.

## QL-32 — Lọc trạng thái TK
- `accstatus.py`: Hoạt động / Hạn chế / Die / Chờ duyệt / Chưa rõ theo enum `/advertiser/info/`. Rỗng/lạ = «Chưa rõ».
- Chip lọc + đếm trên Quản lý chiến dịch; dòng «Trạng thái theo lần đọc lúc …»; nút **Cập nhật trạng thái TK** (`POST /accounts/status-refresh`, chỉ `advertiser/info`, lô 100).
- Lô lỗi: **giữ trạng thái cũ**, đánh dấu «cũ», không ghi đè bằng chuỗi rỗng. Đồng bộ danh mục cũng ghi giờ kiểm trạng thái.
- Luật cũ giữ nguyên: không bật chiến dịch trên TK không hoạt động.

## QL-30 — Nhập USD, tự quy đổi (đụng tiền)
- Cài đặt → **Tỷ giá quy đổi** (chỉ quản trị viên): `1 USD = x VND / GBP / EUR`, mỗi lần lưu là **bản mới** (lịch sử + audit), không lấy tỷ giá online. Ngoài khoảng hợp lý (VND 10.000–50.000; GBP/EUR 0,5–1,5) phải tích xác nhận lần 2.
- **Làm tròn XUỐNG** (VND 1 đồng, USD/GBP/EUR 0,01). Tỷ giá >7 ngày: cảnh báo; >30 ngày hoặc chưa có: **không quy đổi**.
- Mẫu: «Cách nhập ngân sách» = Theo từng tiền tệ (mặc định) / Nhập theo USD. **Server tự quy đổi** khi lưu, ghi cứng số theo tiền tệ vào `budgets` + `budget_source`. Guard, tối thiểu, xem trước thấy số theo tiền tệ như cũ.
- **Đổi tỷ giá không đổi tiền âm thầm**: lưu lại mẫu cùng số USD thì giữ số cũ, có banner + ô «Quy đổi lại khi lưu».
- Quản lý chiến dịch → Sửa ngân sách → **Đặt theo USD** cho nhiều tiền tệ cùng lúc. Số quy đổi **đóng băng trong bản xem trước** (digest); tỷ giá đổi giữa xem trước và gửi vẫn gửi đúng số đã xem (có test). Xác nhận lần 2 vẫn theo từng tiền tệ thật.
- Đọc số: chỉ số VND nhận dấu chấm hàng nghìn («25.400»); USD/GBP/EUR coi dấu chấm là thập phân như `parse_amount` và hộp nhập phía trình duyệt («99.999» = 99,999). Lỗi lệch này do test bất biến bắt được khi viết.

## Vá 2 lỗi nợ của RC (user chốt vá ở bản kế)
- **Tiền mức Thấp**: `builder.merge` chỉ nhận ngân sách override hữu hạn > 0; 0 / âm / NaN / inf / chữ → `_errors`, runner dừng trước POST.
- **CSV công thức (Trung bình)**: `csv_cell` bỏ qua mọi khoảng trắng Unicode, ký tự điều khiển, ký tự vô hình (NBSP, zero-width, BOM…) và xét cả `＝＋－＠` toàn-độ-rộng, `|`.

## QL-29 — Báo cáo
- Trang **Báo cáo** (menu mới, quyền `reports` cho gói pro/agency/ai; basic không có). 3 tab Chiến dịch / Nhóm QC / Quảng cáo; khoảng ngày (Hôm nay, Hôm qua, 7 ngày, 30 ngày, Tháng này, Tùy chọn ≤365 ngày); lọc TK, BC, trạng thái TK, tìm.
- `reports.py`: `/report/integrated/get/` v1.3 BASIC AUCTION, **lô 5 TK**, 3 lô song song qua bộ giới hạn chung; lô bị từ chối thì đọc lại từng TK; TK lỗi được liệt kê, không che TK khác. Cache 15 phút (có hôm nay) / 24 giờ (ngày cũ); lỗi thì không cache. Chỉ đọc khi bấm «Đọc báo cáo» / «Đọc lại».
- **Tổng theo từng tiền tệ**, không cộng chéo; CTR/CPC/CPM/CPA/CVR tính lại từ tổng; Tiếp cận/Tần suất/ROAS để trống. «-» của TikTok = N/A.
- Chọn cột lưu theo người dùng + cấp. Xuất **CSV** (BOM, `csv_cell`) và **XLSX** (writer thư viện chuẩn, không thêm phụ thuộc; chữ là inline string nên không chạy công thức).
- **Sửa lỗi Live của monitor**: `report_integrated` giờ gửi `start_date`/`end_date` (RC thiếu, TikTok bắt buộc). Mock kiểm đủ tham số báo cáo.

## QL-28 A — Sự kiện tối ưu theo pixel
- Chọn **một pixel chung** → bảng sự kiện dưới ô «Sự kiện tối ưu hóa»: 2 tab **Sự kiện tiêu chuẩn / Chuyển đổi tùy chỉnh**, chip trạng thái, tìm, **Làm mới** (bỏ cache 2 giờ). Dòng không hợp mục tiêu bị mờ kèm lý do. Lỗi API thì dùng danh sách tĩnh cũ.
- Trạng thái sự kiện tiêu chuẩn suy từ `/pixel/event/stats/` (7 ngày >0 = Đang hoạt động; 30 ngày >0 = Không có hoạt động gần đây; còn lại = Đang chờ). **Ads Manager dùng 90 ngày**, API chỉ 30 ngày → có thể lệch; UI có ghi chú.
- Chuyển đổi tùy chỉnh (`/custom_conversion/list/`): **chỉ chế độ một pixel** (user chốt v1), chỉ goal CONVERT, sự kiện tối ưu khóa theo sự kiện gốc. **Kiểm lại bằng lần đọc mới ngay trước khi tạo**; CC hết hoạt động / sai sự kiện / không đọc được → không POST.
- `pixel_list` đọc **mọi trang** (RC chỉ trang 1; TK >20 pixel bị mất pixel).
- Thiếu quyền stats / custom conversion: danh sách vẫn hiện, trạng thái «Chưa rõ», có cảnh báo.

## QL-28 B — Quảng cáo ảnh (carousel, user chốt B1)
- Mẫu → **Định dạng: Video / Ảnh (carousel + nhạc)**. Chọn ảnh thư viện hoặc tải ảnh mới (JPG/PNG, 1–35 ảnh), chọn nhạc từ `/file/music/get/` (music_scene CAROUSEL_ADS).
- Ảnh **tải lên từng tài khoản** ngay trước khi tạo (image_id thuộc TK), nhớ theo TK. Lỗi ảnh → dừng TK đó, không tạo carousel thiếu ảnh.
- Ảnh đơn (SINGLE_IMAGE) bị chặn nếu không phải **chỉ Pangle**.
- Luồng tiền không đổi: carousel đi đúng Guard / xác nhận / money_gateway như video.

## Route mới
`POST /campaigns/refresh`, `GET /campaigns/refresh/<job>`, `POST /campaigns/refresh/<job>/cancel`, `POST /accounts/status-refresh`,
`GET /reports`, `GET /reports/export`, `POST /reports/columns`, `GET /api/pixels/<adv>/<pixel>/events`, `GET /api/music`.
Các route POST đã thêm vào `ROUTE_ALLOW` của test cổng tiền, mỗi route một dòng lý do.

## Phải kiểm trên Live / cần Quản lý làm
1. **Scope App TikTok**: Reporting (Consolidated Report), Pixel read (event stats), Custom Conversion read, Music (file/music/get). Thiếu thì thêm scope ở portal, khách authorize lại qua broker. Xem `kiem-tra-scope-tiktok-app.md`.
2. Chưa đối chiếu được tài liệu TikTok cho **danh sách `fields`** của campaign/adgroup get. Đã có đường lùi tự động khi bị 40002; nên xem log Live lần đầu.
3. Báo cáo nhiều TK (`advertiser_ids`) với AUCTION_CAMPAIGN/ADGROUP/AD trên v1.3: có đường lùi đọc từng TK; nên chạy thử 1 lần trên Live.
4. Tên trường nhạc (`musics[].music_id`, `file_name`, `duration`) và `music_info` trong `creative_list`: theo kế hoạch, cần đối chiếu tài liệu khi chạy Live.
5. QA độc lập + review theo SHA (đặc biệt QL-30 vì đụng tiền), rồi mới build exe. Không thay exe trên máy khách khi chưa được chủ sản phẩm chốt.
6. Smart+ (QL-26) chưa làm — hạn 01/01/2027. Bảng sự kiện (A) và carousel (B) làm theo hướng dùng lại cho `/smart_plus/adgroup/create/` và `/smart_plus/ad/create/`.
