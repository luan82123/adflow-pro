# Hướng dẫn sử dụng AdFlow Pro

Tài liệu này dành cho nhân viên agency dùng bản AdFlow Pro trên Windows. AdFlow Pro là phần mềm trên máy bạn (một file `.exe`), dùng để đăng nhập TikTok for Business, tạo chiến dịch hàng loạt, canh ngân sách và bật/tắt nhiều chiến dịch cùng lúc.

Nếu cần hỗ trợ, liên hệ: **Zalo 0775434989**. Khi gửi nhờ hỗ trợ, hãy kèm mã lỗi TikTok và `request_id` (nếu có), **không gửi** mật khẩu, file giấy phép, App Secret hay token.

---

## 1. Cài đặt file exe và cảnh báo SmartScreen

AdFlow Pro không cần cài Python và không có trình cài đặt. Bạn chỉ cần nhận file `AdFlowPro.exe` từ người bán, lưu vào một thư mục dễ nhớ (ví dụ `Documents\AdFlowPro`) rồi chạy.

### Cảnh báo “Windows protected your PC” / “Windows đã bảo vệ máy tính của bạn”

Lần đầu mở file, Windows có thể hiện cửa sổ SmartScreen màu xanh hoặc xám, bảo rằng Windows đã chặn ứng dụng không được nhận diện.

Làm lần lượt:

1. Bấm **More info** (bản tiếng Việt: **Thông tin thêm**).

   ![Ảnh minh hoạ: hộp thoại SmartScreen “Windows đã bảo vệ máy tính của bạn”, số 1 khoanh vào liên kết “Thông tin thêm”](img/smartscreen-1.png)

2. Bấm **Run anyway** (bản tiếng Việt: **Vẫn chạy**). Dòng “Nhà phát hành: Không xác định” là bình thường với AdFlow.

   ![Ảnh minh hoạ: sau khi bấm “Thông tin thêm”, hộp thoại hiện “Nhà phát hành: Không xác định”, số 2 khoanh vào nút “Vẫn chạy”](img/smartscreen-2.png)

*Hai ảnh trên là ảnh minh hoạ; giao diện thật trên máy bạn có thể khác đôi chút.*

**Vì sao hiện cảnh báo này?** File exe chưa được ký bằng chứng chỉ Authenticode (chứng chỉ trả phí của Microsoft). SmartScreen cảnh báo với mọi chương trình mới, chưa có chữ ký số, để giảm rủi ro phần mềm lạ. Đây là cảnh báo của Windows, không phải lỗi của AdFlow. Người bán đã chọn không mua chứng chỉ này ở bản đầu; sau khi nhiều máy chạy phần mềm, cảnh báo có thể thưa dần.

Antivirus đôi khi cũng cách ly file exe. Nếu Windows Defender đưa file vào “Quarantine”, hãy khôi phục rồi thêm thư mục chứa `AdFlowPro.exe` vào danh sách cho phép (exclusion), rồi chạy lại.

Cửa sổ đen (console) sẽ mở và giữ phần mềm chạy. **Đừng đóng cửa sổ này** khi đang dùng. Mở trình duyệt tới:

`http://localhost:8765`

Dùng đúng chữ `localhost`, không dùng `127.0.0.1` (TikTok không nhận địa chỉ đó khi đăng nhập). Nếu cổng 8765 đang bị chương trình khác chiếm, AdFlow sẽ không mở được; đóng chương trình kia hoặc hỏi người bán cách đổi cổng.

---

## 2. Lần chạy đầu

Ở lần chạy đầu trên một máy mới, AdFlow sẽ dẫn bạn qua vài bước ngắn (có thể bỏ qua, rồi quay lại sau trong **Gói & bản quyền** và **Cài đặt**):

1. Màn hình chào.
2. Dán hoặc kích hoạt giấy phép.
3. Đặt mật khẩu quản trị (tài khoản nội bộ của bản cài trên máy này, không phải tài khoản TikTok).
4. Bấm **Đăng nhập TikTok for Business** để kết nối.
5. Xong, vào trang Tài khoản quảng cáo.

### Tài khoản nội bộ

