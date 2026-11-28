# Nhật ký tiến độ AdFlow Pro

Ghi ngắn, mới nhất ở trên. Claude cập nhật sau mỗi Pull Request.

## Bài học (dấu hiệu → nguyên nhân gốc → cách đúng)

- Gọi Worker/Cloudflare bị chặn, lỗi HTTP lạ → Cloudflare chặn User-Agent `Python-urllib` → mọi request ra ngoài gửi User-Agent `AdFlowPro`.
- JS viết trong template không chạy → đoạn JS nằm trong thẻ `<script src=…>` nên bị bỏ qua → JS inline đặt trong `<script>` riêng, hoặc để trong `static/js/`. Có test `tests/test_inline_scripts.py`.
- OAuth TikTok báo sai redirect → TikTok từ chối `127.0.0.1` → dùng `http://localhost:8765/callback`.
- Ảnh tải lên bị từ chối → ảnh Photoshop/điện thoại có metadata hoặc dữ liệu thừa, sai đuôi (WebP/JFIF) → chuẩn hoá ảnh trước khi gửi.
- Một TKQC lỗi quyền làm cả lô hiện «?» → lỗi của một tài khoản lan ra cả lô → bắt lỗi theo từng tài khoản.
- Không thấy Pixel của BC → TKQC chưa được chia sẻ pixel → đọc Pixel cấp Business Center (bc/asset PIXEL).
- Cùng một khu vực bị sửa nhiều lần liền (QL-28 có 6 lần fix) → sửa khi chưa có test tái hiện lỗi → luôn viết test đỏ trước.

## Đã xong (tóm tắt theo cụm, đến 2026-11-28)

- **Nền RC** (0a75648): Flask app, OAuth TikTok, Business Center, tạo chiến dịch hàng loạt, Budget Guard, giấy phép Ed25519.
- **QL-28** Sự kiện tối ưu theo pixel; quảng cáo ảnh carousel + nhạc.
- **QL-29** Báo cáo 3 cấp, chọn cột, xuất CSV/XLSX.
- **QL-30** Nhập USD, quy đổi VND/GBP/EUR.
- **QL-31/32** Đọc lại nền song song, lọc trạng thái TKQC.
- **Desktop**: Windows WebView2 + bộ cài NSIS; macOS .dmg qua GitHub Actions (`build-mac.yml`, đẩy tag `v*`).
- **Broker (Cloudflare)**: kích hoạt key qua D1, tài khoản online (đăng ký/đăng nhập, quản trị), báo lỗi + thông báo bản mới.
- **V2** (2026-11-28): đăng nhập email trong app, máy chủ tài khoản `adflow-account-v2`, cài mới xoá bản cũ, tự liên kết pixel/TK TikTok BC ở trang lên chiến dịch.
- **Hiệu năng**: Tailwind biên dịch sẵn, trang Chiến dịch không đọc tuần tự, khởi động nền.

## Lỗi còn tồn / cần kiểm trên Live

- (chưa ghi — thêm khi phát hiện)

## Nhật ký PR

- 2026-11-28 — Thêm `CLAUDE.md`, `docs/PROGRESS.md`, CI chạy test tự động (`test.yml`). Hiện trạng: 991 test Python + 46 test Worker đều đạt.
