/* Ô tải file dễ dùng: kéo thả, hiện tên + dung lượng, chặn sai định dạng/quá nặng ngay trên máy,
 * và báo «Đang tải lên…» khi gửi form để người dùng không bấm lại.
 * Áp cho mọi <input type=file> trừ input ẩn hoặc có data-no-dropzone. Server vẫn kiểm tra lại. */
(function () {
  'use strict';
  var MAX_BYTES = 500 * 1024 * 1024; // khớp MAX_CONTENT_LENGTH của server (tính cho cả form)
  var KINDS = {
    video: { exts: ['mp4', 'mov'], label: 'MP4, MOV' },
    image: { exts: ['jpg', 'jpeg', 'png', 'jfif', 'webp', 'gif', 'bmp', 'heic', 'heif', 'avif'], label: 'JPG, PNG, WebP' }
  };

  function mb(n) { return n < 1048576 ? Math.max(1, Math.round(n / 1024)) + ' KB' : (n / 1048576).toFixed(n < 10485760 ? 1 : 0) + ' MB'; }
  function ext(name) { var m = /\.([a-z0-9]+)$/i.exec(name || ''); return m ? m[1].toLowerCase() : ''; }
  function allowed(input) {
    var acc = (input.getAttribute('accept') || '').toLowerCase(), exts = [], labels = [];
    if (/video|\.mp4|\.mov/.test(acc)) { exts = exts.concat(KINDS.video.exts); labels.push(KINDS.video.label); }
    if (/image|\.jpe?g|\.png|\.webp/.test(acc)) { exts = exts.concat(KINDS.image.exts); labels.push(KINDS.image.label); }
    return { exts: exts, label: labels.join(', ') };
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  function enhance(input) {
    if (input.dataset.afDrop || input.hasAttribute('data-no-dropzone') || input.classList.contains('hidden') || input.type !== 'file') return;
    input.dataset.afDrop = '1';
    var rule = allowed(input), multi = input.multiple;
    var zone = el('div', 'af-drop');
    var title = el('div', 'af-drop-title');
    title.appendChild(document.createTextNode('Kéo thả ' + (multi ? 'các file' : 'file') + ' vào đây hoặc '));
    title.appendChild(el('span', 'af-drop-link', 'bấm để chọn'));
    var hint = el('div', 'af-drop-hint', (rule.label ? rule.label + ' · ' : '') + 'tối đa ' + mb(MAX_BYTES) + (multi ? ' cho mỗi lần lưu' : ''));
    var list = el('ul', 'af-drop-list'), err = el('div', 'af-drop-err');
    err.setAttribute('role', 'alert');
    input.parentNode.insertBefore(zone, input);
    zone.appendChild(input);
    zone.appendChild(title); zone.appendChild(hint); zone.appendChild(list); zone.appendChild(err);
    input.classList.add('af-drop-input');

    function render() {
      list.textContent = ''; err.textContent = '';
      var files = Array.prototype.slice.call(input.files || []), bad = [], keep = [];
      files.forEach(function (f) {
        if (rule.exts.length && rule.exts.indexOf(ext(f.name)) < 0) bad.push(f.name + ': chỉ nhận ' + rule.label);
        else if (f.size > MAX_BYTES) bad.push(f.name + ': ' + mb(f.size) + ', quá ' + mb(MAX_BYTES));
        else keep.push(f);
      });
      if (bad.length && window.DataTransfer) {
        try { var dt = new DataTransfer(); keep.forEach(function (f) { dt.items.add(f); }); input.files = dt.files; } catch (e) { /* trình duyệt cũ: để server báo */ }
      }
      keep.forEach(function (f) {
        var li = el('li'); li.appendChild(el('span', 'af-drop-name', f.name)); li.appendChild(el('span', 'af-drop-size', mb(f.size))); list.appendChild(li);
      });
      if (bad.length) err.textContent = 'Bỏ qua ' + bad.length + ' file: ' + bad.join('; ');
      zone.classList.toggle('has-files', keep.length > 0);
    }
    input.addEventListener('change', render);
    ['dragenter', 'dragover'].forEach(function (t) { zone.addEventListener(t, function () { zone.classList.add('is-over'); }); });
    ['dragleave', 'drop'].forEach(function (t) { zone.addEventListener(t, function () { zone.classList.remove('is-over'); }); });
  }

  function totalBytes(form) {
    var n = 0;
    Array.prototype.forEach.call(form.querySelectorAll('input[type=file]'), function (i) {
      Array.prototype.forEach.call(i.files || [], function (f) { n += f.size; });
    });
    return n;
  }

  function guardSubmit(e) {
    var form = e.target;
    if (!(form instanceof HTMLFormElement) || e.defaultPrevented) return;
    var bytes = totalBytes(form);
    if (!bytes) return;
    if (bytes > MAX_BYTES) {
      e.preventDefault();
      window.alert('Tổng dung lượng file là ' + mb(bytes) + ', quá ' + mb(MAX_BYTES) + ' cho một lần lưu. Hãy tải bớt rồi lưu thêm lần sau.');
      return;
    }
    var bar = document.getElementById('af-uploading') || el('div', 'af-uploading');
    bar.id = 'af-uploading'; bar.setAttribute('role', 'status');
    bar.textContent = 'Đang tải lên ' + mb(bytes) + '… Không đóng AdFlow cho tới khi xong.';
    document.body.appendChild(bar);
    setTimeout(function () {
      Array.prototype.forEach.call(form.querySelectorAll('button[type=submit], button:not([type]), input[type=submit]'), function (b) { b.disabled = true; });
    }, 0);
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll('input[type=file]'), enhance);
    document.addEventListener('submit', guardSubmit);
    window.addEventListener('pageshow', function (ev) { // quay lại bằng nút Back: bỏ trạng thái đang tải
      if (ev.persisted) { var b = document.getElementById('af-uploading'); if (b) b.remove(); }
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