- Email mặc định: `admin@adflow.local` (trừ khi người bán đã đặt email khác).
- Lần chạy đầu, nếu chưa có mật khẩu quản trị, AdFlow mở `/welcome` để bạn tự đặt. Mật khẩu cần **ít nhất 10 ký tự**, có cả chữ và số, và không trùng email. Ở chế độ chạy thật (Live), `Adflow@123` **không dùng được**. Phần mềm chỉ lưu chuỗi băm, không ghi mật khẩu ra file.

### Đặt lại mật khẩu quản trị

Bản cài cũ vẫn đăng nhập bằng mật khẩu mặc định, hoặc bạn không còn nhớ mật khẩu, thì đóng cửa sổ AdFlow rồi chạy trên chính máy đó:

`AdFlowPro.exe --reset-admin-password`

Nếu đang chạy từ mã nguồn: `python app.py --reset-admin-password`.

Lệnh không mở trình duyệt. Có hơn một quản trị thì nó hỏi email. Mật khẩu mới nhập hai lần, cùng quy tắc 10 ký tự như `/welcome`, và không được là `Adflow@123`. Màn hình chỉ báo thành công hoặc thất bại, không in mật khẩu. Phiên đăng nhập cũ hết hiệu lực.

Sau khi đăng nhập, bạn có thể bật xác thực hai lớp (2FA) trong Cài đặt: quét mã QR bằng Google Authenticator, Microsoft Authenticator hoặc 1Password, rồi nhập mã OTP.

**Đăng xuất** trên thanh trên cùng chỉ đăng xuất tài khoản nội bộ, không ngắt kết nối TikTok. **Ngắt kết nối TikTok** (chỉ quản trị) mới xoá token trên máy này; quảng cáo đang chạy trên TikTok không bị dừng.

---

## 3. Nhập hoặc kích hoạt giấy phép

Mở **Gói & bản quyền** trên menu trái.

1. Dán **toàn bộ** mã giấy phép người bán gửi cho bạn. Mã bắt đầu bằng `adflow1.` rồi đến hai đoạn dài. Dán nguyên chuỗi, không thêm khoảng trắng hay xuống dòng.
2. Bấm **Kích hoạt**.

Giấy phép gắn với máy này (mã máy hiện trên trang, gọi là `installation_id`). Đổi máy thì phải xin người bán cấp lại giấy phép cho mã máy mới.

Thông báo bạn có thể gặp:

| Thông báo (đúng chữ trong phần mềm) | Việc cần làm |
| --- | --- |
| `Chưa có giấy phép.` | Dán mã rồi bấm Kích hoạt. |
| `Định dạng giấy phép không đúng.` | Kiểm tra đã copy đủ chuỗi, bắt đầu bằng `adflow1.`. |
| `Chữ ký giấy phép không hợp lệ.` | Mã bị cắt, sửa, hoặc không phải giấy phép do người bán phát hành. Xin gửi lại file/mã gốc. |
| `Giấy phép đã hết hạn.` | Liên hệ người bán để gia hạn. |
| `Giấy phép không khớp máy cài đặt này.` | Giấy phép đang gắn máy khác. Gửi người bán mã máy hiện trên trang để cấp lại. |
| `License demo chỉ dùng ở chế độ mock.` | Đây là giấy phép dùng thử nội bộ, không dùng được khi chạy với TikTok thật. Xin giấy phép sản xuất. |
| `Đã kích hoạt gói {tên gói}.` | Thành công. |
| `Gói hiện tại không có tính năng này. Mở trang Giấy phép để nâng cấp.` | Tính năng bạn vừa mở (ví dụ sửa ngân sách hàng loạt) không nằm trong gói đang dùng. Liên hệ người bán để nâng cấp. |
| `Gói basic chỉ được thao tác tối đa 5 tài khoản quảng cáo.` | Gói Basic giới hạn 5 tài khoản mỗi lần chọn. Bỏ bớt tài khoản, hoặc nâng lên Pro trở lên. |
| `Chưa có giấy phép hợp lệ.` | Chưa kích hoạt, hoặc giấy phép không còn hiệu lực. |

Gói Basic / Pro / Agency / AI khác nhau ở số tài khoản, mẫu chiến dịch, tài sản Business Center, giám sát và một số thao tác hàng loạt. Xem bảng trong trang **Gói & bản quyền**, hoặc hỏi người bán.

