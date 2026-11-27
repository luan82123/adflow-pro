# Bảng gói AdFlow Pro

Giá để trống. Chủ sản phẩm điền trước khi chào bán. Giấy phép ký Ed25519, kiểm tra offline trên từng bản cài.

| Hạng mục | Basic | Pro | Agency | AI |
| --- | --- | --- | --- | --- |
| Giá đề xuất | [điền] | [điền] | [điền] | [điền] |
| Đăng nhập TikTok OAuth (callback trên máy khách) | Có | Có | Có | Có |
| Business Center, đồng bộ tài khoản | Có | Có | Có | Có |
| Tạo chiến dịch hàng loạt | Có | Có | Có | Có |
| Số tài khoản quảng cáo | 5 | Không giới hạn | Không giới hạn | Không giới hạn |
| Wizard đủ mục tiêu, Smart+, targeting, pixel | Một phần (wizard cơ bản) | Đầy đủ | Đầy đủ | Đầy đủ |
| Lưu mẫu chiến dịch | Không | Có | Có | Có |
| Mời thành viên BC, gán TKQC, chia sẻ pixel | Không | Không | Có | Có |
| Nhiều người dùng nội bộ (admin / staff / approver) | Không | Không | Có | Có |
| Giám sát luật, Telegram duyệt, dừng khẩn cấp | Không | Không | Không | Có |
| Kiểm tra trước (dry-run), retry, CSV | Có | Có | Có | Có |

Gói phía trên gồm các quyền của gói phía dưới. Trần tài khoản và danh sách tính năng nằm trong chữ ký; sửa cơ sở dữ liệu cục bộ không mở khoá được.

Phát hành:

```bash
python license_tool.py issue --private C:\AdFlowKeys\prod\private.pem --tier pro --customer "Tên khách" --days 365 --installation-id <máy khách> --out license.adflow
```
