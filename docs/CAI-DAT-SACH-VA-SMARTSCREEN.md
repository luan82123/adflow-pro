# Checklist cài sạch và SmartScreen — AdFlow Pro (bản RC bán được)

Dùng để kiểm tra bản RC trên một máy Windows **sạch**. Người chạy checklist không cần biết Python. Mọi bước dưới đây phải làm trên hồ sơ Windows mới, chưa từng chạy AdFlow.

Ghi kết quả cột **Đạt / Không đạt / Ghi chú**. Kèm ảnh chụp các màn SmartScreen, lần chạy đầu, kích hoạt giấy phép và kết nối TikTok. Thời điểm ghi theo giờ Việt Nam (UTC+7).

**Không** nhập App Secret vào exe. **Không** deploy Worker hay sửa App TikTok trong lúc test cài sạch, trừ khi đã được Quản lý cho phép. Test đăng nhập TikTok chỉ làm khi đã có broker thật hoặc môi trường mock đã được đóng gói đúng; nếu chưa có broker, đánh dấu phần kết nối là “chưa thử được” và ghi rõ lý do.

---

## A. Chuẩn bị máy

- [ ] Máy Windows 10 hoặc 11, tài khoản người dùng **mới** (chưa có thư mục `%LOCALAPPDATA%\AdFlowPro`).
- [ ] **Không** cài Python, Git, hay Visual C++ redistributable chỉ vì AdFlow (ghi lại nếu Windows đòi thêm runtime).
- [ ] Không có file `AdFlowPro.exe` cũ, không có shortcut cũ.
- [ ] Kiểm tra `%LOCALAPPDATA%\AdFlowPro` chưa tồn tại (File Explorer → dán `%LOCALAPPDATA%` vào thanh địa chỉ).
- [ ] SmartScreen đang bật (Windows Security → App & browser control). Ghi bản Windows và ngôn ngữ giao diện (English / Tiếng Việt).
- [ ] Có file `AdFlowPro.exe` RC (ghi SHA / phiên bản hiện trên trang Giới thiệu hoặc cửa sổ console).
- [ ] Có giấy phép **sản xuất** gắn sẵn `installation_id` *hoặc* giấy phép chưa gắn máy (ghi loại nào). Không dùng giấy phép demo.
- [ ] Máy có mạng ra Internet (để đăng nhập TikTok). Nếu chỉ test tới bước giấy phép thì ghi rõ “offline sau bước B”.

---

## B. SmartScreen và lần mở file đầu

- [ ] Copy `AdFlowPro.exe` vào thư mục người dùng (ví dụ `Documents\AdFlowPro`), **không** chạy từ ổ USB nếu có thể tránh (USB dễ bị SmartScreen chặn nặng hơn).
- [ ] Double-click exe.
- [ ] Cửa sổ SmartScreen xuất hiện: “Windows protected your PC” / “Windows đã bảo vệ máy tính của bạn”.
- [ ] Bấm **More info** / **Thông tin thêm** — nút **Run anyway** / **Vẫn chạy** hiện ra.
- [ ] Bấm **Run anyway** / **Vẫn chạy**. Phần mềm mở, không bị Defender đưa vào Quarantine.
- [ ] Nếu Defender / antivirus cách ly file: ghi tên phần mềm diệt virus, khôi phục, thêm exclusion cho thư mục chứa exe, chạy lại. Đánh dấu “cần exclusion”.
- [ ] Cửa sổ console (nền đen) mở và **giữ chạy**. Không tự đóng ngay.
- [ ] Console in được cổng / URL, hoặc ít nhất không báo lỗi khởi động. Ghi dòng lỗi nếu có.
- [ ] Trình duyệt được mở sẵn tới `http://localhost:8765` **hoặc** phải mở tay. Ghi rõ trường hợp nào.
- [ ] Vào đúng `http://localhost:8765` (không phải `127.0.0.1`). Nếu gõ `127.0.0.1:8765` thì bị chuyển sang `localhost` và vẫn giữ phiên.

