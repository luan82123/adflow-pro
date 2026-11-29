# Worker phụ trên Cloudflare

- `adflow-dl.js` → Worker `adflow-dl` (https://adflow-dl.adflowpro.workers.dev): nơi tải file cài đặt.
  Binding KV `FILES` → namespace `adflow-files`. Biến `ALLOW` = JSON {"tên file": số byte}.
  PUT chỉ nhận đúng tên + kích thước trong `ALLOW`, không ghi đè file đã có. Không dùng secret.
  Đẩy file: workflow `.github/workflows/publish-release.yml` (lấy file từ nhánh `win-release`).

Máy chủ tài khoản (`adflow-account-v3`, `adflow-account-mac`) dùng mã trong `broker/` (bản đã deploy: `broker/dist-deploy-v2/worker-v3.min.mjs`) + D1.
