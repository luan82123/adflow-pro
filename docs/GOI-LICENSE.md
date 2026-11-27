# Gói giấy phép AdFlow Pro — ma trận tính năng bản RC

Tài liệu cho người bán và coder. Giá vẫn để “Liên hệ” (`docs/PRICING.md` chưa điền; trang `/license` cũng hiện “Liên hệ”). Giấy phép ký Ed25519, kiểm tra offline trên từng bản cài. Khoá riêng chỉ nằm trên máy người bán; exe chỉ có khoá công khai nhúng trong `license.py`.

Bản RC bán được gồm M1 (Budget Guard, nhật ký thao tác, kế hoạch xác nhận) và M2 (bật/tắt và đổi ngân sách hàng loạt). M3–M6 (nhân bản, dashboard nhiều TK, cảnh báo Telegram, v.v.) để bản cập nhật sau, nhưng **khoá tính năng đã chốt vẫn được ghi vào tầng** để license đã phát hành nhận thêm nhờ phép hợp nhất, không cần cấp lại.

---

## 1. Tầng hiện có trong `license.py`

Bốn gói, cộng dồn (gói trên gồm quyền gói dưới). `max_ad_accounts = 0` nghĩa là không giới hạn.

| Khoá tầng | Trần tài khoản (`TIER_ACCOUNT_CAP`) | `TIER_FEATURES` trên SHA `496bc624` (chưa cứng hoá RC) |
| --- | ---: | --- |
| `basic` | 5 | `oauth`, `accounts`, `bulk`, `wizard` |
| `pro` | không giới hạn | + `templates`, `unlimited_accounts` |
| `agency` | không giới hạn | + `asset_share`, `roles` |
| `ai` | không giới hạn | + `monitor` |

`NAV_FEATURES` hiện tại: `accounts`, `templates`, `jobs` ← `bulk`, `assets` ← `asset_share`, `monitor`. Settings và Gói & bản quyền luôn mở. **Chưa có** `bulk_edit`, `guard`, `log`, `alerts`, hay nav `campaigns`.

---

## 2. Ma trận bản RC (sau khi hợp nhất + bổ sung khoá)

Cột “Có trong giấy phép” là khoá `features` sau khi `check_license` hợp nhất. Cột “UI trong RC này” nói UI đã mở hay để bản sau.

| Tính năng | Khoá `features` | Basic | Pro | Agency | AI | UI trong RC này |
| --- | --- | :---: | :---: | :---: | :---: | --- |
| Đăng nhập TikTok (OAuth / broker) | `oauth` | ✓ | ✓ | ✓ | ✓ | Có. Bắt buộc trước khi đổi token qua broker. |
| Đồng bộ BC / tài khoản | `accounts` | ✓ (tối đa 5 TK) | ✓ không giới hạn | ✓ | ✓ | Có |
| Tạo chiến dịch hàng loạt, mapping, tác vụ | `bulk`, `wizard` | ✓ | ✓ | ✓ | ✓ | Có. Basic: **Dùng ngay**, không lưu mẫu. |
| Lưu mẫu chiến dịch | `templates` | — | ✓ | ✓ | ✓ | Có |
| Trần tài khoản không giới hạn | `unlimited_accounts` (hoặc `max_ad_accounts = 0`) | — | ✓ | ✓ | ✓ | Có. Basic: `Gói basic chỉ được thao tác tối đa 5 tài khoản quảng cáo.` |
| Budget Guard (min/max, cảnh báo thừa số, xác nhận lần 2) | `guard` | ✓ | ✓ | ✓ | ✓ | Có. **Mọi gói.** |
| Nhật ký thao tác (old → new, `request_id`) | `log` | ✓ | ✓ | ✓ | ✓ | Có. **Mọi gói** (trang `/changes` vẫn chỉ quản trị bản cài). |
| Bật/tắt và đổi ngân sách hàng loạt | `bulk_edit` | — | ✓ | ✓ | ✓ | Có. Route M2 gắn `@feature_required("bulk_edit")`. Nav `campaigns` khoá nếu thiếu. |
| Cảnh báo Telegram (TK khoá, chi tiêu bất thường) | `alerts` | — | — | ✓ | ✓ | **Chưa mở UI** (M6). Khoá đã có để khỏi cấp lại license. |
| Nhân bản / tạo nhiều TK từ preset | `multi_create` | — | ✓ | ✓ | ✓ | Bản sau (M3). |
| Dashboard nhiều TK, bộ lọc lưu | `dashboard_plus` | — | ✓ | ✓ | ✓ | Bản sau (M4). |
| Preset khung giờ (dayparting) | `dayparting_presets` | — | ✓ | ✓ | ✓ | Bản sau (M4). |
| Tài sản BC: thành viên, pixel, gán TK | `asset_share` | — | — | ✓ | ✓ | Có (sẵn). |
| Nhiều người dùng nội bộ (admin / staff / approver) | `roles` | — | — | ✓ | ✓ | Có (sẵn). Thiếu khoá thì: `Gói hiện tại không có nhiều người dùng.` |
| Giám sát luật, Telegram duyệt, dừng khẩn cấp | `monitor` | — | — | — | ✓ | Có (sẵn, gói AI). |

Giá đề xuất: để trống / “Liên hệ” cho đến khi chủ sản phẩm điền `docs/PRICING.md`.

---

## 3. Việc `check_license` phải hợp nhất thế nào (dòng 168)

### Hành vi hiện tại (SHA `496bc624`, `license.py` khoảng dòng 168)

```python
features = set(payload.get("features") or TIER_FEATURES.get(tier, []))
```

