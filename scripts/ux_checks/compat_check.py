#!/usr/bin/env python3
"""compat_check — for each template this package ships that also exists in the ORIGINAL source, every
form field name, element id, url_for(...) call, confirm() text, JS-hook class, include, data-* attribute and
JSON <script id> of the original must still exist in the drop-in.  Intentional changes are listed in MAPPED
(mirrors INTEGRATION.md §3) and reported, not failed.

  python checks/compat_check.py /path/to/adflow-src/templates [--json out.json]
"""
import json, re, sys, pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG = _ROOT / "templates"
PATS = {
    'name': r'name="([^"]+)"',
    'id': r'\bid="([^"]+)"',
    'url_for': r"url_for\(\s*['\"]([^'\"]+)['\"]",
    'confirm': r"confirm\('([^']+)'",
    'js_class': r"\.(pixel-map-sel|af-obj-card|af-obj-lock|af-choice|af-step|af-lock-hint|af-badge)\b",
    'include': r'include "([^"]+)"',
    'data-attr': r'\b(data-[a-z][a-z-]*)\b',
    'json-script': r'<script type="application/json" id="([^"]+)"',
}
# kind -> {original value: what replaced it}  (documented in INTEGRATION.md §3)
MAPPED = {
    'templates/template_edit.html': {
        'js_class': {'af-step': 'scroll-spy `.af-step[data-step]` removed from the inline script; tier nav in static/js/af-form.js '
                                '(`.af-step[data-tier-link]`). Markup class af-step + data-step kept.'},
    },
}


COMBO = r"cb\.combo\(\s*'[^']*',\s*'[^']*',\s*'([^']+)'"   # names emitted by the _combo.html macro (3rd arg)


def scan(text, rx):
    found = set(re.findall(rx, text))
    if rx == PATS['name']:
        found |= set(re.findall(COMBO, text))
    return found


def main():
    orig = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else "/workspace/adflow-pro-review-4b1ea08/templates")
    out = sys.argv[sys.argv.index('--json') + 1] if '--json' in sys.argv else ''
    report, bad, total = [], 0, 0
    for f in sorted(PKG.glob('*.html')):
        o_path = orig / f.name
        if not o_path.exists():
            report.append({'file': f.name, 'status': 'new file (no original)'}); continue
        o, n = o_path.read_text(encoding='utf-8'), f.read_text(encoding='utf-8')
        for kind, rx in PATS.items():
            want = scan(o, rx); have = scan(n, rx); total += len(want)
            mapped = MAPPED.get('templates/' + f.name, {}).get(kind, {})
            miss = sorted(want - have - set(mapped))
            if miss:
                bad += len(miss); report.append({'file': f.name, 'kind': kind, 'missing': miss})
            for k in sorted((want - have) & set(mapped)):
                report.append({'file': f.name, 'kind': kind, 'mapped': k, 'to': mapped[k]})
            added = sorted(have - want)
            if added and kind in ('name', 'id', 'url_for', 'json-script'):
                report.append({'file': f.name, 'kind': kind, 'added': added})
        for call in sorted(set(re.findall(r"url_for\([^)]*\)", o))):
            total += 1
            if call not in n and call.replace('"', "'") not in n:
                bad += 1; report.append({'file': f.name, 'kind': 'url_for-call', 'differs': call})
        # confirm texts must stay byte-identical including the onclick
        for c in sorted(set(re.findall(r"onclick=\"return confirm\('[^']+'\)\"", o))):
            total += 1
            if c not in n: bad += 1; report.append({'file': f.name, 'kind': 'confirm-onclick', 'missing': c})
    for r in report: print(json.dumps(r, ensure_ascii=False))
    print(f'compat_check: {total - bad}/{total} original hooks kept · missing={bad}')
    if out: pathlib.Path(out).write_text(json.dumps({'total': total, 'missing': bad, 'report': report}, ensure_ascii=False, indent=1))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
