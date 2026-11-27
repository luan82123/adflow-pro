# AdFlow Pro

Công cụ tự host quản lý quảng cáo TikTok (Marketing API v1.3): đăng nhập OAuth, Business Center, tạo chiến dịch hàng loạt, chia sẻ pixel/thành viên, giấy phép theo gói và giám sát chi tiêu. Giao diện tiếng Việt.

Bản này dựng lại cấu trúc Flask gốc (`app.py`, `tiktok_api.py`, `builder.py`, `bulk.py`, `storage.py`, `license.py`, `appconfig.py`) rồi bổ sung các lớp bảo mật và gói tính năng. Không có file `embedded.py` và không nhúng App Secret.

> Mục 3–8 sau RC (QL-28…QL-32): xem `docs/POSTRC-MUC-3-8.md` — đã làm gì, quyết định nào, chỗ nào phải kiểm trên Live.

## Chạy mock (không cần tài khoản TikTok)

```bash
pip install -r requirements.txt
python app.py --mock
```

Mở http://localhost:8765/accounts

Nếu mở `http://127.0.0.1:8765`, trình duyệt được chuyển sang `localhost` (giữ đường dẫn và query) để cookie phiên và OAuth dùng cùng một host. POST và `/callback` không bị chuyển.

Lệnh `--mock` tự bật máy chủ TikTok giả lập, nạp Business Center, tài khoản quảng cáo và pixel mẫu, rồi cấp giấy phép demo (gói AI, chỉ để thử trên máy này).

Lần chạy đầu trên bản Live mở `/welcome` để quản trị tự đặt mật khẩu. Mật khẩu cần ít nhất 10 ký tự, có cả chữ và số, và không trùng email. Không dùng `Adflow@123` ngoài chế độ mock, và phần mềm không ghi mật khẩu ra file. Bản cài cũ vẫn còn mật khẩu mặc định thì đóng phần mềm rồi chạy `AdFlowPro.exe --reset-admin-password` (mã nguồn: `python app.py --reset-admin-password`). Lệnh hỏi email khi có hơn một quản trị, đọc mật khẩu mới hai lần, chỉ lưu chuỗi băm, và không in mật khẩu.

**Đăng xuất** có trên header với mọi vai trò sau khi đăng nhập. Mock mở, chưa đăng nhập, không hiện nút này. Bấm Đăng xuất sẽ đăng xuất mọi phiên của người đó trên mọi thiết bị: cookie cũ không dùng lại được. Nút này không xoá token TikTok. **Ngắt kết nối TikTok** chỉ hiện với quản trị và xoá token trên máy này.

Mỗi nhóm quảng cáo tối đa **50 nội dung** (`ad_text`, mỗi dòng một nội dung). Vượt mức thì bước lưu hoặc Dùng ngay báo lỗi và không tạo job.

## Chạy sandbox hoặc live

```bash
cp .env.example .env
```

Đặt `.env` cạnh `app.py` khi chạy mã nguồn, hoặc cạnh file `AdFlowPro.exe` khi chạy bản đóng gói. Có thể đặt thêm một `.env` trong thư mục dữ liệu (xem bên dưới). Nếu cùng một biến xuất hiện ở nhiều nơi, thứ tự ưu tiên là: biến môi trường của hệ thống, rồi file cạnh chương trình, rồi file trong thư mục dữ liệu. `ADFLOW_MODE` đặt theo cách này vẫn được tôn trọng.

Điền `ADFLOW_APP_ID` và `ADFLOW_APP_SECRET` của **ứng dụng TikTok do bạn tạo**. Đăng ký redirect đúng URL trên trang Cài đặt. Mặc định là:

`http://localhost:8765/callback`

TikTok từ chối `http://127.0.0.1:8765/callback`. `ADFLOW_PUBLIC_BASE` nếu được đặt thì luôn thắng, kể cả khi chạy với `--port`. Redirect chỉ được trỏ `localhost`, `127.0.0.1` hoặc `::1`. Đặt `ADFLOW_ALLOW_PUBLIC_REDIRECT=1` khi callback phải là một host công khai. GitHub Pages vẫn bị từ chối.

```bash
ADFLOW_MODE=sandbox ADFLOW_APP_ID=... ADFLOW_APP_SECRET=... python app.py
```

`ADFLOW_MODE=live` trỏ `https://business-api.tiktok.com` cho cả API và auth. `sandbox` giữ chiến dịch, auth và upload file trên `https://sandbox-ads.tiktok.com`. Token Sandbox không được gửi tới business-api (host đó trả 40105). Video info, video search và suggestcover không nằm trong danh sách endpoint Sandbox hỗ trợ và trả 40010, nên Sandbox không gọi chúng.

Không bắt buộc biến môi trường để chọn chế độ. Trong **Cài đặt → Chế độ chạy**, quản trị chọn MOCK, Sandbox hoặc Live. Chuyển giữa Sandbox và Live hỏi xác nhận vì token hai chế độ được lưu riêng. Lựa chọn có hiệu lực ngay và được giữ sau khi mở lại. Khi khởi động, chế độ được chốt trước khi bật máy chủ giả lập: `ADFLOW_MODE` trong môi trường, rồi `.env` cạnh chương trình, rồi `.env` trong thư mục dữ liệu, rồi chế độ đã lưu, rồi mặc định MOCK. `--mock` luôn là MOCK. Chỉ MOCK mới mở cổng giả lập (mặc định 8091). Nếu đang Sandbox hoặc Live rồi chuyển sang MOCK trong Cài đặt, máy chủ giả lập được bật lúc đó.

