/* Phản hồi tức thì khi bấm: thanh mảnh ở đầu trang chạy ngay lúc bấm link/gửi form,
 * để người dùng biết app đã nhận thao tác trong lúc trang mới đang tải (nhất là thao tác gọi TikTok). */
(function () {
  'use strict';
  var bar = null, timer = null;
  function start() {
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'af-navbar';
      bar.setAttribute('aria-hidden', 'true');
      document.body.appendChild(bar);
    }
    clearTimeout(timer);
    bar.className = '';
    void bar.offsetWidth;
    bar.className = 'is-on';
    document.documentElement.setAttribute('aria-busy', 'true');
    // Tải file/không chuyển trang: tự tắt sau 20 giây.
    timer = setTimeout(stop, 20000);
  }
  function stop() {
    if (bar) bar.className = '';
    document.documentElement.removeAttribute('aria-busy');
  }
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || a.target === '_blank' || a.hasAttribute('download')) return;
    var href = a.getAttribute('href') || '';
    if (!href || href.charAt(0) === '#' || /^(javascript|mailto|tel):/i.test(href)) return;
    if (a.origin && a.origin !== location.origin) return;
    if (a.pathname === location.pathname && a.search === location.search && a.hash) return;
    start();
  }, false);
  document.addEventListener('submit', function (e) {
    if (e.defaultPrevented) return;
    var f = e.target;
    if (f && f.target === '_blank') return;
    start();
  }, false);
  window.addEventListener('pageshow', stop);
})();
