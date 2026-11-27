/* AdFlow · onboarding pack — polling kết nối TikTok, đếm ngược, hộp xác nhận, mật khẩu, dán mã thủ công.
   Không gửi gì ngoài: chỉ GET data-status-url (cùng origin, JSON {state, error_code, retry_after, account_count}).
   Không đọc / ghi token. Mọi thứ vẫn chạy được (kém mượt hơn) khi tắt JS. */
(function () {
  'use strict';
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var live = function (msg) { var el = $('#onb-live'); if (el) { el.textContent = ''; setTimeout(function () { el.textContent = msg; }, 30); } };

  /* ---------- sao chép */
  $$('[data-copy]').forEach(function (b) {
    if (b.id === 'copy-redirect') return; // settings.html đã có handler riêng
    b.addEventListener('click', function () {
      var text = b.getAttribute('data-copy') || '', old = b.textContent;
      var done = function () { b.textContent = 'Đã chép'; live('Đã sao chép'); setTimeout(function () { b.textContent = old; }, 1800); };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, done); else done();
    });
  });

  /* ---------- hộp thoại xác nhận (disconnect, bật ghi thật) */
  function wireDialog(form, dlg, shouldAsk, onConfirm) {
    if (!form || !dlg || typeof dlg.showModal !== 'function') return;
    var opener = null;
    form.addEventListener('submit', function (e) {
      if (form.getAttribute('data-confirmed') === '1' || !shouldAsk()) return;
      e.preventDefault(); opener = document.activeElement; dlg.showModal();
    });
    $$('[data-dialog-close]', dlg).forEach(function (b) { b.addEventListener('click', function () { dlg.close(); }); });
    dlg.addEventListener('close', function () { if (opener && opener.focus) opener.focus(); });
    var ok = $('[data-dialog-confirm]', dlg);
    if (ok) ok.addEventListener('click', function () {
      if (onConfirm) onConfirm();
      form.setAttribute('data-confirmed', '1'); ok.disabled = true; ok.setAttribute('aria-busy', 'true'); form.submit();
    });
  }
  $$('form[data-confirm-dialog]').forEach(function (f) { wireDialog(f, document.getElementById(f.getAttribute('data-confirm-dialog')), function () { return true; }); });
  var lw = $('#live-write-form');
  if (lw) wireDialog(lw, $('#live-write-dialog'), function () { return lw.getAttribute('data-live-write') === 'off'; },
    function () { var c = $('[name=confirm]', lw); if (c) c.value = '1'; });

  /* ---------- đếm ngược giới hạn tần suất */
  $$('[data-countdown]').forEach(function (el) {
    var left = parseInt(el.getAttribute('data-countdown'), 10) || 0;
    var btn = document.getElementById(el.getAttribute('data-countdown-target') || '');
    var fmt = function (s) { return Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2); };
    if (btn) btn.addEventListener('click', function (e) { if (btn.getAttribute('aria-disabled') === 'true') e.preventDefault(); });
    live('Thử lại sau ' + Math.ceil(left / 60) + ' phút.');
    var t = setInterval(function () {
      left -= 1; el.textContent = fmt(Math.max(left, 0));
      if (left <= 0) {
        clearInterval(t); el.textContent = '0:00';
        if (btn) { btn.removeAttribute('aria-disabled'); btn.removeAttribute('tabindex'); btn.classList.remove('is-disabled'); }
        live('Bạn có thể đăng nhập lại ngay bây giờ.');
      }
    }, 1000);
  });

  /* ---------- kết nối TikTok: chuyển trạng thái + polling */
  var sec = $('#onb-connect');
  if (sec) {
    var url = sec.getAttribute('data-status-url'), reload = sec.getAttribute('data-reload-url');
    var timer = null, started = 0, MAX = 15 * 60 * 1000;
    var show = function (state) {
      sec.setAttribute('data-state', state);
      $$('[data-panel]', sec).forEach(function (p) { p.hidden = p.getAttribute('data-panel') !== state; });
    };
    var check = function (manual) {
      if (!url) { if (manual) location.assign(reload); return; }
      fetch(url, { credentials: 'same-origin', headers: { 'Accept': 'application/json' }, cache: 'no-store' })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (d) {
          if (d && (d.state === 'success' || d.state === 'error')) { stop(); live(d.state === 'success' ? 'Đã kết nối TikTok.' : 'Đăng nhập chưa thành công.'); location.assign(reload); return; }
          // 'idle' trong 20 giây đầu: tab TikTok có thể chưa kịp gọi /auth → bỏ qua; sau đó coi là phiên đã huỷ/hết hạn
          if (d && d.state === 'idle' && !manual && Date.now() - started > 20000) { stop(); show('idle'); live('Phiên đăng nhập đã kết thúc. Bấm Đăng nhập bằng TikTok để thử lại.'); return; }
          if (manual) { var w = $('#onb-still-waiting'); if (w) { w.classList.remove('hidden'); } live('Chưa nhận được kết quả từ TikTok.'); }
        })
        .catch(function () { if (manual) live('Chưa kiểm tra được. Thử lại sau vài giây.'); });
    };
    var stop = function () { if (timer) { clearInterval(timer); timer = null; } };
    var start = function () {
      stop(); started = Date.now();
      timer = setInterval(function () { if (Date.now() - started > MAX) { stop(); location.assign(reload); return; } check(false); }, 3000);
    };
    $$('[data-onb-login]', sec).forEach(function (a) {
      a.addEventListener('click', function (e) {
        if (a.getAttribute('aria-disabled') === 'true') { e.preventDefault(); return; }
        show('pending'); live('Đang chờ bạn đăng nhập trên TikTok.');
        var h = $('#onb-pending-title'); if (h) setTimeout(function () { h.focus(); }, 50);
        start();
      });
    });
    var chk = $('[data-onb-check]', sec);
    if (chk) chk.addEventListener('click', function () { check(true); });
    var cancel = $('[data-onb-cancel]', sec);
    if (cancel) cancel.addEventListener('submit', function () { stop(); });
    if (sec.getAttribute('data-state') === 'pending') start();
  }

  /* ---------- focus tiêu đề bước / lỗi khi vào trang (trình đọc màn hình nghe được bước mới) */
  var focusEl = $('#onb-error-title') || $('#onb-success-title') || $('.af-onb #onb-step-title');
  if (focusEl && !$('[autofocus]:not(dialog [autofocus])')) focusEl.focus({ preventScroll: true });

  /* ---------- license: không gửi ô rỗng */
  $$('[data-onb-license-form]').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      var ta = $('[name=license_key]', f), err = $('#onb-license-empty');
      if (ta && !ta.value.trim()) { e.preventDefault(); if (err) err.classList.remove('hidden'); ta.setAttribute('aria-invalid', 'true'); ta.focus(); }
    });
  });

  /* ---------- mật khẩu quản trị: hiện/ẩn, độ mạnh, khớp */
  $$('[data-pw-toggle]').forEach(function (b) {
    b.addEventListener('click', function () {
      var i = document.getElementById(b.getAttribute('data-pw-toggle')); if (!i) return;
      var show = i.type === 'password'; i.type = show ? 'text' : 'password';
      b.textContent = show ? 'Ẩn' : 'Hiện'; b.setAttribute('aria-pressed', show ? 'true' : 'false');
    });
  });
  var af = $('[data-onb-admin-form]');
  if (af) {
    var pw = $('#onb-pw'), pw2 = $('#onb-pw2'), em = $('#onb-admin-email'), meter = $('#onb-pw-strength');
    var rules = function () {
      // khớp luật server: ≥10 ký tự, có chữ (mọi chữ cái Unicode) và số, khác email (không phân biệt hoa thường)
      var v = pw.value, mail = ((em && em.value) || '').trim().toLowerCase();
      return { len: v.length >= 10, mix: /\p{L}/u.test(v) && /\d/.test(v), email: !!v && v.toLowerCase() !== mail };
    };
    var paint = function () {
      var r = rules(), n = 0;
      $$('[data-rule]', af).forEach(function (li) { var ok = r[li.getAttribute('data-rule')]; li.classList.toggle('is-ok', ok); if (ok) n++; });
      var extra = /[^A-Za-z0-9]/.test(pw.value) && pw.value.length >= 12;
      if (meter) meter.textContent = !pw.value ? '' : (n < 3 ? 'Độ mạnh: yếu' : (extra ? 'Độ mạnh: mạnh' : 'Độ mạnh: khá'));
      return n === 3;
    };
    pw.addEventListener('input', paint); if (em) em.addEventListener('input', paint);
    var match = function () { var bad = pw2.value && pw2.value !== pw.value; $('#onb-pw2-err').classList.toggle('hidden', !bad); pw2.setAttribute('aria-invalid', bad ? 'true' : 'false'); return !bad; };
    pw2.addEventListener('blur', match);
    // sửa lỗi ngay khi gõ (không chờ blur) để nút Lưu không bị xô vị trí đúng lúc bấm
    pw2.addEventListener('input', function () { if (pw2.getAttribute('aria-invalid') === 'true') match(); });
    pw.addEventListener('input', function () { if (pw.getAttribute('aria-invalid') === 'true' && paint()) { $('#onb-pw-err').classList.add('hidden'); pw.setAttribute('aria-invalid', 'false'); } });
    af.addEventListener('submit', function (e) {
      var good = paint(), same = pw2.value === pw.value && !!pw2.value;
      $('#onb-pw-err').classList.toggle('hidden', good);
      pw.setAttribute('aria-invalid', good ? 'false' : 'true');
      $('#onb-pw2-err').classList.toggle('hidden', same); pw2.setAttribute('aria-invalid', same ? 'false' : 'true');
      if (!good || !same) { e.preventDefault(); (good ? pw2 : pw).focus(); }
    });
  }

  /* ---------- dán mã từ App riêng (chỉ byo): tách auth_code từ link; chuỗi broker bị chặn (không có đường dán mã cho broker) */
  var mi = $('[data-manual-input]');
  if (mi) {
    var merr = $('#manual-client-err');
    mi.addEventListener('input', function () { if (merr && !merr.classList.contains('hidden')) { merr.classList.add('hidden'); mi.setAttribute('aria-invalid', 'false'); } });
    mi.form.addEventListener('submit', function (e) {
      var v = mi.value.trim(), f = mi.form, code = '';
      if ((/(^|[?&\s])r=[^&\s]+/.test(v) && /sig=/.test(v)) || /^adflowb\d?\./.test(v)) {
        e.preventDefault(); if (merr) merr.classList.remove('hidden'); mi.setAttribute('aria-invalid', 'true'); mi.focus(); return;
      }
      var m = v.match(/[?&](?:auth_code|code)=([^&#\s]+)/);
      code = m ? decodeURIComponent(m[1]) : (v.indexOf('=') < 0 && v.indexOf('/') < 0 ? v : '');
      $('[name=auth_code]', f).value = code; $('[name=code_kind]', f).value = 'tiktok';
    });
  }
})();
