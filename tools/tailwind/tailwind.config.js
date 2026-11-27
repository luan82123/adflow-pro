// Biên dịch sẵn CSS thay cho static/js/tailwind.js (bản chạy trong trình duyệt, ~400KB, dịch lại CSS mỗi lần mở trang).
// Giữ đúng theme đang khai báo trong templates/base.html.
module.exports = {
  content: ["../../templates/**/*.html", "../../static/js/af-*.js", "../../*.py"],
  theme: {
    extend: {
      colors: { tiktok: { DEFAULT: "#E11D48", dark: "#BE123C", brand: "#FE2C55" }, ink: "#161823", canvas: "#F3F4F6" },
      fontFamily: { sans: ["Inter", "system-ui", "-apple-system", "Segoe UI", "sans-serif"] },
    },
  },
};
