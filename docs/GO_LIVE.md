# Checklist trước khi chạy tiền thật

Bản mock/sandbox đã qua QA R10. Các mục dưới đây chưa chạy được trên máy test và phải làm trên môi trường thật trước khi phát hành live.

## TikTok Sandbox

TikTok sẽ ngừng tài khoản Sandbox vào **2026-12-01**. Sau ngày đó dùng tài khoản test production (app thật, advertiser được cấp để thử), không dựa vào sandbox.

Sandbox **không** đổi OAuth `oauth2/access_token` (lỗi 40008, interface is not supported by sandbox). Access token tạo ở developer portal: My Apps → Sandbox Ad Account → Generate Access Token. Tài liệu: https://business-api.tiktok.com/portal/docs/sandbox-accounts/v1.3

- Quản trị dán token và advertiser ID ở `/sandbox/token` (CSRF, token lưu mã hoá như OAuth, không ghi log).
- Chạy không giao diện: `ADFLOW_SANDBOX_ACCESS_TOKEN` và `ADFLOW_SANDBOX_ADVERTISER_IDS` (cách nhau bởi dấu phẩy) khi `ADFLOW_MODE=sandbox`.
- Không có Business Center, `bc/pixel/link/update`, `bc/member/invite`, `bc/asset/assign`. Các màn đó báo «không hỗ trợ trên Sandbox», không gọi API.
- `GET /bc/member/get/` cần `bc_id`, `page` và `page_size` tối đa 20. Không lọc `user_role`. User của token phải là quản trị Business Center; thiếu quyền thì TikTok trả 40001 và đồng bộ ghi rõ mã đó.
- Kiểm tra dedupe: `python3 scripts/sandbox_dedupe_check.py` (từ chối nếu API base không phải `sandbox-ads.tiktok.com`).

Cần App ID, App Secret thật và một tài khoản sandbox khi vẫn còn trong hạn.

- OAuth redirect Live là `http://localhost:<cổng>/callback`. TikTok từ chối `127.0.0.1`. `ADFLOW_PUBLIC_BASE` đặt sẵn thì không bị `--port` ghi đè. Host redirect phải là loopback, trừ khi `ADFLOW_ALLOW_PUBLIC_REDIRECT=1`. GitHub Pages vẫn bị từ chối. Sandbox dùng token dán tay.
- Tạo campaign, nhóm và quảng cáo cho cả 10 mục tiêu. Với gói Basic: Dùng ngay, rồi dry-run, rồi chạy thật.
- `request_id`: cùng mẫu chạy hai job phải ra hai campaign. Retry hoặc resume trong cùng một job không được nhân đôi. Kiểm tra API có nhận `request_id` trên body của ad hay không.
- Reach & Frequency: start mặc định là 00:00 giờ Việt Nam của ngày mai, biểu diễn UTC. Start ở quá khứ phải bị từ chối hoặc được đẩy lên mốc tương lai.
- GMV Max: `store_authorized_bc_id` lấy từ Business Center của tài khoản, store thật.
- `campaign/get` và `adgroup/get` phân trang thật (`page_info.total_page`) khi có hơn 100 bản ghi.
- `campaign/status/update` theo lô tối đa 20 ID. `adgroup/budget/update` tính ngân sách mới bằng ngân sách cũ nhân `(1 ± phần trăm)`.
- Token hết hạn hoặc bị thu hồi: hành động AI chuyển `failed` và lý do hiện trên trang Giám sát.
- `bc/pixel/link/update`, `bc/member/invite`, `bc/asset/assign`, và rate limit thật.

## Bản exe Windows

Build bằng `build_windows.bat` (PyInstaller theo `AdFlow.desktop.spec`), đóng bộ cài bằng `installer/AdFlowPro.nsi`.

- File exe có `static/js/tailwind.js` và `qrcodegen.py`. Mở offline: CSP không cho CDN. Mã QR 2FA hiện được.
- Đường dẫn data, `token.key` và `flask_secret` trên Windows. DB cũ được thêm cột `session_epoch` và bảng `wizard_drafts`.
- SmartScreen và antivirus.
- Gói demo không nằm trong exe. Gỡ rồi cài lại vẫn giữ `installation_id`.
- Spec wizard lớn (nhiều nội dung quảng cáo) không làm Chrome hoặc Edge bỏ cookie. Mẫu nháp nằm trong SQLite, session chỉ giữ id.

## Giấy phép thật

Phát hành bằng `license_tool` với khoá riêng của người bán, gắn `installation_id`.

- Basic, Pro, Agency và AI trên live hoặc sandbox.
- Basic: nút Dùng ngay, khoá Mẫu và Giám sát, tối đa 5 tài khoản.
- Đổi máy và giấy phép hết hạn.

## Telegram thật

Ba biến sau là bắt buộc khi bật Telegram. Nếu chưa đặt biến nào, Telegram tắt và không hiện cảnh báo. Nếu đặt một phần, app ghi cảnh báo lúc khởi động và hiện trên Cài đặt đúng biến còn thiếu. Lỗi mạng khi `sendMessage` được ghi log và hiện trên Cài đặt, không nuốt im lặng.

- `ADFLOW_TELEGRAM_BOT_TOKEN`
- `ADFLOW_TELEGRAM_CHAT_ID`
- `ADFLOW_TELEGRAM_SECRET`

- `setWebhook` kèm secret token. Đặt `ADFLOW_TELEGRAM_USER_IDS` nếu cần giới hạn người bấm nút.
- Nút Duyệt và Từ chối. Khi API lỗi, bot gửi một tin `sendMessage` riêng vì Telegram không đọc body của webhook.
- `/stopall` khi chưa có token hoặc API lỗi phải trả `stopped: false` và gửi tin báo lỗi, không báo đã dừng.
- Luật chỉ thông báo (`notify_only`) gửi tin và ghi trạng thái `notified`.

## 2FA với ứng dụng thật

Quét QR bằng Google Authenticator, Microsoft Authenticator hoặc 1Password, rồi đăng nhập lại. Thử lệch giờ máy khoảng 30 giây. Lần nhập mật khẩu đúng nhưng chưa có mã không được tính vào giới hạn 8 lần sai.
