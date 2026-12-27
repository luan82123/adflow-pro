# adflow-track

Worker ghi click quảng cáo, nhận postback đơn từ affiliate network và gửi sự kiện `Purchase` về TikTok Events API. Tách hẳn khỏi Worker đăng nhập: tên riêng, D1 riêng. **Chưa đưa lên Cloudflare.**

| Đường dẫn | Ai gọi |
| --- | --- |
| `GET /c/{slug}` | Người bấm quảng cáo. Ghi click rồi chuyển 302 tới offer |
| `GET\|POST /p/{key}` | Network báo đơn: `click_id`, `txid`, `status`, `payout`, `currency` |
| `POST /v1/*` | App AdFlow. Cần giấy phép hợp lệ của máy có tên trong `TRACK_INSTALLATIONS` |

## Đưa lên lần đầu

Chạy trong `broker/`, bằng tài khoản Cloudflare chứa tên miền tracking.

1. `npx wrangler d1 create adflow-track`, rồi dán `database_id` vào `wrangler.track.toml`.
2. `npx wrangler d1 execute adflow-track --remote -c wrangler.track.toml --file track-schema.sql`
3. Điền `TRACK_INSTALLATIONS`, ví dụ `'{"<mã máy cài đặt>":"luan"}'`. Mã nằm ở trang Giới thiệu của app.
4. Thêm tên miền ngay sau dòng `workers_dev = false`: `routes = [{ pattern = "go.ten-mien.com", custom_domain = true }]`. Không dùng workers.dev: Cache API không chạy ở đó nên mất phần dự phòng khi D1 lỗi.
5. `openssl rand -base64 32 | npx wrangler secret put TRACK_KEY -c wrangler.track.toml`. Mất khoá này thì phải nhập lại token pixel.
6. `npx wrangler deploy -c wrangler.track.toml`, rồi mở `https://<tên miền>/healthz`.
7. Thêm `ADFLOW_TRACK_URL=https://<tên miền>` vào biến môi trường hoặc `.env` cạnh app. Không có biến này thì app ẩn mọi thứ về tracking.

Gói Cloudflare Free giới hạn 100.000 request mỗi ngày cho **cả tài khoản**, chung với máy chủ đăng nhập. Chạy quảng cáo thật thì nên dùng Workers Paid để click không làm khách bị chặn đăng nhập.

## Quy ước

- Báo lại cùng `txid` là cập nhật đơn cũ. Không có `txid` thì dùng `click_id`, tức mỗi click một đơn.
- Trạng thái lạ là «chờ duyệt». Không gửi trạng thái là «đã duyệt».
- Mỗi đơn gửi TikTok một lần, ngay khi có (kể cả đang chờ duyệt). Lỗi thì thử lại tối đa 8 lần. Đơn bị huỷ sau khi đã gửi không rút lại được.
- IP và user agent của click bị xoá sau 30 ngày.