---

## 4. Kết nối TikTok bằng nút đăng nhập

Khách hàng **không cần** App ID hay App Secret. AdFlow dùng ứng dụng TikTok dùng chung; bạn chỉ bấm đăng nhập.

1. Vào **Tài khoản quảng cáo**.
2. Ở khung **Kết nối Business Center**, bấm **Đăng nhập TikTok for Business**.
3. Trình duyệt mở trang TikTok. Đăng nhập bằng Gmail/tài khoản của Business Center, tick các tài khoản / Business Center cần dùng, rồi xác nhận.
4. TikTok đưa bạn trở lại AdFlow. Khi thành công, bạn thấy: `Đã kết nối TikTok.`

Muốn thêm Business Center khác: đăng xuất TikTok trên trình duyệt, rồi đăng nhập bằng Gmail khác và bấm kết nối lại.

Sau khi kết nối, bấm **Đồng bộ** (hoặc **Làm mới**) để kéo danh sách Business Center và tài khoản quảng cáo. Thành công sẽ hiện: `Đã đồng bộ Business Center và tài khoản quảng cáo.`

### Nếu nút đăng nhập bị tắt hoặc báo chưa cấu hình

- `Bản AdFlow này chưa được cấu hình đầy đủ nên chưa đăng nhập được. Vui lòng liên hệ người bán.` — bản exe chưa được gắn sẵn kênh đăng nhập dùng chung. Liên hệ người bán.
- `Nhập App ID trong Cài đặt trước khi kết nối.` — bản này đang ở chế độ dùng App riêng. Chỉ điền App ID / Secret nếu người bán hướng dẫn rõ. Bản bán thông thường không cần bước này.
- `Chưa cấu hình App Secret.` — thiếu Secret ở chế độ App riêng. Liên hệ người bán, đừng tự điền bừa.
- `Sandbox không đổi token bằng OAuth. Dán access token tạo ở developer portal.` — chỉ bản dev/test. Bản bán ra không còn Sandbox: TikTok ngừng tài khoản Sandbox.

---

## 5. Tạo chiến dịch

Luồng ngắn:

1. Ở **Tài khoản quảng cáo**, tick các tài khoản cần chạy, rồi sang bước tạo.
2. Mở **Mẫu chiến dịch** (gói Pro trở lên được lưu mẫu) hoặc bấm **+ Tạo mẫu mới** / **Dùng ngay**.
3. Điền mục tiêu, ngân sách, nội dung, pixel (nếu cần)… Mỗi nhóm quảng cáo tối đa **50 nội dung** quảng cáo (mỗi dòng một nội dung). Vượt mức thì bước lưu hoặc **Dùng ngay** sẽ báo lỗi và không tạo lệnh.
4. Ở bước mapping, kiểm tra pixel / sự kiện / danh tính đã được gán đúng cho từng tài khoản.
5. Bấm **Kiểm tra trước (không tạo gì)** để xem AdFlow sẽ gửi gì. Chưa có chiến dịch nào được tạo ở bước này.
6. Nếu ổn, bấm **Tạo thật**. Bạn sẽ thấy `Đã chạy tạo chiến dịch thật.`
7. Theo dõi tiến độ ở **Lịch sử chạy** / **Tác vụ**. Có thể xuất CSV, chạy lại tài khoản lỗi, hoặc huỷ lượt đang chờ.

Gói Basic không lưu mẫu vào thư viện: bấm **Dùng ngay**, rồi tick tài khoản ở bước chọn.

Nên chạy **Kiểm tra trước** trên ít nhất một tài khoản trước khi tạo hàng loạt trên tài khoản thật.

---

## 6. Budget Guard và xác nhận lần 2

Budget Guard chặn hoặc cảnh báo khi ngân sách bất thường, trước khi AdFlow gọi TikTok.

Quản trị đặt ngưỡng trong **Cài đặt**:

- **Ngân sách tối thiểu hằng ngày** theo tiền tệ và cấp (chiến dịch CBO / nhóm quảng cáo). Mặc định theo bảng TikTok: USD/GBP 50 (chiến dịch) và 20 (nhóm); VND 500.000 / 200.000.
- **Budget Guard**: trần ngân sách ngày (mặc định VND 50.000.000; USD/GBP/EUR 2.000) và **hệ số cảnh báo** (mặc định 5 — cảnh báo khi số mới gấp từ 5 lần mức cũ hoặc mức trung vị).