Lặp lại trên một máy/hồ sơ thứ hai nếu có, vì SmartScreen có thể khác nhau giữa máy đã từng chạy file và máy hoàn toàn mới.

---

## C. Lần chạy đầu — đúng thứ tự onboarding

Kỳ vọng (sau bản cứng hoá RC): chào → giấy phép → mật khẩu quản trị → kết nối TikTok → xong. Có thể bỏ qua, nhưng không được rơi thẳng vào dữ liệu giả (MOCK) hay tự đăng nhập sẵn.

- [ ] **Không** hiện sẵn tài khoản mock, giấy phép demo gói AI, hay mật khẩu `Adflow@123` trên màn hình chào / đăng nhập.
- [ ] Chế độ mặc định của bản bán **không** phải MOCK mở sẵn (open mock). Máy sạch phải vào luồng chạy thật hoặc màn hình chọn/xác nhận chế độ, không tự mở máy chủ giả lập.
- [ ] Màn hình chào hiện tên sản phẩm, phiên bản, đường dẫn tới Hướng dẫn sử dụng.
- [ ] Có nút **Bỏ qua** (hoặc tương đương). Bỏ qua xong vẫn vào được **Gói & bản quyền** và **Cài đặt** để hoàn tất sau.
- [ ] Bước giấy phép: dán chuỗi bắt đầu bằng `adflow1.` (không phải ô gợi ý `ADFLOW-XXXX-XXXX-XXXX` gây nhầm). Kích hoạt thành công hiện `Đã kích hoạt gói {tier}.`
- [ ] Mã máy (`installation_id`) hiện trên trang giấy phép.
- [ ] Ngày hết hạn giấy phép hiện đúng (không để trống).
- [ ] Thử một mã cắt cụt → `Định dạng giấy phép không đúng.` hoặc `Chữ ký giấy phép không hợp lệ.`
- [ ] Thử giấy phép demo (nếu người test có) khi đang không ở MOCK → `License demo chỉ dùng ở chế độ mock.`
- [ ] Bước mật khẩu trên `/welcome`: không chấp nhận `Adflow@123`. Mật khẩu mới do người cài đặt chọn, ít nhất 10 ký tự, có cả chữ và số, không trùng email. Không có file `initial_admin_password`. Đăng nhập bằng mật khẩu vừa đặt thành công.
- [ ] Đổi mật khẩu trong Cài đặt (ít nhất 10 ký tự, có chữ và số) thành công: `Đã đổi mật khẩu. Các phiên đăng nhập khác đã bị đăng xuất.`
- [ ] Bước **Đăng nhập TikTok for Business**: không hiện ô App ID / App Secret khi đang dùng kênh dùng chung (broker). Nút không bị disabled vì “chưa cấu hình”.
- [ ] Nếu broker chưa sẵn: nút/màn hình giải thích rõ (liên hệ người bán), **không** hiện `Bản AdFlow này chưa được cấu hình đầy đủ nên chưa đăng nhập được` mà không có cách liên hệ / bước tiếp.
- [ ] Sau **Xong**, vào trang Tài khoản quảng cáo. Onboarding không hiện lại ở lần mở exe thứ hai (trừ khi người dùng chưa kích hoạt và chưa đánh dấu hoàn tất).

---

## D. Sau khi đã vào được ứng dụng (máy sạch)

- [ ] Menu **Hướng dẫn** / **Trợ giúp** mở được bản tiếng Việt (HTML trong exe), không cần file ngoài.
- [ ] Trang **Giới thiệu** hiện tên AdFlow Pro, phiên bản, gói giấy phép, mã máy.
- [ ] **Cài đặt → Dữ liệu trên máy** đúng chữ: `...\AppData\Local\AdFlowPro\data` (đúng hoa/thường `AdFlowPro`).
- [ ] Thư mục dữ liệu chứa `adflow.db`, `token.key`, `flask_secret`. Giấy phép nằm trong DB (không cần file rời). Không có file `initial_admin_password`.
- [ ] Đóng cửa sổ console thì phần mềm ngừng. Mở lại exe: giấy phép vẫn còn, không phải kích hoạt lại, onboarding không lặp.
- [ ] Tạo một bản sao lưu: copy cả `%LOCALAPPDATA%\AdFlowPro`, rồi xác nhận thư mục copy mở được (có `adflow.db`).