File `.env` cạnh chương trình đọc mọi biến `ADFLOW_*`. File `.env` trong thư mục dữ liệu chỉ được đặt `ADFLOW_MODE` và thông số vận hành (timeout, QPS, nhịp đối soát, Telegram). Biến trỏ cơ sở dữ liệu, khoá token, khoá công khai giấy phép, host, API base, `ADFLOW_OPEN_MOCK`, các khoảng chờ an toàn (`ADFLOW_INFLIGHT_GRACE`, `ADFLOW_HEARTBEAT_STALE`, `ADFLOW_IN_PROGRESS_WAIT`, `ADFLOW_INFLIGHT_WAIT`) và `ADFLOW_TELEGRAM_API` trong file đó bị bỏ qua, và chương trình ghi một cảnh báo không kèm giá trị. Telegram chỉ gọi `https://api.telegram.org`. Không chuyển chế độ khi còn tác vụ hoặc request đang chạy. Ở Sandbox và Live những khoảng chờ không được thấp hơn mức mặc định. Số không hợp lệ (cổng, timeout, QPS) được thay bằng mặc định, cũng không ghi giá trị gốc. `ADFLOW_API_BASE` cạnh chương trình vẫn phải nằm trong allowlist của chế độ. Nếu thư mục dữ liệu không tạo hoặc không ghi được, chương trình dừng và báo đường dẫn cùng gợi ý chọn `ADFLOW_DATA` khác.

## Dữ liệu trên máy

Bản chạy từ mã nguồn ghi vào thư mục `data/` cạnh mã. Bản exe (PyInstaller onefile) không ghi vào thư mục giải nén tạm `%TEMP%\_MEI…`. Mặc định trên Windows là `%LOCALAPPDATA%\AdFlowPro\data` (đúng chữ hoa/thường `AdFlowPro`). Hệ điều hành khác dùng `~/.local/share/AdFlowPro/data`. `ADFLOW_DATA` trỏ sang thư mục khác nếu cần. Cơ sở dữ liệu, giấy phép, App ID/Secret, token, `installation_id`, video tải lên và file khoá đều nằm trong thư mục này. Template, file tĩnh và khoá công khai đi cùng bản đóng gói, chỉ để đọc.

Nếu App Secret cũ từng nằm trong bản đóng gói (App ID `7672682110498373653`) thì **phải xoay secret trên TikTok Developer** và huỷ app đó nếu không còn kiểm soát. Bản này không chứa secret đó.

## Kiểm thử

```bash
python -m pytest -q
```

## Giấy phép (máy người bán)

Khoá riêng sản xuất nằm trên máy người bán tại `C:\AdFlowKeys\prod\private.pem` và phải được sao lưu offline. Phát hành giấy phép bằng `license_tool.py` trên máy đó:

```bash
python license_tool.py issue --private C:\AdFlowKeys\prod\private.pem --tier agency --customer "Công ty ABC" --days 365 --installation-id <máy khách> --out license.adflow
```

Bản cài của khách chỉ kiểm tra bằng khoá công khai nhúng trong `license.py`, cùng nội dung với `keys/prod_public.pem`. Biến `ADFLOW_LICENSE_PUBLIC_KEY` không thay khoá nhúng. Không giao file private và không đóng `license_tool.py` vào exe khách (spec đã loại).

Giấy phép demo trong `keys/` ký bằng khoá dev và chỉ được nhận khi chạy mock. Sandbox và Live chỉ nhận giấy phép ký bằng khoá sản xuất.

## Đóng gói Windows

Trên máy Windows:

```bat
build_windows.bat
```

Bản build là app desktop (cửa sổ riêng, `AdFlow.desktop.spec`), ra `dist\AdFlowPro-<sha>-desktop.zip`; bộ cài: `makensis -DVERSION=... -DSRC=dist/AdFlowPro -DICON=assets/adflow.ico installer/AdFlowPro.nsi`. Secret và khoá riêng không nằm trong spec. Template, static và khoá công khai được đóng kèm. Dữ liệu người dùng không nằm trong exe: xem mục «Dữ liệu trên máy».

Cổng ứng dụng: 8765. Container chạy `--mock`.

## Token broker

Khi `oauth_mode=broker`, exe không giữ App Secret. Mặc định vẫn là `byo`, và broker tắt cho tới khi có `keys/broker_public.pem` (chỉ khoá công khai). Bản đóng gói luôn gọi `https://adflow-broker.adflowpro.workers.dev`. Redirect TikTok đăng ký trên app là `https://adflow-broker.adflowpro.workers.dev/oauth/callback`. Cách upload và smoke test nằm ở `broker/DEPLOY.md`. Marketing API không có refresh token.

## Route chính

| Đường dẫn | Việc |
| --- | --- |
| `/accounts` | Danh sách TKQC |
| `/campaigns/new`, `/wizard`, `/templates` | Wizard |
| `/bulk-mapping`, `/bulk_mapping` | Mapping |
| `POST /bulk`, `POST /run-real` | Tạo job kiểm tra hoặc tạo thật |
| `/jobs`, `/jobs/<id>` | Tiến độ, retry, CSV |
| `POST /delete`, `POST /quit` | Xoá job, ngắt kết nối |
| `/settings` | App ID / secret / 2FA |
| `/callback` | OAuth tự host |
| `/manual-code` | Chỉ khi `ADFLOW_SUPPORT=1`, vẫn kiểm tra state |
| `/assets/users`, `/assets/pixels` | Gói Agency trở lên |
| `/license` | Kích hoạt giấy phép |
| `/ai` | Giám sát, gói AI |
