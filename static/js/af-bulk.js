/* AdFlow Pro · M2 bulk edit (campaigns_manage / bulk_edit_preview / bulk_edit_result).
   Không gọi TikTok. Chỉ gọi GET trạng thái job đọc lại (QL-31). Còn lại: chọn dòng, hộp nhập ngân sách, tính trước phía client (gợi ý), khoá nút xác nhận, trạng thái tải.
   Server (Budget Guard M1) vẫn là nguồn sự thật — mọi kiểm tra ở đây chỉ là gợi ý sớm. */
(function () {
  'use strict';
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var ZERO_FACTOR = 5;
  var INT_CUR = { VND: 1, JPY: 1, KRW: 1, IDR: 1 };

  function fmt(n, cur) {
    var d = INT_CUR[cur] ? 0 : 2;
    return new Intl.NumberFormat('vi-VN', { minimumFractionDigits: d, maximumFractionDigits: d }).format(n);
  }
  function words(n) {
    var f = function (x) { return String(Math.round(x * 100) / 100).replace('.', ','); };
    if (n >= 1e9) return f(n / 1e9) + ' tỷ';
    if (n >= 1e6) return f(n / 1e6) + ' triệu';
    if (n >= 1e3) return f(n / 1e3) + ' nghìn';
    return '';
  }
  /* "5.000.000" | "5 000 000" | "1.234,5" | "1234.5" → number. Tiền tệ số nguyên: bỏ mọi dấu chấm/phẩy/khoảng trắng. */
  function parseAmount(raw, cur) {
    var s = String(raw || '').trim().replace(/[\s\u00a0₫]/g, '');
    if (!s) return NaN;
    if (!/^[0-9.,]+$/.test(s)) return NaN;
    if (INT_CUR[cur]) return Number(s.replace(/[.,]/g, ''));
    var lastDot = s.lastIndexOf('.'), lastComma = s.lastIndexOf(',');
    var dec = lastComma > lastDot ? ',' : '.';
    var parts = s.split(dec);
    if (parts.length > 2) { return Number(s.replace(/[.,]/g, '')); }
    var intPart = parts[0].replace(/[.,]/g, '');
    return Number(parts.length === 2 ? intPart + '.' + parts[1] : intPart);
  }
  function round(n, cur) { return INT_CUR[cur] ? Math.round(n) : Math.round(n * 100) / 100; }
  function setBusy(form, submitter) {
    form.setAttribute('aria-busy', 'true');
    var target = form.getAttribute('data-busy-target');
    if (target && $(target)) { $(target).classList.add('af-table-loading'); $(target).setAttribute('aria-busy', 'true'); }
    var btns = $$('button[type=submit]', form);
    if (submitter && btns.indexOf(submitter) < 0) btns.push(submitter);
    btns.forEach(function (b) { b.setAttribute('aria-busy', b === submitter || btns.length === 1 ? 'true' : 'false'); });
    /* disable sau khi trình duyệt đã chụp dữ liệu form (giữ name/value của nút submit) → chống bấm 2 lần */
    setTimeout(function () { btns.forEach(function (b) { b.disabled = true; }); }, 0);
  }

  /* ---------- dialog: showModal (nền inert, Esc đóng), trả focus về nút mở ---------- */
  var opener = {};
  function openDialog(id, from) {
    var d = document.getElementById(id); if (!d) return;
    opener[id] = from || document.activeElement;
    if (typeof d.showModal === 'function') d.showModal(); else d.setAttribute('open', '');
    var first = $('[data-autofocus]', d) || $('input:not([type=hidden]):not([disabled]), select, textarea', d) || $('button', d);
    if (first) first.focus();
    d.dispatchEvent(new CustomEvent('af:open'));
  }
  function closeDialog(d) {
    if (!d) return;
    if (typeof d.close === 'function' && d.open) d.close(); else d.removeAttribute('open');
  }
  document.addEventListener('click', function (e) {
    var o = e.target.closest('[data-open-dialog]');
    if (o && !o.disabled) { e.preventDefault(); openDialog(o.getAttribute('data-open-dialog'), o); return; }
    var c = e.target.closest('[data-close-dialog]');
    if (c) { e.preventDefault(); closeDialog(c.closest('dialog')); }
  });
  $$('dialog.af-dialog').forEach(function (d) {
    d.addEventListener('close', function () { var o = opener[d.id]; if (o && o.focus) o.focus(); });
    /* bẫy focus dự phòng (trình duyệt không có showModal) */
    d.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      var f = $$('a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled])', d)
        .filter(function (x) { return x.offsetParent !== null; });
      if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    });
  });

  /* ---------- trạng thái bận cho form thường (lọc, đọc lại, thử lại) ---------- */
  $$('form[data-busy-form]').forEach(function (form) {
    if (form.hasAttribute('data-bulk-form') || form.hasAttribute('data-confirm-form')) return;
    form.addEventListener('submit', function (e) { setBusy(form, e.submitter); });
  });

  /* ================= Trang danh sách ================= */
  var bulk = $('form[data-bulk-form]');
  if (bulk) {
    var max = parseInt(bulk.getAttribute('data-max-items') || '200', 10);
    var level = bulk.getAttribute('data-level') === 'adgroup' ? 'nhóm quảng cáo' : 'chiến dịch';
    var all = $('#sel-all');
    var boxes = function () { return $$('input[name=items]', bulk); };
    var selectedRows = function () { return boxes().filter(function (b) { return b.checked; }).map(function (b) { return b.closest('tr'); }); };
    var wbLocked = !!$('#cm-write-block');

    function refresh() {
      var bs = boxes(), sel = selectedRows(), n = sel.length;
      bs.forEach(function (b) { b.closest('tr').classList.toggle('is-selected', b.checked); });
      if (all) { all.checked = n > 0 && n === bs.length; all.indeterminate = n > 0 && n < bs.length; }
      $('#bulk-count').textContent = n ? ('Đã chọn ' + n + ' ' + level) : ('Chưa chọn ' + level + ' nào');
      $('#bulk-bar').classList.toggle('has-selection', n > 0);
      var over = n > max;
      $('#bulk-over').classList.toggle('hidden', !over);
      $$('[data-needs-selection]', bulk).forEach(function (b) {
        var isClear = b.id === 'bulk-clear';
        var off = n === 0 || (!isClear && (over || wbLocked || b.hasAttribute('data-no-backend')));
        b.disabled = off;
      });
      var die = sel.filter(function (tr) { return tr.getAttribute('data-account-live') === '0'; }).length;
      var note = $('#bulk-die-note');
      note.textContent = die ? (die + ' dòng thuộc TK không hoạt động (DIE): sẽ bị bỏ qua khi bật.') : '';
      note.classList.toggle('hidden', !die);
      $$('[data-sel-count]').forEach(function (x) { x.textContent = n; });
    }
    // giữ trạng thái "không có backend" (nút đã disabled từ server vì thiếu endpoint)
    $$('[data-needs-selection]', bulk).forEach(function (b) { if (b.disabled && b.id !== 'bulk-clear' && !wbLocked && !bulk.getAttribute('action')) b.setAttribute('data-no-backend', ''); });
    if (all) all.addEventListener('change', function () { boxes().forEach(function (b) { b.checked = all.checked; }); refresh(); });
    bulk.addEventListener('change', function (e) { if (e.target.name === 'items') refresh(); if (e.target.name === 'budget_op') budgetUpdate(); });
    $('#bulk-clear').addEventListener('click', function () { boxes().forEach(function (b) { b.checked = false; }); refresh(); if (all) all.focus(); });

    /* ---- hộp ngân sách ---- */
    var dlg = $('#budget-dialog'), input = $('#budget-value');
    function op() { var r = $('input[name=budget_op]:checked', bulk); return r ? r.value : 'set'; }
    function budgetState() {
      var sel = selectedRows();
      var editable = sel.filter(function (tr) { return tr.getAttribute('data-budget-editable') === '1'; });
      var curs = {}; editable.forEach(function (tr) { curs[tr.getAttribute('data-currency')] = 1; });
      var curList = Object.keys(curs);
      var cur = curList[0] || 'VND';
      var o = op(), raw = input.value, v = o === 'set' ? parseAmount(raw, cur) : parseAmount(raw, 'USD');
      var fx = {}; try { fx = JSON.parse((dlg && dlg.getAttribute('data-fx-rates')) || '{}'); } catch (e) { fx = {}; }
      fx.USD = '1';
      var res = { sel: sel, editable: editable, skip: sel.length - editable.length, curList: curList, cur: cur, op: o, v: v, error: '', warn: 0, block: 0, maxRatio: 0, sample: null };
      if (!raw.trim()) { res.error = ''; res.empty = true; return res; }
      if (!isFinite(v) || v <= 0) { res.error = (o === 'set' || o === 'set_usd') ? 'Nhập số tiền lớn hơn 0.' : 'Nhập phần trăm lớn hơn 0.'; return res; }
      if (o === 'set_usd' && !fx.VND) { res.error = 'Chưa có tỷ giá dùng được. Cập nhật ở Cài đặt → Tỷ giá quy đổi.'; return res; }
      if (o === 'set' && curList.length > 1) { res.error = 'Các dòng đã chọn dùng nhiều tiền tệ (' + curList.join(', ') + '). Đặt số cố định chỉ áp cho một tiền tệ: dùng % hoặc lọc theo một TKQC.'; return res; }
      if (o === 'dec_pct' && v >= 100) { res.error = 'Chỉ giảm tối đa 99%.'; return res; }
      if (o === 'inc_pct' && v > 1000) { res.error = 'Chỉ tăng tối đa 1000% mỗi lần.'; return res; }
      editable.forEach(function (tr) {
        var c = tr.getAttribute('data-currency'), old = parseFloat(tr.getAttribute('data-budget') || '0');
        var nv;
        if (o === 'set') nv = v;
        else if (o === 'set_usd') {
          if (!fx[c]) { res.block++; return; }
          var raw2 = v * Number(fx[c]);
          nv = INT_CUR[c] ? Math.floor(raw2 + 1e-9) : Math.floor(raw2 * 100 + 1e-9) / 100; /* làm tròn xuống như server */
        }
        else nv = round(old * (o === 'inc_pct' ? (1 + v / 100) : (1 - v / 100)), c);
        if (!res.sample) res.sample = { name: tr.getAttribute('data-name'), old: old, nv: nv, cur: c };
        if (old > 0) { var ratio = nv / old; if (ratio > res.maxRatio) res.maxRatio = ratio; if (ratio >= ZERO_FACTOR) res.warn++; }
        var mx = parseFloat(tr.getAttribute('data-guard-max') || ''), mn = parseFloat(tr.getAttribute('data-guard-min') || '');
        if ((isFinite(mx) && nv > mx) || (isFinite(mn) && nv < mn)) res.block++;
      });
      return res;
    }
    function show(el, text) { el.textContent = text || ''; el.classList.toggle('hidden', !text); }
    function budgetUpdate() {
      var s = budgetState(), o = s.op;
      $('#budget-affix').textContent = o === 'set_usd' ? 'USD' : (o === 'set' ? (s.curList.length === 1 ? s.cur : (s.curList.length ? 'Nhiều tiền tệ' : 'VND')) : '%');
      $('#budget-value-label').textContent = o === 'set_usd' ? 'Ngân sách mới (USD, tự quy đổi theo tiền tệ từng TK)' : (o === 'set' ? 'Ngân sách mới' : (o === 'inc_pct' ? 'Tăng thêm (%)' : 'Giảm bớt (%)'));
      input.placeholder = o === 'set' ? (s.cur === 'VND' ? 'vd: 500.000' : 'vd: 50') : 'vd: 20';
      var rb = $('#budget-readback');
      if (s.empty || s.error) rb.textContent = '';
      else if (o === 'set') rb.innerHTML = 'Bạn nhập: <strong>' + fmt(s.v, s.cur) + ' ' + s.cur + '</strong>' + (words(s.v) ? ' (' + words(s.v) + ')' : '');
      else if (o === 'set_usd' && s.sample) rb.innerHTML = 'Ví dụ “' + s.sample.name.replace(/</g, '&lt;') + '”: ' + fmt(s.v, 'USD') + ' USD → <strong>' + fmt(s.sample.nv, s.sample.cur) + ' ' + s.sample.cur + '</strong> (làm tròn xuống). Số thật sẽ hiện ở bước xem trước.';
      else if (s.sample) rb.innerHTML = 'Ví dụ “' + s.sample.name.replace(/</g, '&lt;') + '”: ' + fmt(s.sample.old, s.sample.cur) + ' → <strong>' + fmt(s.sample.nv, s.sample.cur) + ' ' + s.sample.cur + '</strong>';
      else rb.textContent = '';
      var err = $('#budget-error'); show(err, s.error); input.classList.toggle('is-error', !!s.error); input.setAttribute('aria-invalid', s.error ? 'true' : 'false');
      show($('#budget-skip'), s.skip ? (s.skip + ' dòng không sửa ngân sách được (Không giới hạn / Smart+ / ngân sách ở cấp khác) sẽ bị bỏ qua.') : '');
      show($('#budget-warn'), !s.error && s.warn ? (s.warn + ' dòng sẽ tăng từ ' + ZERO_FACTOR + ' lần trở lên (cao nhất gấp ' + Math.round(s.maxRatio) + ' lần) — có thể bạn nhập thừa số 0. Bước xem trước sẽ yêu cầu xác nhận lần 2.') : '');
      show($('#budget-block'), !s.error && s.block ? (s.block + ' dòng sẽ ngoài mức tối thiểu/tối đa của Budget Guard và bị chặn.') : '');
      $('#budget-submit').disabled = !!s.error || !!s.empty || !s.editable.length || wbLocked;
      return s;
    }
    if (input) {
      input.addEventListener('input', budgetUpdate);
      dlg.addEventListener('af:open', budgetUpdate);
    }
    bulk.addEventListener('submit', function (e) {
      var sub = e.submitter, act = sub ? sub.value : '';
      if (!selectedRows().length) { e.preventDefault(); return; }
      if (act === 'budget') {
        var s = budgetUpdate();
        if (s.error || s.empty) { e.preventDefault(); input.focus(); return; }
        input.value = String(s.v);   // gửi số đã chuẩn hoá: 5000000 / 12.5
      }
      setBusy(bulk, sub);
    });
    refresh();
  }

  /* ================= Trang xem trước ================= */
  function rowFilter(attr, rowSel, dataKey) {
    var btns = $$('[' + attr + ']'); if (!btns.length) return;
    btns.forEach(function (b) {
      b.addEventListener('click', function () {
        var v = b.getAttribute(attr);
        btns.forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); x.classList.toggle('af-btn-outline', x === b); });
        $$(rowSel).forEach(function (tr) { tr.classList.toggle('is-hidden', v !== 'all' && tr.getAttribute(dataKey) !== v); });
      });
    });
    btns[0].classList.add('af-btn-outline');
  }
  rowFilter('data-plan-filter', '[data-plan-row]', 'data-guard');
  rowFilter('data-result-filter', '[data-result-row]', 'data-outcome');

  var cf = $('form[data-confirm-form]');
  if (cf) {
    var needs = cf.getAttribute('data-needs-second') === '1';
    var target = parseFloat(cf.getAttribute('data-confirm-value') || '');
    var ccur = cf.getAttribute('data-confirm-currency') || 'VND';
    var typed = $('#second-confirm-value', cf), tick = $('#second-confirm', cf), btn = $('#confirm-submit', cf), msg = $('#second-confirm-msg', cf);
    var multi = $$('[data-confirm-amount]', cf);
    function gate() {
      if (!needs) { btn.disabled = false; btn.removeAttribute('aria-disabled'); return true; }
      var okTyped = true;
      if (multi.length) {
        okTyped = multi.every(function (input) {
          var want = parseFloat(input.getAttribute('data-confirm-amount') || '');
          var cur = input.getAttribute('data-confirm-currency') || 'VND';
          var got = parseAmount(input.value, cur);
          return isFinite(got) && Math.abs(got - want) < 0.005;
        });
      } else if (typed && isFinite(target)) {
        var v = parseAmount(typed.value, ccur);
        okTyped = isFinite(v) && Math.abs(v - target) < 0.005;
        if (typed.value.trim()) {
          msg.textContent = okTyped ? 'Khớp.' : ('Chưa khớp. Bạn gõ ' + (isFinite(v) ? fmt(v, ccur) : '—') + ', cần ' + fmt(target, ccur) + '.');
          typed.setAttribute('aria-invalid', okTyped ? 'false' : 'true');
          typed.classList.toggle('is-error', !okTyped);
        }
      }
      var ok = okTyped && tick && tick.checked;
      btn.disabled = !ok; if (ok) btn.removeAttribute('aria-disabled'); else btn.setAttribute('aria-disabled', 'true');
      return ok;
    }
    multi.forEach(function (input) { input.addEventListener('input', gate); });
    if (typed) typed.addEventListener('input', gate);
    if (tick) tick.addEventListener('change', gate);
    gate();
    cf.addEventListener('submit', function (e) {
      if (!gate()) { e.preventDefault(); (typed && !typed.value ? typed : tick).focus(); return; }
      if (typed && isFinite(target)) typed.value = String(parseAmount(typed.value, ccur));
      setBusy(cf, btn);
      /* không cho đóng hộp khi đang gửi */
      var d = cf.closest('dialog'); if (d) d.addEventListener('cancel', function (ev) { ev.preventDefault(); });
    });
  }

  /* ================= Trang kết quả ================= */
  var rf = $('form[data-retry-form]');
  if (rf) {
    var rc = $('[data-retry-count]', rf), rb = $('#retry-submit', rf);
    rf.addEventListener('change', function () {
      var n = $$('input[name=items]:checked', rf).length;
      if (rc) rc.textContent = n;
      if (rb) rb.disabled = n === 0 || !rf.getAttribute('action');
    });
  }
})();