### Kết nối TikTok (khi broker / mạng cho phép)

- [ ] Bấm **Đăng nhập TikTok for Business** → trang TikTok → tick tài khoản → quay về AdFlow.
- [ ] Flash: `Đã kết nối TikTok.` Có thể kèm cảnh báo thiếu quyền (câu tiếng Việt, có `Mã hỗ trợ` / `request_id`, **không** có access token).
- [ ] Đồng bộ: `Đã đồng bộ Business Center và tài khoản quảng cáo.`
- [ ] Huỷ giữa chừng / bấm Back: trang lỗi OAuth hiện mô tả đã làm sạch, không nuốt mất chi tiết, không lộ secret.
- [ ] **Ngắt kết nối TikTok** xoá kết nối trên máy; chiến dịch trên TikTok vẫn còn.

### Tạo chiến dịch và Guard (có thể làm trên tài khoản thử, sau khi người bán cho phép ghi Live)

- [ ] Chọn tài khoản, **Dùng ngay** / mẫu, **Kiểm tra trước** không tạo chiến dịch thật.
- [ ] Cố ý đặt ngân sách dưới mức tối thiểu → bị chặn, hiện câu `Ngân sách … thấp hơn mức tối thiểu …`.
- [ ] Cố ý đặt ngân sách gấp nhiều lần (thừa số 0) → cảnh báo, phải **Xác nhận lần 2** mới chạy.
- [ ] Nhật ký thao tác ghi dòng old → new, có `request_id` khi đã gọi API; CSV xuất được; không có token trong HTML hay CSV.

---

## E. Gỡ và cài lại

- [ ] Thoát exe, xoá `AdFlowPro.exe`, **giữ** `%LOCALAPPDATA%\AdFlowPro`. Copy exe mới vào, chạy lại: giấy phép và mã máy còn, không phải kích hoạt lại.
- [ ] Thoát, xoá cả exe lẫn thư mục `%LOCALAPPDATA%\AdFlowPro`. Chạy exe mới: onboarding hiện lại, mã máy **mới**, giấy phép cũ (nếu đã gắn máy cũ) báo `Giấy phép không khớp máy cài đặt này.`
- [ ] Không còn mục gỡ trong Apps & features (đúng, vì không có trình cài đặt).

---

## F. Việc không được xảy ra trên máy sạch (fail nếu xảy ra)

- [ ] Không tự mở chế độ MOCK, không tự nạp giấy phép demo, không hiện `Mock: admin@adflow.local / Adflow@123` trên bản bán.
- [ ] Không có App Secret / khoá riêng / giấy phép demo trong thư mục giải nén tạm hay trong exe (người dev kiểm bằng danh sách file đóng gói, không phải việc của tester nghiệp vụ).
- [ ] Log trên console và nhật ký không in access token, auth_code, App Secret, hay toàn bộ giấy phép.
- [ ] Gõ `http://127.0.0.1:8765` không làm mất phiên / không làm hỏng callback TikTok.
- [ ] Đóng trình duyệt không tắt phần mềm; chỉ đóng console mới tắt.

---

## Ghi chú cho người lập checklist

Lần chạy đầu **hiện tại** trên SHA `496bc624` (trước khi cứng hoá RC) khác với kỳ vọng ở mục C: exe mặc định MOCK, tự mở mock, tự nạp giấy phép demo, không mở trình duyệt, không có wizard chào, mật khẩu lần đầu chỉ nằm im trong file, trang lỗi OAuth đang hiện câu chung `Đăng nhập TikTok thất bại. Hãy thử lại từ AdFlow.` Checklist này kiểm **bản RC sau khi coder làm xong brief** (`rc-coder-brief.md`). Nếu test sớm hơn, đánh dấu “chưa có onboarding” và đính kèm hành vi thật, đừng sửa checklist cho khớp bản cũ.