Khi tạo chiến dịch hoặc đổi ngân sách:

- **Chặn** (không chạy được, không có cách bỏ qua): số không hợp lệ, dưới mức tối thiểu, trên trần, hoặc chưa có cấu hình cho đúng loại tiền.
- **Cảnh báo**: số mới lớn bất thường (thừa số 0, tăng đột biến). AdFlow hiện ô **Xác nhận lần 2**. Phải đánh dấu xác nhận (và nhập lại số được yêu cầu, nếu có) rồi mới chạy.

Các câu bạn sẽ thấy (đúng chữ trong phần mềm):

- `Ngân sách phải là số hữu hạn lớn hơn 0.`
- `Chưa cấu hình Budget Guard cho {tiền tệ}.`
- `Ngân sách {số} {tiền tệ} thấp hơn mức tối thiểu {mức}.`
- `Ngân sách {số} {tiền tệ} vượt trần {mức}.`
- `Ngân sách mới gấp {hệ số} lần mức cũ.`
- `Ngân sách mới gấp {hệ số} lần mức trung vị của các tài khoản cùng lượt.`
- `Có cảnh báo Budget Guard. Đánh dấu xác nhận lần 2 trước khi chạy.`
- `Cần xác nhận lần 2.`

Nếu xác nhận lần 2 sai hoặc thiếu, lệnh **không chạy** và kế hoạch xem trước vẫn dùng được (trong khoảng 10 phút). Hết hạn hoặc đã dùng thì phải xem trước lại: `Kế hoạch không dùng được.`

---

## 7. Bật/tắt hàng loạt và đổi ngân sách hàng loạt

Menu **Chiến dịch** (gói Pro trở lên) cho phép chọn nhiều chiến dịch hoặc nhóm quảng cáo, rồi bật, tắt, hoặc đổi ngân sách trong một lần.

1. Mở danh sách, lọc theo tài khoản / Business Center / trạng thái nếu cần. Bấm làm mới khi muốn lấy số mới từ TikTok.
2. Tick các dòng (tối đa 200).
3. Chọn thao tác: bật, tắt, hoặc đổi ngân sách (đặt số cố định, tăng %, hoặc giảm %).
4. Xem trước: cột Cũ → Mới, kết quả Guard, và các ghi chú (ví dụ đã ở đúng trạng thái, hoặc không sửa được).
5. Xác nhận. Nếu có cảnh báo Guard, hoàn tất xác nhận lần 2.
6. Xem kết quả từng dòng. Dòng lỗi có thể **Thử lại** (tạo kế hoạch xem trước mới). Dòng chưa rõ kết quả (`ambiguous`) thì **không** bấm thử lại — hãy đối soát trên TikTok Ads Manager, hoặc xem Nhật ký thao tác.

Lưu ý quan trọng:

- **Đổi ngân sách hàng ngày** (và ngân sách ngày linh hoạt) **có hiệu lực khoảng 00:00 ngày hôm sau theo múi giờ của tài khoản quảng cáo**. Ngân sách trọn đời (lifetime) có hiệu lực ngay. Tránh sửa ngân sách trong khoảng 23:55–00:00 giờ của tài khoản.
- Không đặt một số tiền cố định khi danh sách đang lẫn nhiều loại tiền tệ. Hãy lọc một tài khoản, hoặc dùng đổi theo %.
- Đổi theo % được kẹp trong khoảng +1000% đến −99%, rồi vẫn qua Budget Guard.
- Không bật được chiến dịch của tài khoản đang DIE (không hoạt động).
- Không sửa ngân sách Smart+. Chiến dịch không gom ngân sách (không CBO) thì ngân sách nằm ở cấp nhóm: `Ngân sách ở cấp nhóm quảng cáo`.
- Không có nút xoá chiến dịch trong màn này. Quảng cáo trên TikTok không bị xoá khi bạn tắt.
- Nếu công tắc ghi trên tài khoản thật tắt quá 24 giờ, quảng cáo đang chờ được bật lại vẫn tắt và hiện là enable-stuck.