/* QL-31: theo dõi tiến độ lượt «Đọc lại từ TikTok».
   Chỉ gọi GET trạng thái job (không đọc TikTok, không tự làm mới dữ liệu) và chỉ khi
   chính người dùng vừa bấm đọc và job còn chạy. Xong thì tải lại trang một lần. */
(function () {
  'use strict';
  var box = document.getElementById('cm-job');
  if (!box || box.getAttribute('data-job-running') !== '1') return;
  var url = box.getAttribute('data-status-url');
  if (!url || !window.fetch) return;
  var label = document.getElementById('cm-job-progress');
  var misses = 0;
  function tick() {
    fetch(url, { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        misses = 0;
        if (!d || !d.ok) return;
        if (label) {
          var t = 'Đã đọc ' + d.done + '/' + d.total + ' TK';
          if (d.skipped) t += ' · bỏ qua ' + d.skipped + ' TK không hoạt động';
          if (d.failed && d.failed.length) t += ' · ' + d.failed.length + ' TK lỗi';
          label.textContent = t;
        }
        if (d.running) { setTimeout(tick, 1500); }
        else { window.location.reload(); }
      })
      .catch(function () { misses += 1; if (misses < 5) setTimeout(tick, 3000); });
  }
  setTimeout(tick, 1000);
})();
