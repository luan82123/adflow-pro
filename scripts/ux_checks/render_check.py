#!/usr/bin/env python3
"""render_check — render the drop-in templates inside the REAL AdFlow app (mock mode, temp copy + overlay).

  python checks/render_check.py --app /path/to/adflow-src [--json out.json]

Matrix: every objective in builder.OBJECTIVE_MATRIX x mode (smart_plus, legacy) x level (basic, advanced) via /templates/<tid>?level=,
plus /wizard, /campaigns/new, /templates (list), and one pass with the proposed /api/targeting/* routes registered.
Per page: HTTP 200 · every original form field name present · no raw API code in visible text · data-level honoured ·
GMV Max keeps roas_bid / deep_bid_type / product_specific_type hidden values · rules JSON == base template (labels aside).
"""
from __future__ import annotations
import argparse, ast, json, re, sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _harness as H

FORBIDDEN = [
    (r'\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b', 'UPPER_SNAKE code'),
    (r'\b(optimization_goal|billing_event|promotion_type|deep_bid_type|product_specific_type|objective_type|budget_mode|bid_type|placement_type)\b', 'snake API key'),
    (r'\bOCPM\b|\bCBO\b|\bABO\b|Cost cap|Maximum delivery|Lowest cost|Engaged view', 'English/API jargon'),
    (r'/(?:campaign|adgroup|ad|gmv_max|rf|tool)/[a-z_/]*', 'API path'),
    (r'\((?!LIVE\))(?:[A-Z_]{4,})\)', 'code in parentheses'),
]
ALLOW_TEXT = {'TKQC', 'GMV', 'LIVE', 'ROAS', 'URL', 'UTM', 'ID', 'CPM', 'CPC', 'CPV', 'VND', 'USD', 'GBP', 'TikTok', 'Pixel', 'Smart+', 'Pangle'}


class Visible(HTMLParser):
    SKIP = {'script', 'style', 'template', 'noscript'}

    def __init__(self):
        super().__init__(convert_charrefs=True); self.depth = 0; self.out = []; self.names = set(); self.ids = set(); self.attrs = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP: self.depth += 1
        if a.get('name'): self.names.add(a['name'])
        if a.get('id'): self.ids.add(a['id'])
        self.attrs.append((tag, a))

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth: self.depth -= 1

    def handle_data(self, data):
        if not self.depth and data.strip(): self.out.append(data.strip())


def parse(html):
    p = Visible(); p.feed(html); return p


def rules_from_template(path: Path):
    s = path.read_text(encoding='utf-8')
    m = re.search(r"\{% set default_rules = (\{.*?\}\}) %\}", s, re.S)
    lit = m.group(1).replace('true', 'True').replace('false', 'False')
    rules = ast.literal_eval(lit)
    for r in rules.values():   # labels may change; keys/billing/locks may not
        r['goals'] = [[g[0], None, g[2]] for g in r.get('goals', [])]
        r['promotion_types'] = [[p[0], None] for p in r.get('promotion_types', [])]
    return rules