---

## 8. Nhật ký thao tác

Menu **Nhật ký thao tác** (quản trị) ghi mỗi lần Guard chặn hoặc TikTok trả lời: thời điểm, tài khoản, trường, giá trị cũ → mới, kết quả, lý do Guard, và `request_id` của TikTok.

Kết quả thường gặp: `planned`, `blocked`, `success`, `error`, `ambiguous`.

Lọc theo tài khoản, kết quả, khoảng ngày. Có thể **Xuất CSV**. Nhật ký **không chứa token**. Dữ liệu cũ được dọn định kỳ (giữ khoảng 180 ngày hoặc tối đa 20.000 dòng).

Khi nhờ hỗ trợ, gửi dòng nhật ký (kèm `request_id`), không gửi file dữ liệu hay giấy phép.

---

## 9. Lỗi thường gặp và thiếu quyền

Luôn đọc hết câu thông báo trên màn hình. Với lỗi TikTok, phần mềm thường thêm `Mã hỗ trợ:` kèm mã số và `request_id=…`. Gửi nguyên dòng này cho người hỗ trợ.

### Thiếu quyền (mã 40001)

Tài khoản TikTok đang kết nối chưa đủ quyền Admin hoặc chưa được gán tài khoản. Cách xử lý chung: nhờ **chủ Business Center** cấp quyền Admin hoặc gán tài khoản quảng cáo, rồi bấm **Kết nối lại TikTok** và tick lại các tài khoản.

| Thông báo (rút từ phần mềm; {tên} là tên Business Center hoặc tài khoản) | Việc cần làm |
| --- | --- |
| `Không đọc được thành viên của Business Center {tên}. Tài khoản TikTok đang kết nối chưa có quyền Admin ở Business Center này, nên không có quyền xem thành viên. Hãy nhờ chủ Business Center cấp quyền Admin, rồi bấm Kết nối lại TikTok.` | Nhờ cấp Admin, kết nối lại. |
| `Không đọc được tài khoản của Business Center {tên}. Tài khoản TikTok đang kết nối chưa có quyền Admin ở Business Center này. Hãy nhờ chủ Business Center cấp quyền Admin hoặc gán tài khoản quảng cáo, rồi bấm Kết nối lại TikTok và tick các tài khoản.` | Nhờ cấp Admin hoặc gán TKQC, kết nối lại, tick đủ tài khoản. |
| `Không đọc được Business Center. Tài khoản TikTok đang kết nối chưa có quyền xem danh sách Business Center. Hãy nhờ chủ Business Center cấp quyền Admin, rồi bấm Kết nối lại TikTok và tick các tài khoản.` | Nhờ cấp Admin, kết nối lại. |
| `Không đọc được chi tiết tài khoản {tên}. Tài khoản TikTok đang kết nối chưa có quyền đọc các tài khoản này. Hãy nhờ chủ Business Center gán tài khoản quảng cáo, rồi bấm Kết nối lại TikTok và tick các tài khoản.` | Nhờ gán đúng TKQC, kết nối lại, tick đủ. |
| `Không đọc được pixel hoặc danh tính của {tên}. Tài khoản TikTok đang kết nối chưa có quyền trên tài khoản này. Hãy nhờ chủ Business Center cấp quyền hoặc gán tài khoản quảng cáo, rồi bấm Kết nối lại TikTok và tick các tài khoản.` | Nhờ cấp quyền/gán TK, kết nối lại. |
| `Identity …: Không có quyền truy cập tài khoản TikTok (40001).` | Danh tính (identity) không thuộc tài khoản đang chọn. Đổi identity hoặc nhờ cấp quyền. |
| `Bạn không có quyền thực hiện thao tác này.` | Tài khoản nội bộ của bạn (nhân viên / người duyệt) không đủ quyền. Nhờ quản trị bản cài. |

### Token / kết nối