Đây **không** phải phép hợp nhất. Nếu payload đã có danh sách `features` (và `license_tool.py issue` **luôn** ghi danh sách này vào chữ ký) thì chỉ dùng đúng danh sách đã ký, **bỏ qua** tầng. Hệ quả: license Pro đã phát hành trước khi có `bulk_edit` sẽ **không** nhận `bulk_edit` dù code đã thêm khoá vào `TIER_FEATURES["pro"]`. Phải cấp lại toàn bộ license — không chấp nhận được khi bán.

Nhánh `or TIER_FEATURES.get(tier, [])` chỉ chạy khi `features` trống hoặc thiếu trong payload.

### Hành vi cần có (chỉ mở rộng, không thu hẹp)

Khi giấy phép đã xác minh chữ ký, chưa hết hạn, khớp máy:

```python
tier_features = set(TIER_FEATURES.get(tier, []))
payload_features = set(payload.get("features") or [])
features = payload_features | tier_features
```

- License không có `features` → nhận đủ tầng hiện tại (như cũ).
- License đã ký kèm danh sách cũ → **cộng** các khoá mới của đúng tầng (`guard`, `log`, `bulk_edit`, …). Không cần cấp lại.
- License có khoá **ngoài** tầng (người bán chủ động thêm) → giữ nguyên các khoá đó, rồi vẫn cộng tầng.
- `allows(feature)` vẫn là `self.valid and feature in self.features`.
- Trần `max_ad_accounts`: giữ như hiện tại (lấy trong payload; thiếu thì lấy `TIER_ACCOUNT_CAP[tier]`; `0` = không giới hạn). Không suy ra trần từ danh sách features, trừ thuộc tính `unlimited_accounts` đã có.

Gọi đúng chỗ: chỉ trong `check_license`, sau khi chữ ký hợp lệ. `LicenseResult.features` là tập đã hợp nhất. Không “vá” features ở `app.py`.

### `license_tool.py`

Hiện `--features` **thay thế** cả danh sách tầng, rồi ghi vào payload. Sau khi đổi `check_license`, danh sách tuỳ chọn này sẽ được **hợp nhất với tầng**, nên `--features` chỉ còn tác dụng **thêm** khoá, không còn cách cắt bớt quyền của tầng.

Việc cần làm:

- Đổi help text: `--features` là danh sách bổ sung, không phải danh sách thay thế.
- In ra tập features **sẽ có hiệu lực** (payload ∪ tầng) khi `inspect`, để người bán thấy đúng những gì khách nhận.
- Không đưa logic cắt quyền vào RC này. Nếu sau này cần thu hồi một khoá trên license đã ký, dùng danh sách thu hồi / cấp lại, không dựa vào `--features`.

---

## 4. Rủi ro cần biết

1. **Không cắt được quyền khỏi tầng bằng license đã ký.** Một license “Pro nhưng không cho bulk_edit” (nếu từng phát hành bằng `--features` thu hẹp) sẽ **mở lại** `bulk_edit` sau khi hợp nhất. Hiện `license_tool` mặc định ghi đủ tầng nên rủi ro này thấp, nhưng phải ghi nhận.
2. **Guard và nhật ký hiện chưa gắn khoá.** Trên SHA `496bc624`, Budget Guard và `/changes` không qua `feature_required`. Sau RC, gắn `guard` / `log` vào mọi tầng và gọi `allows("guard")` / `allows("log")` ở route tương ứng. Test: license không hợp lệ thì không dùng Guard để “lách”, và không ghi / xem nhật ký (trừ khi chưa kích hoạt thì vẫn phải xem được lý do trên trang giấy phép).
3. **Tầng lạ** (`tier` không có trong `TIER_FEATURES`): hợp nhất với tập rỗng, chỉ giữ `payload.features`. Không được ném exception trong `check_license` (luồng khách đang mở app). `features_for_tier()` khi phát hành vẫn được phép báo `Gói không tồn tại`.
4. **Gói Basic không có `bulk_edit`.** Menu Chiến dịch (hàng loạt) phải khoá và chuyển về trang giấy phép với câu `Gói hiện tại không có tính năng này. Mở trang Giấy phép để nâng cấp.`
5. Trang `license.html` đang dùng bảng tính năng cứng trong template (thiếu Guard, nhật ký, bulk_edit) và placeholder `ADFLOW-XXXX-XXXX-XXXX` (sai định dạng thật `adflow1.…`). `expires_at` đang để chuỗi rỗng. RC phải đưa bảng và ngày hết hạn khớp ma trận này.

---

## 5. Phát hành (máy người bán)

```bash
python license_tool.py issue --private C:\AdFlowKeys\prod\private.pem --tier pro --customer "Tên khách" --days 365 --installation-id <mã máy khách> --out license.adflow
```

`--installation-id` là bắt buộc khi ký bằng khoá sản xuất. `license_tool.py issue` từ chối và không ghi file nếu khoá riêng khớp khoá công khai nhúng mà thiếu mã máy. `--features` chỉ bổ sung khoá, không cắt quyền của tầng. `inspect` in tập đã hợp nhất (payload ∪ tầng).

Bản exe đóng gói (`sys.frozen`) từ chối giấy phép không gắn máy với câu `Giấy phép bán phải gắn với máy cài đặt này.` Đường dev/mock không đóng gói vẫn nhận giấy phép demo không gắn máy. Sandbox và Live khi chạy từ mã nguồn vẫn từ chối demo bằng câu `License demo chỉ dùng ở chế độ mock.`

Giấy phép trong `keys/demo-*.adflow` ký bằng khoá dev, chỉ được nhận khi MOCK — không đóng vào exe bán. `keys/dev_public.pem` không có trong spec bản bán.
