/* AdFlow Pro bản desktop (cửa sổ WebView2).
 * Chỉ chạy khi có window.pywebview. Trong trình duyệt thường file này không làm gì.
 * Đăng nhập TikTok mở bằng trình duyệt của máy: ở đó khách đã đăng nhập sẵn TikTok/Google,
 * và trang đăng nhập Google không cho chạy trong cửa sổ nhúng. */
(function () {
  'use strict';
  var AUTH_PATHS = { '/auth': 1, '/login/tiktok': 1 };
  var POLL_MS = 3000, MAX_MS = 15 * 60 * 1000;

  function api() { return window.pywebview && window.pywebview.api; }
  function csrf() {
    var el = document.querySelector('input[name=csrf]');
    return el ? el.value : '';
  }
  function notice(text, kind) {
    var box = document.getElementById('af-desktop-notice');
    if (!box) {
      box = document.createElement('div');
      box.id = 'af-desktop-notice';
      box.setAttribute('role', 'status');
      box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:9999;max-width:420px;padding:12px 14px;' +
        'border-radius:8px;font-size:14px;line-height:1.45;box-shadow:0 6px 24px rgba(0,0,0,.18);background:#fff;border:1px solid #e5e7eb;color:#161823';
      document.body.appendChild(box);
    }
    box.style.borderColor = kind === 'error' ? '#fca5a5' : (kind === 'ok' ? '#86efac' : '#e5e7eb');
    box.textContent = text;
  }
  function status() {
    return fetch('/api/desktop/connect-status', { credentials: 'same-origin', cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); });
  }
  function waitForResult(before) {
    var started = Date.now();
    var timer = setInterval(function () {
      if (Date.now() - started > MAX_MS) { clearInterval(timer); notice('Chưa nhận được kết quả từ TikTok. Bấm đăng nhập lại nếu cần.', 'error'); return; }
      status().then(function (d) {
        if (!d || !(d.at > before)) return;
        clearInterval(timer);
        if (d.state === 'success') {
          notice('Đã kết nối TikTok' + (d.account_count ? ' (' + d.account_count + ' tài khoản)' : '') + '. Đang tải lại…', 'ok');
          setTimeout(function () { location.reload(); }, 800);
        } else {
          notice('Đăng nhập TikTok chưa thành công. Xem chi tiết trên trình duyệt rồi thử lại.', 'error');
        }
      }).catch(function () { /* thử lại ở lượt sau */ });
    }, POLL_MS);
  }
  function openLogin(link) {
    var before = 0;
    status().then(function (d) { before = (d && d.at) || 0; }, function () {})
      .then(function () {
        return fetch('/api/desktop/auth-url', {
          method: 'POST', credentials: 'same-origin', cache: 'no-store',
          headers: { 'Accept': 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
          body: '{}'
        });
      })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok && d.url) {
          return api().open_external(d.url).then(function (opened) {
            if (!opened) { location.assign(link.href); return; }
            notice('Đã mở trang đăng nhập TikTok trên trình duyệt. Đăng nhập xong, AdFlow sẽ tự cập nhật ở đây.');
            waitForResult(before);
          });
        }
        location.assign((d && d.navigate) || link.href);
      })
      .catch(function () { location.assign(link.href); });
  }
  function install() {
    if (!api() || document.documentElement.getAttribute('data-af-desktop')) return;
    document.documentElement.setAttribute('data-af-desktop', '1');
    document.addEventListener('click', function (e) {
      var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
      if (!a || a.origin !== location.origin || !AUTH_PATHS[a.pathname]) return;
      if (a.getAttribute('aria-disabled') === 'true') return;
      e.preventDefault();
      openLogin(a);
    }, true);
  }
  if (api()) install();
  window.addEventListener('pywebviewready', install);
})();