| Thông báo | Việc cần làm |
| --- | --- |
| `Chưa kết nối TikTok.` / `Chưa kết nối TikTok. Không gửi request.` | Bấm **Đăng nhập TikTok for Business**. |
| `… Token TikTok không dùng được hoặc không đúng môi trường. Hãy bấm Kết nối lại TikTok.` | Kết nối lại. Bản dev/test: token Sandbox và Live lưu riêng. Bản bán ra không còn Sandbox. |
| `Token không khớp chế độ đang chạy. Không gửi request.` | Chuyển đúng chế độ hoặc kết nối lại ở chế độ hiện tại. |
| `State OAuth không khớp. Hãy bấm Kết nối TikTok lại.` | Phiên đăng nhập TikTok hết hạn hoặc bị mở hai lần. Bấm kết nối lại, hoàn tất trong một cửa sổ. |
| `Mã đăng nhập hoặc state không hợp lệ.` | Bấm kết nối lại từ AdFlow, đừng dùng lại đường link cũ. |
| `Đăng nhập TikTok thất bại. Hãy thử lại từ AdFlow.` | Thử lại từ nút trong AdFlow. Nếu vẫn lỗi, mở phần “Thông tin kỹ thuật” trên trang lỗi (nếu có) rồi gửi cho hỗ trợ. |
| `Đồng bộ thất bại: …` / `Đồng bộ sau OAuth thất bại: …` | Đã đăng nhập nhưng kéo danh sách thất bại. Đọc phần còn lại của câu (thường là thiếu quyền). Có thể vào Tài khoản và bấm Đồng bộ lại. |

Mã token thường gặp: `40102`, `40104`, `40105`, `40115`. `40105` có thể là token sai hoặc đang gọi nhầm môi trường.

### Đăng nhập nội bộ

| Thông báo | Việc cần làm |
| --- | --- |
| `Sai email hoặc mật khẩu.` | Kiểm tra Caps Lock, hoặc đặt lại bằng `AdFlowPro.exe --reset-admin-password`. Xem mục Đặt lại mật khẩu quản trị. |
| `Mật khẩu mặc định không dùng được ngoài chế độ mock.` | Đừng dùng `Adflow@123` khi chạy thật. Chạy `AdFlowPro.exe --reset-admin-password`. Xem mục Đặt lại mật khẩu quản trị. |
| `Nhập mã 2FA.` / `Mã 2FA không đúng.` / `OTP chưa đúng.` | Mở ứng dụng xác thực, nhập mã đang hiện (máy đừng lệch giờ quá ~30 giây). |
| `Mật khẩu hiện tại không đúng.` | Khi đổi mật khẩu, ô mật khẩu cũ chưa đúng. |
| `Mật khẩu cần ít nhất 10 ký tự.` | Mật khẩu mới cần ít nhất 10 ký tự, có cả chữ và số, và không trùng email. |

Đăng nhập sai quá 8 lần trong 5 phút từ cùng một máy có thể bị chặn tạm (mã HTTP 429). Đợi vài phút rồi thử lại.

### Tạo chiến dịch và tác vụ

| Thông báo | Việc cần làm |
| --- | --- |
| `Chưa chọn tài khoản.` / `Không có tài khoản nào sẵn sàng` | Tick tài khoản còn hoạt động rồi thử lại. |
| `Không còn mẫu nháp. Hãy tạo lại từ wizard. Không có chiến dịch nào được tạo.` | Mẫu tạm đã mất. Tạo lại từ wizard, đừng bấm lại lệnh cũ. |
| `Mẫu nháp đã được dùng để tạo thật. Không tạo thêm chiến dịch.` | Lượt này đã chạy thật. Tạo lượt mới nếu cần thêm. |
| `Không có tài khoản đạt kiểm tra.` | Sửa các dòng lỗi ở bước Kiểm tra trước. |
| `Đang dừng khẩn cấp. Quản trị phải bỏ chặn trước khi tạo chiến dịch.` | Quản trị bỏ dừng khẩn cấp rồi mới chạy. |
| `Đang chờ request trước đó trên TikTok. Chưa tạo thêm.` | Đợi lệnh trước xong, rồi chạy lại nếu cần. |
| `Đã huỷ lượt chạy. Lượt này sẽ không tự tạo tiếp.` | Chủ động huỷ. Muốn chạy tiếp thì tạo lượt mới. |

### Khác

