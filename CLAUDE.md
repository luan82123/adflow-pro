# AdFlow Pro — hướng dẫn cho Claude (đọc trước mọi việc)

Chủ dự án **không rành code**: giải thích bằng tiếng Việt đơn giản, không bắt họ chạy lệnh.
Họ chỉ cần: mô tả việc → xem Pull Request → bấm **Merge** khi CI xanh.

## 1. Quy trình bắt buộc (mỗi yêu cầu = 1 nhánh = 1 Pull Request)

1. **Đọc** file này + `docs/PROGRESS.md` (việc đã xong, lỗi đã sửa, bài học). KHÔNG đọc lại toàn bộ code.
2. **Chọn quy trình** theo loại việc:
   - Sửa lỗi → skill `ecc:orch-fix-defect` (viết test tái hiện lỗi TRƯỚC, đỏ → sửa → xanh)
   - Tính năng mới → `ecc:orch-add-feature`
   - Đổi hành vi/giao diện có sẵn → `ecc:orch-change-feature` (sửa test cũ theo yêu cầu mới trước)
   - Dọn code, không đổi hành vi → `ecc:orch-refine-code`
3. **Tìm gốc lỗi trước khi sửa.** Ghi 1 câu "nguyên nhân gốc là …". Không vá chồng, không thêm cờ/nhánh if để né lỗi.
4. **Sửa nhỏ nhất** (skill `ponytail:ponytail`): ưu tiên sửa/xoá code có sẵn hơn thêm code mới.
5. **Chạy toàn bộ test** (mục 3). Đỏ thì không commit.
6. **Ghi nhật ký**: thêm 1 dòng vào `docs/PROGRESS.md` (việc xong / lỗi + nguyên nhân gốc / bài học mới).
7. **Commit nhỏ, 1 chủ đề**. Không gộp nhiều thay đổi khác nhau vào một commit "V2: a; b; c".
8. Đẩy nhánh `claude/<việc>` → mở PR → chờ GitHub Actions `test` xanh → báo chủ dự án bấm Merge.
   Không push thẳng `main`.

## 2. Bản đồ code (đọc đúng file, không quét cả repo)

App desktop Python/Flask, giao diện Jinja (`templates/`), JS ở `static/js/`. Tiếng Việt.

| File | Vai trò |
|---|---|
| `app.py` (~6.8k dòng) | Mọi route Flask. Tìm route: `grep -n "@app.route" app.py` |
| `tiktok_api.py` | Client TikTok Marketing API v1.3 |
| `mock_tiktok.py` | TikTok giả lập cho test và `python app.py --mock` |
| `builder.py` | Dựng body tạo chiến dịch từ wizard + kiểm tra |
| `bulk.py` | Hàng đợi tạo chiến dịch hàng loạt (JobManager) |
| `bulkedit.py`, `writeplan.py`, `guard.py`, `money_gateway.py` | Ghi tiền/ngân sách: **mọi ghi lên TK quảng cáo phải đi qua `money_gateway` + Budget Guard** |
| `monitor.py` | Giám sát chi tiêu, trần cứng |
| `storage.py` | SQLite, mã hoá token |
| `security.py`, `redact.py` | Mật khẩu, TOTP, mã hoá; xoá token khỏi log |
| `license.py`, `broker_client.py` | Giấy phép, kết nối máy chủ broker |
| `pixelevents.py` | Sự kiện tối ưu theo pixel (QL-28 A) |
| `reports.py` | Báo cáo 3 cấp, xuất CSV/XLSX (QL-29) |
| `fx.py`, `moneyfmt.py` | Quy đổi/hiển thị tiền (QL-30) |
| `readjob.py`, `accstatus.py` | Đọc lại nền, trạng thái TKQC (QL-31/32) |
| `imagefit.py` | Chuẩn hoá ảnh carousel |
| `desktop.py`, `installer/`, `build_*.bat/.command`, `*.spec` | Đóng gói Windows/macOS |
| `broker/` | **Cloudflare Worker** (TypeScript, D1). Worker thật: `adflow-broker`, `adflow-account-v2` |
| `docs/` | Tài liệu nghiệp vụ; `POSTRC-MUC-3-8.md` = bàn giao QL-28…32 |

## 3. Kiểm thử

```bash
pip install -r requirements.txt && python -m pytest -q        # ~990 test, ~5 phút
cd broker && npm ci && npm test                                # ~46 test Worker
```

- Mỗi lỗi sửa xong phải có **test hồi quy** tên `tests/test_<chủ_đề>.py` (gom theo chủ đề, không tạo file theo số vòng review).
- Giao diện: kiểm bằng `scripts/ux_checks/` hoặc skill `ecc:browser-qa` với `python app.py --mock`.
- GitHub Actions `.github/workflows/test.yml` tự chạy cả hai bộ test trên mọi push/PR.

## 4. Quy tắc an toàn

- Không bao giờ ghi token, App Secret, mật khẩu, khoá riêng ra code/log/commit. `keys/` chỉ chứa khoá **công khai**.
- Không deploy Worker Cloudflare hay đổi D1 khi chủ dự án chưa đồng ý.
- Vercel và Supabase hiện **chưa dùng** trong dự án — đừng thêm nếu không có lý do rõ ràng.

## 5. Tự học

Sau mỗi lỗi khó, thêm 1 dòng vào mục "Bài học" của `docs/PROGRESS.md` theo dạng
`dấu hiệu → nguyên nhân gốc → cách đúng` (skill `ecc:growth-log`). Đọc mục đó trước khi sửa lỗi tương tự.
