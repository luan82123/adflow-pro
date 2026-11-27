# Mục tiêu quảng cáo và thiết lập hợp lệ

Nhãn trên giao diện là tiếng Việt. Giá trị gửi lên TikTok Marketing API v1.3 nằm trong cột enum. Smart+ (`/smart_plus/campaign/create/`) chỉ nhận `APP_PROMOTION`, `WEB_CONVERSIONS`, `LEAD_GENERATION`.

## Nhận thức

| Mục tiêu | Enum | Smart+ | promotion_type | optimization_goal | billing_event | bid_type | Placement | Ngân sách | Pixel |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Tiếp cận | `REACH` | Không | `WEBSITE` | `REACH` | `CPM` | `BID_TYPE_NO_BID`, `BID_TYPE_CUSTOM` | TikTok, Pangle | Ngày hoặc trọn đời | Ẩn |
| Tiếp cận và tần suất | `RF_REACH` | Không | `WEBSITE` | `REACH` | `CPM` | `BID_TYPE_CUSTOM` | Chỉ TikTok | Chỉ `BUDGET_MODE_TOTAL`, bắt buộc ngày kết thúc | Ẩn |

## Cân nhắc

| Mục tiêu | Enum | Smart+ | promotion_type | optimization_goal | billing_event | bid_type | Pixel |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Lưu lượng truy cập | `TRAFFIC` | Không | `WEBSITE`, `APP_ANDROID`, `APP_IOS` | `CLICK` → `CPC`; `TRAFFIC_LANDING_PAGE_VIEW` → `OCPM` | Theo goal | `BID_TYPE_NO_BID`, `BID_TYPE_CUSTOM` | Tuỳ chọn |
| Lượt xem video | `VIDEO_VIEWS` | Không | `WEBSITE` | `ENGAGED_VIEW`, `ENGAGED_VIEW_FIFTEEN` | `CPV` | Cả hai | Ẩn |
| Tương tác cộng đồng | `ENGAGEMENT` | Không | Không gửi (follower / profile) | `FOLLOWERS` → `OCPM`; `PROFILE_VIEWS` → `CPC` | Theo goal | Cả hai | Ẩn |
| Quảng bá ứng dụng | `APP_PROMOTION` | Có | `APP_ANDROID`, `APP_IOS` | `INSTALL`, `IN_APP_EVENT`, `VALUE` → `OCPM`; `CLICK` → `CPC` | Theo goal | `VALUE` chỉ `BID_TYPE_NO_BID` | Ẩn |
| Khách hàng tiềm năng | `LEAD_GENERATION` | Có | `LEAD_GENERATION` | `LEAD_GENERATION`, `CONVERT` → `OCPM` | `OCPM` | Cả hai | Tuỳ chọn; bắt buộc nếu `EXTERNAL_WEBSITE` |

`app_promotion_type`: `APP_INSTALL`, `APP_RETARGETING`.

## Chuyển đổi

| Mục tiêu | Enum | Smart+ | Ghi chú API | Pixel |
| --- | --- | --- | --- | --- |
| Chuyển đổi website | `WEB_CONVERSIONS` | Có | `sales_destination`: `WEBSITE`, `APP`, `WEB_AND_APP`. Goal `CONVERT`/`VALUE` → `OCPM`; `CLICK` → `CPC` | Bắt buộc |
| Bán sản phẩm | `PRODUCT_SALES` | Không | `campaign_product_source`: `CATALOG` hoặc `STORE`. `promotion_type`: `WEBSITE`, `VIDEO_SHOPPING`, `LIVE_SHOPPING` | Bắt buộc khi `CATALOG`. Ẩn khi `STORE` / TikTok Shop |
| GMV Max | `GMV_MAX` | Không | Không phải objective đấu giá. `POST /campaign/gmv_max/create/` với `shopping_ads_type` `PRODUCT` hoặc `LIVE`, ngân sách ngày. Không tạo nhóm/quảng cáo riêng | Ẩn |

`VALUE` không dùng `BID_TYPE_CUSTOM` trong ma trận này (đấu giá theo giá trị / ROAS nằm ở `deep_bid_type`, chưa mở trên form).

## Quyết định v1.3 (để UX đồng bộ)

1. Billing: `REACH` và `RF_REACH` tính `CPM`. `LEAD_GENERATION` tính `OCPM`. `PRODUCT_SALES`: `CONVERT`/`VALUE` → `OCPM`, `CLICK` → `CPC`. `APP_PROMOTION`: `INSTALL`/`IN_APP_EVENT`/`VALUE` → `OCPM`, `CLICK` → `CPC`. Smart+ chỉ nhận `OCPM` hoặc `CPC`, và ba mục tiêu Smart+ khớp quy tắc đó.
2. `placement=tiktok_pangle` map thành `PLACEMENT_TIKTOK` + `PLACEMENT_PANGLE`. Với REACH, Pangle được phép, không bắt buộc. Chỉ TikTok vẫn hợp lệ.
3. GMV Max là `POST /campaign/gmv_max/create/`. `roas_bid` bắt buộc (`deep_bid_type=VO_MIN_ROAS`, `optimization_goal=VALUE`). Không cần chọn từng sản phẩm: PRODUCT gửi `product_specific_type=ALL` và `product_video_specific_type=AUTO_SELECTION`. LIVE cần đúng một identity TikTok của Shop, lấy lúc chạy. `store_authorized_bc_id` lấy từ BC của tài khoản.
4. `WEB_CONVERSIONS` với `sales_destination` `APP` hoặc `WEB_AND_APP` bắt buộc `app_id`. `APP` gửi `app_id` trên nhóm; `WEB_AND_APP` gửi `app_config`. Smart+ với `APP` còn bật catalog.
5. Reach & Frequency không tạo bằng ad group đấu giá. Trước khi book, job gọi `POST /rf/inventory/estimate/` (`FIXED_BUDGET`, `frequency` + `frequency_schedule=7`, cửa sổ giờ VN đổi sang UTC) rồi `POST /adgroup/rf/create/` với impression/reach ước tính. Không có bước ước tính riêng trên form.
6. Mỗi nhóm quảng cáo tối đa 50 nội dung (`ad_text`). `validate()` từ chối spec dài hơn và không tạo job.