| Thông báo | Việc cần làm |
| --- | --- |
| `Không tạo hoặc ghi được thư mục dữ liệu {đường dẫn}. Chọn thư mục khác bằng ADFLOW_DATA.` | Máy không cho ghi vào thư mục dữ liệu (quyền Windows, ổ đĩa đầy, hoặc thư mục bị chặn). Liên hệ người bán hoặc IT. |
| `Phản hồi TikTok không đúng dạng.` / `Phản hồi TikTok không phải JSON` | Lỗi đường truyền hoặc phía TikTok. Thử lại sau; nếu lặp lại, gửi hỗ trợ kèm thời điểm. |
| `TikTok giới hạn QPS.` | Xem mục 10 bên dưới. |

---

## 10. Thông báo giới hạn tốc độ 5 phút

Khi nhiều người cùng dùng AdFlow (chung một ứng dụng TikTok), TikTok có thể tạm khoá lệnh nếu gọi quá nhanh. Mã thường gặp: `40100` hoặc `40016`.

Thông báo:

**`TikTok đang giới hạn tốc độ của app, thử lại sau 5 phút`**

Việc cần làm: **đợi khoảng 5 phút**, rồi thao tác lại. **Đừng** bấm Kết nối lại TikTok — việc đó không gỡ được khoá tốc độ và còn làm chậm thêm. Cũng đừng mở nhiều bản AdFlow rồi bấm đồng bộ cùng lúc.

Mã `40133` là giới hạn theo từng tài khoản quảng cáo, không phải khoá cả ứng dụng. Đợi rồi thử lại đúng tài khoản đó.

---

## 11. Dữ liệu lưu ở đâu và cách sao lưu

Bản exe **không** ghi vào thư mục tạm khi giải nén. Toàn bộ dữ liệu của bạn nằm ở:

```
%LOCALAPPDATA%\AdFlowPro\data
```

Đường dẫn đầy đủ cũng hiện trong **Cài đặt → Dữ liệu trên máy**. Thường là:

`C:\Users\<tên đăng nhập Windows>\AppData\Local\AdFlowPro\data`

Trong thư mục này có cơ sở dữ liệu (`adflow.db`), giấy phép, mã máy, token TikTok đã mã hoá, mật khẩu lần đầu, video tải lên, và các file khoá. **Không gửi** thư mục này cho người lạ.

### Sao lưu

1. Thoát AdFlow (đóng cửa sổ console hoặc tắt phần mềm).
2. Copy cả thư mục `AdFlowPro` trong `%LOCALAPPDATA%` sang ổ USB hoặc chỗ sao lưu của công ty.
3. Khi khôi phục trên **cùng một máy Windows, cùng tài khoản người dùng**: thoát AdFlow, thay lại thư mục này, rồi mở phần mềm.

Giấy phép gắn với mã máy lưu trong thư mục dữ liệu. Xoá thư mục này rồi cài lại có thể mất mã máy cũ — giấy phép cũ sẽ báo `Giấy phép không khớp máy cài đặt này.` Hãy sao lưu trước khi dọn máy.

Có thể đặt thư mục khác bằng biến môi trường `ADFLOW_DATA` (nhờ IT / người bán nếu cần).

---

## 12. Gỡ phần mềm

AdFlow Pro không có mục trong “Apps & features” của Windows.

1. Thoát phần mềm (đóng cửa sổ console).
2. Xoá file `AdFlowPro.exe`.
3. Nếu muốn xoá hết dữ liệu, giấy phép và kết nối TikTok trên máy này: xoá cả thư mục `%LOCALAPPDATA%\AdFlowPro`.

Chỉ xoá file exe thì dữ liệu và giấy phép vẫn còn; lần cài lại trên cùng máy vẫn dùng được giấy phép cũ.

Ngắt kết nối TikTok trong phần mềm chỉ xoá token trên máy, không xoá chiến dịch trên TikTok và không gỡ file exe.

---

## 13. Liên hệ hỗ trợ

**Zalo 0775434989**

Khi gửi, hãy nêu: việc bạn đang làm, thời điểm (giờ Việt Nam, UTC+7), gói giấy phép, và nguyên văn thông báo (kèm `Mã hỗ trợ` / `request_id` nếu có). Không gửi mật khẩu, token, App Secret, hay toàn bộ thư mục dữ liệu.