# Every field name the base (d2892c8 = 4b1ea08) template posts (static scan done by compat_check; this is the runtime subset always rendered)
ALWAYS = ['csrf', 'name', 'mode', 'status', 'objective', 'campaign_name', 'adgroup_name', 'ad_name', 'budget_level', 'budget_type',
          'bid_type', 'placement', 'optimization_goal', 'billing_event', 'promotion_type', 'frequency_cap', 'locations', 'languages',
          'age_groups', 'gender', 'smart_targeting', 'schedule_type', 'start_time', 'end_time', 'dayparting_enabled', 'daypart_from',
          'daypart_to', 'daypart_days', 'pixel_mode', 'pixel_id', 'optimization_event', 'pixel_match', 'identity_mode', 'dark_post',
          'custom_identity_id', 'custom_display_name', 'new_avatar', 'new_videos', 'new_cover', 'ad_texts', 'cta', 'cta_language',
          'landing_url', 'utm', 'action', 'sales_destination', 'app_id', 'app_promotion_type', 'lead_destination', 'lead_form_id',
          'product_source', 'catalog_id', 'store_id', 'shopping_ads_type', 'roas_bid', 'identity_id', 'deep_bid_type',
          'product_specific_type', 'budget_VND', 'budget_USD', 'budget_GBP', 'bid_VND', 'bid_USD', 'bid_GBP']


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--app', required=True); ap.add_argument('--orig-template', default='')
    ap.add_argument('--json', default='')
    a = ap.parse_args()
    src = Path(a.app).resolve()
    out_json = Path(a.json).resolve() if a.json else None
    orig_tpl = Path(a.orig_template) if a.orig_template else src / 'templates' / 'template_edit.html'
    app_dir = H.overlay_copy(src)
    application, _ = H.boot(app_dir)
    import builder
    client = application.test_client()
    results, fails = [], []

    def check(label, ok, detail=''):
        results.append({'check': label, 'ok': bool(ok), 'detail': detail})
        if not ok: fails.append(f'{label}: {detail}')

    # rules matrix identical (labels aside)
    new_rules = rules_from_template(H.PKG / 'templates' / 'template_edit.html')
    old_rules = rules_from_template(orig_tpl)
    check('rules matrix == base (keys/billing/locks)', new_rules == old_rules, '' if new_rules == old_rules else 'diff')

    objectives = list(builder.OBJECTIVE_MATRIX.keys())
    pages = 0
    for obj in objectives:
        for mode in ('smart_plus', 'legacy'):
            spec = {'objective': obj, 'mode': mode, 'campaign_name': 'Chiến dịch {date}', 'landing_url': 'https://example.vn/x',
                    'locations': 'VN,TH', 'languages': 'vi', 'interest_ids': ['10001'], 'bid_type': 'cost_cap' if obj == 'RF_REACH' else 'lowest'}
            tid = H.save_template(application, f'Mẫu kiểm tra {objectives.index(obj) + 1}-{mode[:1]}', spec)
            for level in ('basic', 'advanced'):
                tag = f'{obj}/{mode}/{level}'
                r = client.get(f'/templates/{tid}?level={level}'); pages += 1
                html = r.get_data(as_text=True)
                check(f'{tag} HTTP 200', r.status_code == 200, str(r.status_code))
                if r.status_code != 200: continue
                p = parse(html)
                missing = [n for n in ALWAYS if n not in p.names]
                check(f'{tag} field names', not missing, ','.join(missing))
                text = '\n'.join(p.out)
                hits = []
                for rx, why in FORBIDDEN:
                    for m in re.finditer(rx, text):
                        if m.group(0) in ALLOW_TEXT: continue
                        hits.append(f'{why}: {m.group(0)}')
                check(f'{tag} no raw API code in visible text', not hits, '; '.join(sorted(set(hits))[:8]))
                check(f'{tag} data-level', f'data-level="{level}"' in html)
                check(f'{tag} no «Nhận biết» label', 'Nhận biết' not in text)
                i_px = html.find('id="sec-optimization"')
                if obj in ('TRAFFIC', 'PRODUCT_SALES'):
                    ok_slot = html.find('id="slot-pixel-optloc"') < i_px < html.find('id="sec-placement"') and html.find('id="promo-wrap"') < i_px
                    check(f'{tag} Vị trí tối ưu hóa: «Trang web bên ngoài»', 'title="WEBSITE"' in html and '>Trang web bên ngoài<' in html)
                else:
                    ok_slot = html.find('id="slot-pixel-delivery"') < i_px < html.find('id="goal-wrap"')
                check(f'{tag} pixel block slot', i_px > 0 and html.count('id="sec-optimization"') == 1 and ok_slot)
                check(f'{tag} 3 tiers', all(f'data-tier="{i}"' in html for i in (1, 2, 3)))
                if obj == 'GMV_MAX':
                    ok = ('name="roas_bid"' in html and 'name="deep_bid_type" value="VO_MIN_ROAS"' in html and 'name="product_specific_type" value="ALL"' in html)
                    check(f'{tag} GMV hidden values', ok)
                # combos: chips show names, hidden inputs carry codes
                check(f'{tag} location chips by name', '>Việt Nam<' in html and '>Thái Lan<' in html and 'name="locations" value="VN,TH"' in html)
                check(f'{tag} language chip by name', '>Tiếng Việt<' in html and 'name="languages" value="vi"' in html)
                check(f'{tag} interest hidden id', 'name="interest_ids" value="10001"' in html)
    for url in ('/wizard', '/campaigns/new', '/templates', '/campaigns'):
        r = client.get(url); pages += 1
        html = r.get_data(as_text=True)
        check(f'{url} HTTP 200', r.status_code == 200, str(r.status_code))
        p = parse(html); text = '\n'.join(p.out)
        hits = [m.group(0) for rx, _ in FORBIDDEN for m in re.finditer(rx, text) if m.group(0) not in ALLOW_TEXT]
        check(f'{url} no raw API code in visible text', not hits, '; '.join(sorted(set(hits))[:8]))
    r = client.get('/wizard'); html = r.get_data(as_text=True)
    check('/wizard real targeting routes', all(f'data-endpoint="/api/targeting/{ep}"' in html for ep in ('regions', 'languages', 'interests')))
    vis = '\n'.join(parse(html).out)
    check('/wizard objective group «Nhận thức» (not «Nhận biết»)', 'Nhận thức' in vis and 'Nhận biết' not in vis)
    check('/wizard WEB_CONVERSIONS pixel sits before Mục tiêu tối ưu hóa', html.find('id="slot-pixel-delivery"') < html.find('id="sec-optimization"') < html.find('id="goal-wrap"') and html.count('id="sec-optimization"') == 1)
    for s in ('ước tính tự động', 'Shop '):
        check(f'/wizard contains test string {s!r}', s in html)

    # second boot: optional routes present -> combos get endpoint URLs
    app2_dir = H.overlay_copy(src)
    import importlib
    for m in [m for m in list(sys.modules) if m in ('app', 'builder', 'appconfig', 'storage', 'mock_tiktok', 'tiktok_api')]:
        del sys.modules[m]
    sys.path.remove(str(app_dir))
    application2, _ = H.boot(app2_dir, extra_routes=H.stub_targeting_routes)
    html2 = application2.test_client().get('/wizard').get_data(as_text=True); pages += 1
    for ep in ('regions', 'languages', 'interests'):
        check(f'with routes: combo uses /api/targeting/{ep}', f'data-endpoint="/api/targeting/{ep}"' in html2)

    passed = sum(1 for r in results if r['ok'])
    print(f'render_check: {passed}/{len(results)} checks passed · {pages} pages rendered · objectives={len(objectives)}')
    for f in fails[:40]: print('  FAIL', f)
    if out_json: out_json.write_text(json.dumps({'passed': passed, 'total': len(results), 'pages': pages, 'fails': fails}, ensure_ascii=False, indent=1))
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
