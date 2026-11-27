# Đối soát bảo mật

Bản decompile cũ không được đưa vào repo. Không có `embedded.py`.

| Mã | Việc đã làm | Chỗ sửa |
| --- | --- | --- |
| SEC-01 | Không nhúng App Secret, không XOR, không ship `embedded.py`. Secret chỉ từ `ADFLOW_APP_SECRET` hoặc form Cài đặt (mã hoá trước khi ghi). App ID `7672682110498373653` bị lộ ở bản cũ: chủ sản phẩm phải xoay secret trên TikTok Developer. | `appconfig.py`, `app.py`, `AdFlow.desktop.spec`, `README.md` |
| SEC-02 | `access_token` và App Secret lưu AES-256-GCM. Khoá 32 byte nằm ở `data/token.key` quyền 600, hoặc DPAPI trên Windows, hoặc `ADFLOW_TOKEN_KEY`. | `security.py`, `storage.py` |
| SEC-03 | Callback chỉ là `{ADFLOW_PUBLIC_BASE}/callback`. Host phải là loopback (`localhost`, `127.0.0.1`, `::1`) trừ khi `ADFLOW_ALLOW_PUBLIC_REDIRECT=1`. Host `github.io` vẫn bị từ chối. | `appconfig.py`, `app.py` `/callback` |
| SEC-04 | `check_license()` xác minh chữ ký Ed25519. Token rỗng hoặc sửa payload đều không hợp lệ. Route kiểm tra `allows(feature)`. | `license.py`, `app.py` |
| SEC-05 | Mọi POST (kể cả `/delete`, `/bulk`, `/quit`, `/run-real`) cần CSRF. Cookie HttpOnly + SameSite=Lax. | `app.py` |
| SEC-06 | `/manual-code` trả 404 trừ khi `ADFLOW_SUPPORT=1`. Khi mở vẫn bắt state đúng lần OAuth vừa tạo và state dùng một lần. | `app.py` |
| Cứng thêm | Không bật debug/reloader. Trần upload 50MB, đuôi file giới hạn. `state` dùng `secrets`. SQL tham số hoá. Không ghi token ra nhật ký. Header nosniff, frame deny, CSP. Giới hạn đăng nhập sai. `next` chỉ nhận đường dẫn nội bộ. Chế độ live không mở trang khi chưa đăng nhập. | `app.py`, `storage.py`, `tiktok_api.py` |

Báo cáo decompile đầy đủ không gắn được vào môi trường build. Các mục Medium/Low điển hình của bản đó (debug, secret trong binary, callback bên thứ ba, CSRF, state, token plaintext, giấy phép luôn đúng) được xử lý ở các dòng trên.
