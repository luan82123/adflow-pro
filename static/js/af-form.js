/* AdFlow Pro — Ads Manager-style form behaviour (vanilla JS, no deps).
 * Loaded after the inline script of template_edit.html. Only UX: never disables inputs, never changes names.
 *  1. Level toggle  Cơ bản / Nâng cao  -> form[data-level], localStorage "adflow.form.level", ?level= wins.
 *  2. Tiers  1 Chiến dịch / 2 Nhóm quảng cáo / 3 Quảng cáo  -> one visible at a time (CSS .af-js .af-tier:not(.is-current)).
 *  3. Invalid field in a hidden tier/level -> switch there before the browser shows its bubble.
 *  4. CBO switch -> hidden budget_level + moves #budget-block between campaign and ad-group slots.
 *  5. data-af-show-when="field=v1 v2" -> display only (no disable).
 *  6. Name variable tokens.
 *  7. .af-combo searchable selects (static list + optional JSON endpoint) -> hidden inputs.
 */
(function () {
  'use strict';
  var form = document.getElementById('tpl-form');
  if (!form) return;
  form.classList.add('af-js');
  var LS_KEY = 'adflow.form.level';
  var $$ = function (s, root) { return Array.prototype.slice.call((root || form).querySelectorAll(s)); };
  var fire = function (el) { el.dispatchEvent(new Event('change', {bubbles: true})); };
  var rawVal = function (n) {
    var el = form.querySelector('[name="' + n + '"]:checked') || form.querySelector('select[name="' + n + '"],input[name="' + n + '"]:not([type=radio]):not([type=checkbox])');
    return el ? (el.value || '') : '';
  };
  var RT = {rules: {}};
  try { RT = JSON.parse(document.getElementById('objective-rules').textContent); } catch (e) {}
  var noAdgroup = function () { var r = RT.rules[rawVal('objective')]; return !!(r && r.no_adgroup); };

  /* ---------- 1. level ---------- */
  function setLevel(lv, persist) {
    if (lv !== 'basic' && lv !== 'advanced') return;
    form.dataset.level = lv;
    $$('[data-level-btn]', document).forEach(function (b) {
      var on = b.dataset.levelBtn === lv; b.classList.toggle('is-active', on); b.setAttribute('aria-checked', on ? 'true' : 'false');
    });
    if (persist) { try { localStorage.setItem(LS_KEY, lv); } catch (e) {} }
  }
  (function initLevel() {
    var lv = form.dataset.level || 'basic';
    if (!form.dataset.levelFromUrl) { try { lv = localStorage.getItem(LS_KEY) || lv; } catch (e) {} }
    setLevel(lv, false);
  })();
  $$('[data-level-btn]', document).forEach(function (b) {
    b.addEventListener('click', function () { setLevel(b.dataset.levelBtn, true); });
    b.addEventListener('keydown', function (e) {
      if (['ArrowLeft', 'ArrowRight'].indexOf(e.key) < 0) return;
      e.preventDefault(); var nx = b.dataset.levelBtn === 'basic' ? 'advanced' : 'basic';
      setLevel(nx, true); var t = document.querySelector('[data-level-btn="' + nx + '"]'); if (t) t.focus();
    });
  });

  /* ---------- 2. tiers ---------- */
  var tiers = $$('.af-tier');
  var cur = 1;
  function maxTier() { return noAdgroup() ? 1 : tiers.length; }
  function showTier(n, focusTop) {
    n = Math.max(1, Math.min(maxTier(), n)); cur = n;
    tiers.forEach(function (t) { t.classList.toggle('is-current', +t.dataset.tier === n); });
    $$('[data-tier-btn]', document).forEach(function (b) { if (+b.dataset.tierBtn === n) b.setAttribute('aria-current', 'step'); else b.removeAttribute('aria-current'); });
    $$('.af-step[data-tier-link]', document).forEach(function (a) { a.classList.toggle('is-active', +a.dataset.tierLink === n); });
    var prev = document.getElementById('tier-prev'), next = document.getElementById('tier-next');
    if (prev) prev.hidden = n <= 1;
    if (next) next.hidden = n >= maxTier();
    if (focusTop) {
      var anchor = tiers[n - 1] && tiers[n - 1].querySelector('.af-step-anchor');
      if (anchor) { anchor.setAttribute('tabindex', '-1'); anchor.scrollIntoView({block: 'start'}); anchor.focus({preventScroll: true}); }
    }
    form.dataset.tier = String(n);
  }
  function tierOf(el) { var t = el && el.closest ? el.closest('.af-tier') : null; return t ? +t.dataset.tier : 0; }
  $$('[data-tier-btn]', document).forEach(function (b) { b.addEventListener('click', function () { showTier(+b.dataset.tierBtn, true); }); });
  var pv = document.getElementById('tier-prev'), nx = document.getElementById('tier-next');
  if (pv) pv.addEventListener('click', function () { showTier(cur - 1, true); });
  if (nx) nx.addEventListener('click', function () { showTier(cur + 1, true); });
  $$('.af-steps a[href^="#"]', document).forEach(function (a) {
    a.addEventListener('click', function (e) {
      var target = document.getElementById(a.getAttribute('href').slice(1)); var n = tierOf(target);
      if (!n) return; e.preventDefault(); showTier(n, false);
      target.scrollIntoView({block: 'start'}); history.replaceState(null, '', a.getAttribute('href'));
    });
  });
  $$('a[href^="#sec-"]', form).forEach(function (a) {   // in-form cross links (budget notes)
    if (a.closest('.af-steps')) return;
    a.addEventListener('click', function (e) { var t = document.getElementById(a.getAttribute('href').slice(1)); var n = tierOf(t); if (!n) return; e.preventDefault(); showTier(n, false); t.scrollIntoView({block: 'start'}); });
  });

  /* ---------- 3. invalid -> reveal ---------- */
  var revealing = false;
  form.addEventListener('invalid', function (e) {
    var el = e.target; if (revealing) return; revealing = true;
    setTimeout(function () { revealing = false; }, 0);
    if (el.closest('[data-adv]') && form.dataset.level !== 'advanced') setLevel('advanced', false);
    var n = tierOf(el); if (n && n !== cur) showTier(n, false);
  }, true);

  /* ---------- 4. CBO switch + budget slot ---------- */
  var sw = document.getElementById('cbo-switch'), lvlIn = document.getElementById('budget-level');
  var block = document.getElementById('budget-block');
  var slotC = document.getElementById('slot-budget-campaign'), slotA = document.getElementById('slot-budget-adgroup');
  function placeBudget() {
    if (!block || !slotC || !slotA) return;
    var onCampaign = noAdgroup() || (lvlIn && lvlIn.value === 'campaign');
    var dest = onCampaign ? slotC : slotA;
    if (block.parentNode !== dest) dest.appendChild(block);
    var a = document.getElementById('budget-moved-note'), b = document.getElementById('budget-cbo-note');
    if (a) a.hidden = onCampaign; if (b) b.hidden = !onCampaign;
  }
  if (sw && lvlIn) {
    sw.addEventListener('click', function () {
      var on = sw.getAttribute('aria-checked') !== 'true';
      sw.setAttribute('aria-checked', on ? 'true' : 'false');
      lvlIn.value = on ? 'campaign' : 'adgroup';
      fire(lvlIn);
    });
  }

  /* ---------- 5. display-only conditions ---------- */
  function applyShowWhen() {
    $$('[data-af-show-when]').forEach(function (el) {
      var p = el.dataset.afShowWhen.split('='); var ok = p[1].split(/\s+/).indexOf(rawVal(p[0])) >= 0;
      el.classList.toggle('af-off', !ok);
    });
  }

  /* ---------- 6. name tokens ---------- */
  $$('.af-token').forEach(function (b) {
    b.addEventListener('click', function () {
      var bar = b.closest('[data-token-target]'); var inp = bar && document.getElementById(bar.dataset.tokenTarget); if (!inp) return;
      var s = inp.selectionStart != null ? inp.selectionStart : inp.value.length, en = inp.selectionEnd != null ? inp.selectionEnd : s;
      var tok = b.dataset.token; inp.value = inp.value.slice(0, s) + tok + inp.value.slice(en);
      inp.focus(); try { inp.setSelectionRange(s + tok.length, s + tok.length); } catch (e) {}
      inp.dispatchEvent(new Event('input', {bubbles: true}));
    });
  });

  /* ---------- 7. combos ---------- */
  var fold = function (s) { return String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/gi, 'd').toLowerCase().trim(); };
  function Combo(root) {
    var self = this;
    this.root = root; this.field = root.dataset.field; this.store = root.dataset.store; this.endpoint = root.dataset.endpoint || '';
    this.alt = root.dataset.altField || ''; this.allowFree = root.dataset.allowFree === '1';
    this.input = root.querySelector('.af-combo-input'); this.list = root.querySelector('.af-combo-list');
    this.chips = root.querySelector('.af-combo-chips'); this.storeEl = root.querySelector('.af-combo-store');
    this.status = root.querySelector('.af-combo-status');
    try { this.items = JSON.parse(root.querySelector('.af-combo-data').textContent) || []; } catch (e) { this.items = []; }
    this.items = this.items.map(function (it) { return {id: String(it.code || it.id), name: it.name, group: it.group || it.parent_name || '', code: it.code || ''}; });
    this.byId = {}; this.items.forEach(function (it) { self.byId[it.id] = it; });
    this.sel = $$('.af-chip', this.chips).map(function (c) { var v = c.dataset.value; return self.byId[v] || {id: v, name: c.querySelector('span').textContent, unknown: !self.byId[v]}; });
    this.active = -1; this.shown = []; this.timer = null; this.remoteFailed = false;
    this.input.addEventListener('input', function () { self.search(); });
    this.input.addEventListener('focus', function () { self.search(); });
    this.input.addEventListener('keydown', function (e) { self.key(e); });
    this.input.addEventListener('blur', function () { setTimeout(function () { if (document.activeElement !== self.input) self.close(); }, 150); });
    this.chips.addEventListener('click', function (e) { var x = e.target.closest('.af-chip-x'); if (x) { self.remove(x.closest('.af-chip').dataset.value); self.input.focus(); } });
    this.list.addEventListener('mousedown', function (e) { e.preventDefault(); });
    this.list.addEventListener('click', function (e) { var li = e.target.closest('[role=option]'); if (li) self.pick(self.shown[+li.dataset.i]); });
    root.querySelector('.af-combo-box').addEventListener('click', function (e) { if (e.target === this) self.input.focus(); });
    if (!this.items.length && !this.endpoint) this.say(this.allowFree ? 'Chưa tải được danh mục từ TikTok. Ở chế độ Nâng cao, có thể dán ID rồi nhấn Enter.' : 'Chưa có danh sách để chọn.');
    this.write();
  }
  Combo.prototype.say = function (m) { if (this.status) this.status.textContent = m || ''; };
  Combo.prototype.has = function (id) { return this.sel.some(function (s) { return s.id === String(id); }); };
  Combo.prototype.filter = function (q) {
    var f = fold(q), self = this;
    return this.items.filter(function (it) { return !self.has(it.id) && (!f || fold(it.name).indexOf(f) >= 0 || fold(it.id) === f || fold(it.group).indexOf(f) >= 0); }).slice(0, 50);
  };
  Combo.prototype.search = function () {
    var self = this, q = this.input.value;
    this.render(this.filter(q), q);
    if (this.endpoint && q.trim().length >= 1 && !this.remoteFailed) {
      clearTimeout(this.timer);
      this.timer = setTimeout(function () { self.remote(q); }, 250);
    }
  };
  Combo.prototype.remote = function (q) {
    var self = this, url = this.endpoint + (this.endpoint.indexOf('?') >= 0 ? '&' : '?') + 'q=' + encodeURIComponent(q) + '&limit=50';
    var adv = form.dataset.advertiserId; if (adv) url += '&advertiser_id=' + encodeURIComponent(adv);
    var obj = rawVal('objective'); if (obj) url += '&objective=' + encodeURIComponent(obj);
    self.say('Đang tìm…');
    fetch(url, {headers: {'Accept': 'application/json'}, credentials: 'same-origin'}).then(function (r) {
      if (!r.ok) throw new Error(r.status); return r.json();
    }).then(function (data) {
      (data.items || []).forEach(function (it) {
        var isCountry = String(it.level || '').toUpperCase() === 'COUNTRY';
        var code = it.code || (isCountry ? it.region_code : '') || '';
        var o = {id: String(code || it.id), name: it.name, group: it.parent_name || it.group || '', code: code};
        if (!self.byId[o.id]) { self.byId[o.id] = o; self.items.push(o); }
      });
      if (self.input.value === q) self.render(self.filter(q), q);
      self.say(data.warning ? data.warning : (data.fallback ? 'Đang dùng danh sách dự phòng của AdFlow.' : ''));
    }).catch(function () {
      self.remoteFailed = true;
      self.say('Không tải được danh sách từ máy chủ — đang dùng danh sách có sẵn.');
    });
  };
  Combo.prototype.render = function (rows, q) {
    var self = this; this.shown = rows.slice(); this.list.innerHTML = '';
    var free = this.allowFree && form.dataset.level === 'advanced' && /^\d{3,}$/.test((q || '').trim()) && !this.has(q.trim());
    if (free) this.shown.push({id: q.trim(), name: 'ID ' + q.trim(), unknown: true, free: true});
    this.shown.forEach(function (it, i) {
      var li = document.createElement('li'); li.setAttribute('role', 'option'); li.id = self.list.id + '-o' + i; li.dataset.i = i;
      li.className = 'af-combo-opt' + (it.free ? ' is-free' : '');
      li.innerHTML = '<span></span>' + (it.group ? '<small></small>' : '');
      li.firstChild.textContent = it.free ? 'Thêm ID ' + it.id + ' (chưa đối chiếu được tên)' : it.name;
      if (it.group) li.lastChild.textContent = it.group;
      li.setAttribute('aria-selected', 'false'); self.list.appendChild(li);
    });
    if (!this.shown.length && (q || '').trim()) {
      var li = document.createElement('li'); li.className = 'af-combo-empty'; li.textContent = this.root.dataset.empty || 'Không có kết quả'; this.list.appendChild(li);
    }
    this.active = this.shown.length ? 0 : -1; this.mark();
    var open = this.list.children.length > 0 && document.activeElement === this.input;
    this.list.hidden = !open; this.input.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  Combo.prototype.mark = function () {
    var self = this;
    Array.prototype.forEach.call(this.list.querySelectorAll('[role=option]'), function (li, i) { li.classList.toggle('is-active', i === self.active); });
    var a = this.list.querySelector('[role=option].is-active');
    if (a) { this.input.setAttribute('aria-activedescendant', a.id); a.scrollIntoView({block: 'nearest'}); } else this.input.removeAttribute('aria-activedescendant');
  };
  Combo.prototype.close = function () { this.list.hidden = true; this.input.setAttribute('aria-expanded', 'false'); this.input.removeAttribute('aria-activedescendant'); };
  Combo.prototype.key = function (e) {
    var n = this.shown.length;
    if (e.key === 'ArrowDown') { e.preventDefault(); if (this.list.hidden) this.search(); else if (n) { this.active = (this.active + 1) % n; this.mark(); } }
    else if (e.key === 'ArrowUp') { e.preventDefault(); if (n) { this.active = (this.active - 1 + n) % n; this.mark(); } }
    else if (e.key === 'Enter') { if (!this.list.hidden && this.active >= 0) { e.preventDefault(); this.pick(this.shown[this.active]); } else if (this.input.value) e.preventDefault(); }
    else if (e.key === 'Escape') { if (!this.list.hidden) { e.preventDefault(); this.close(); } }
    else if (e.key === 'Backspace' && !this.input.value && this.sel.length) { this.remove(this.sel[this.sel.length - 1].id); }
  };
  Combo.prototype.pick = function (it) {
    if (!it || this.has(it.id)) return;
    this.sel.push(it); this.input.value = ''; this.write(); this.search();
    this.say('Đã chọn ' + it.name + '.');
  };
  Combo.prototype.remove = function (id) {
    var it = this.byId[id] || {name: id};
    this.sel = this.sel.filter(function (s) { return s.id !== String(id); }); this.write(); this.say('Đã bỏ ' + it.name + '.');
  };
  Combo.prototype.write = function () {
    var self = this;
    this.chips.innerHTML = '';
    this.sel.forEach(function (it) {
      var li = document.createElement('li'); li.className = 'af-chip' + (it.unknown ? ' is-unknown' : ''); li.dataset.value = it.id;
      li.innerHTML = '<span></span><button type="button" class="af-chip-x">×</button>';
      li.firstChild.textContent = it.name; li.lastChild.setAttribute('aria-label', 'Bỏ ' + it.name);
      if (it.unknown) li.title = 'Chưa đối chiếu được tên với danh mục TikTok';
      self.chips.appendChild(li);
    });
    var main = this.sel.filter(function (s) { return !self.alt || s.code || !/^\d+$/.test(s.id); });  // numeric id w/o code = sub-country location -> alt field
    var alt = this.alt ? this.sel.filter(function (s) { return main.indexOf(s) < 0; }) : [];
    this.storeEl.innerHTML = '';
    var add = function (name, v) { var i = document.createElement('input'); i.type = 'hidden'; i.name = name; i.value = v; self.storeEl.appendChild(i); return i; };
    if (this.store === 'csv') add(this.field, main.map(function (s) { return s.id; }).join(','));
    else { main.forEach(function (s) { add(self.field, s.id); }); if (!main.length) add(self.field, ''); }  // blank keeps the field present; backend drops blanks
    alt.forEach(function (s) { add(self.alt, s.id); });
    form.dispatchEvent(new Event('change', {bubbles: false}));
    if (window.AFTemplateForm) window.AFTemplateForm.render();
  };
  var combos = $$('.af-combo').map(function (r) { return new Combo(r); });

  /* ---------- glue ---------- */
  function refresh() { applyShowWhen(); placeBudget(); if (cur > maxTier()) showTier(1, false); else showTier(cur, false); }
  form.addEventListener('change', refresh);
  var hashT = location.hash && document.getElementById(location.hash.slice(1));
  refresh();
  if (hashT && tierOf(hashT)) { showTier(tierOf(hashT), false); hashT.scrollIntoView({block: 'start'}); }
  else { var firstErr = form.querySelector('.af-alert-danger'); if (firstErr) showTier(1, false); }
  window.AFForm = {showTier: showTier, setLevel: setLevel, combos: combos, refresh: refresh};
})();
