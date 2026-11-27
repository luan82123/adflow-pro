#!/usr/bin/env python3
"""browser_check — Playwright (Chromium headless) against the REAL app (mock mode, temp copy + overlay).

  python checks/browser_check.py --app /path/to/adflow-src [--screens DIR] [--json out.json]

Runs twice in subprocesses: config=fallback (no /api/targeting/* routes, like d2892c8 / 4b1ea08) and config=remote
(local stub routes from _harness.stub_targeting_routes). Only the local mock TikTok server is ever called.
"""
from __future__ import annotations
import argparse, json, subprocess, sys, threading, time, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _harness as H

R = []


def ok(label, cond, detail=''):
    R.append({'check': label, 'ok': bool(cond), 'detail': str(detail)[:300]})
    print(('PASS ' if cond else 'FAIL ') + label + (f' — {detail}' if detail and not cond else ''), flush=True)


def serve(application, port):
    from werkzeug.serving import make_server
    srv = make_server('127.0.0.1', port, application, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{port}'


def run(config, app_src, screens):
    from playwright.sync_api import sync_playwright
    import os
    app_dir = H.overlay_copy(Path(app_src))
    port = H._free_port(); os.environ['ADFLOW_PUBLIC_BASE'] = f'http://127.0.0.1:{port}'
    application, _ = H.boot(app_dir, extra_routes=H.stub_targeting_routes if config == 'remote' else None)
    base = serve(application, port)
    store = application.extensions['adflow']['store']
    shot = (lambda page, name, full=True: page.screenshot(path=str(Path(screens) / f'{config}-{name}.png'), full_page=full)) if screens else (lambda *a, **k: None)
    js_errors = []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        ctx = b.new_context(viewport={'width': 1440, 'height': 900}, locale='vi-VN')
        page = ctx.new_page()
        page.on('pageerror', lambda e: js_errors.append(str(e)))
        page.goto(base + '/wizard'); page.wait_for_load_state('networkidle')
        vis = lambda sel: page.locator(sel).first.is_visible()
        pick = lambda sel: page.evaluate('s => { const e = document.querySelector(s); e.click(); }', sel)  # real click event; avoids sticky header/footer overlap
        ok(f'[{config}] form enhanced (af-js)', page.evaluate("document.getElementById('tpl-form').classList.contains('af-js')"))
        ok(f'[{config}] only tier 1 visible on load', vis('#tier-campaign') and not vis('#tier-adgroup') and not vis('#tier-ad'))
        shot(page, 'tier1-basic')

        # ---- level toggle
        ok(f'[{config}] basic hides advanced field (status)', not vis('select[name=status]'))
        ok(f'[{config}] hidden advanced field still enabled (submits default)', page.evaluate("!document.querySelector('[name=status]').disabled && !document.querySelector('[name=utm]').disabled"))
        page.click('[data-level-btn=advanced]')
        ok(f'[{config}] advanced shows status', vis('select[name=status]'))
        page.reload(); page.wait_for_load_state('networkidle')
        ok(f'[{config}] level remembered in localStorage', page.evaluate("document.getElementById('tpl-form').dataset.level") == 'advanced'
           and page.evaluate("localStorage.getItem('adflow.form.level')") == 'advanced')
        shot(page, 'tier1-advanced')
        page.goto(base + '/wizard?level=basic'); page.wait_for_load_state('networkidle')
        ok(f'[{config}] ?level=basic wins over localStorage', page.evaluate("document.getElementById('tpl-form').dataset.level") == 'basic')
        page.click('[data-level-btn=basic]')

        # ---- tier navigation
        page.click('#tier-next')
        ok(f'[{config}] Tiếp tục -> tier 2', vis('#tier-adgroup') and not vis('#tier-campaign'))
        ok(f'[{config}] Quay lại visible on tier 2', vis('#tier-prev'))
        shot(page, 'tier2-basic')
        # ---- Pixel & Sự kiện tối ưu hóa inside «Vị trí tối ưu hóa» (Ads Manager order), lock/required/optional/hidden unchanged
        def px_state():
            return page.evaluate("""() => { const s = document.getElementById('sec-optimization'), q = id => document.getElementById(id);
              const after = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
              return {slot: s.parentElement.id, inGeneral: q('sec-adgroup-general').contains(s), inDelivery: q('sec-delivery').contains(s),
                beforeGoal: after(s, q('goal-wrap')), afterPromo: after(q('promo-wrap'), s), beforePlacement: after(s, q('sec-placement')),
                promoShown: !q('promo-wrap').hidden && getComputedStyle(q('promo-wrap')).display !== 'none',
                hidden: s.hidden || getComputedStyle(s).display === 'none', badge: q('pixel-status-badge').textContent.trim(),
                evDisabled: q('opt-event').disabled, status: s.dataset.pixelStatus, n: document.querySelectorAll('#sec-optimization').length,
                web: (() => { const o = [...q('promotion-type').options].find(o => o.value === 'WEBSITE'); return o ? [o.textContent.trim(), o.title] : null; })()}; }""")
        page.click('.af-steps a[href="#step-campaign"]'); pick('input[name=mode][value=legacy]'); pick('input[name=objective][value=WEB_CONVERSIONS]')
        page.click('#tier-next'); st = px_state()
        ok(f'[{config}] WEB_CONVERSIONS (no Vị trí tối ưu hóa select): pixel block right before Mục tiêu tối ưu hóa', st['slot'] == 'slot-pixel-delivery' and st['inDelivery'] and st['beforeGoal'] and not st['inGeneral'] and not st['promoShown'] and st['n'] == 1, st)
        ok(f'[{config}] WEB_CONVERSIONS: pixel shown + Bắt buộc + event enabled', not st['hidden'] and st['badge'] == 'Bắt buộc' and not st['evDisabled'] and st['status'] == 'required', st)
        page.locator('#sec-delivery').scroll_into_view_if_needed(); shot(page, 'tier2-pixel-before-goal-web-conversions', full=False)
        page.click('.af-steps a[href="#step-campaign"]'); pick('input[name=objective][value=TRAFFIC]'); page.click('#tier-next'); st = px_state()
        ok(f'[{config}] TRAFFIC (has Vị trí tối ưu hóa select): pixel inside it, before Vị trí', st['slot'] == 'slot-pixel-optloc' and st['inGeneral'] and st['afterPromo'] and st['beforePlacement'] and st['promoShown'], st)
        ok(f'[{config}] TRAFFIC: pixel shown + Tuỳ chọn', not st['hidden'] and st['badge'] == 'Tuỳ chọn' and st['status'] == 'optional', st)
        ok(f'[{config}] option «Trang web bên ngoài», value/tooltip WEBSITE', st['web'] == ['Trang web bên ngoài', 'WEBSITE'], st['web'])
        ok(f'[{config}] nav substep «Vị trí tối ưu hóa» -> #sec-adgroup-general', page.locator('.af-steps a[href="#sec-adgroup-general"]', has_text='Vị trí tối ưu hóa').count() == 1)
        page.locator('#sec-adgroup-general').scroll_into_view_if_needed(); shot(page, 'tier2-optloc-pixel-traffic', full=False)
        page.click('.af-steps a[href="#step-campaign"]'); pick('input[name=objective][value=REACH]'); page.click('#tier-next'); st = px_state()
        ok(f'[{config}] REACH: pixel block hidden + event disabled (not posted)', st['hidden'] and st['evDisabled'], st)
        page.goto(base + '/wizard?level=basic'); page.wait_for_load_state('networkidle'); page.click('#tier-next')
        page.click('.af-steps a[href="#sec-identity"]')
        ok(f'[{config}] left nav substep jumps to tier 3', vis('#tier-ad') and vis('#sec-identity'))
        ok(f'[{config}] Tiếp tục hidden on last tier', not vis('#tier-next'))
        shot(page, 'tier3-basic')
        page.click('#tier-prev')
        ok(f'[{config}] Quay lại -> tier 2', vis('#tier-adgroup'))

        # ---- combos (tier 2)
        loc = page.locator('[data-combo=locations]')
        page.fill('#combo-locations-input', 'thai')
        page.wait_for_timeout(400)
        ok(f'[{config}] location search by name lists Thái Lan', loc.locator('[role=option]', has_text='Thái Lan').count() >= 1)
        shot(page, 'combo-locations-open', full=False)
        page.keyboard.press('Enter')
        val = page.evaluate("document.querySelector('[data-combo=locations] input[name=locations]').value")
        ok(f'[{config}] pick name -> hidden locations code', 'TH' in val.split(','), val)
        ok(f'[{config}] chip shows name', loc.locator('.af-chip', has_text='Thái Lan').count() == 1)
        # remove the default VN chip with ×
        before = page.evaluate("document.querySelector('[data-combo=locations] input[name=locations]').value")
        if 'VN' in before.split(','):
            loc.locator('.af-chip[data-value=VN] .af-chip-x').click()
            after = page.evaluate("document.querySelector('[data-combo=locations] input[name=locations]').value")
            ok(f'[{config}] chip × removes code', 'VN' not in after.split(','), after)
        lv0 = page.evaluate("document.querySelector('[data-combo=languages] input[name=languages]').value")
        page.fill('#combo-languages-input', 'tiếng anh'); page.wait_for_timeout(350); page.keyboard.press('ArrowDown'); page.keyboard.press('ArrowUp'); page.keyboard.press('Enter')
        lv = page.evaluate("document.querySelector('[data-combo=languages] input[name=languages]').value")
        ok(f'[{config}] language picked by name -> code en appended', 'en' in lv.split(',') and 'en' not in lv0.split(','), (lv0, lv))
        ok(f'[{config}] search input cleared after pick', page.input_value('#combo-languages-input') == '')
        page.fill('#combo-languages-input', 'tieng thai'); page.wait_for_timeout(300)
        ok(f'[{config}] accent-insensitive search (tieng thai -> Tiếng Thái)', page.locator('[data-combo=languages] [role=option]', has_text='Tiếng Thái').count() == 1)
        page.keyboard.press('Escape')
        ok(f'[{config}] Escape closes list', page.locator('#combo-languages-list').is_hidden())
        page.fill('#combo-languages-input', '')
        aria = page.evaluate("document.getElementById('combo-languages-input').getAttribute('role')")
        ok(f'[{config}] combobox role', aria == 'combobox')

        if config == 'fallback':
            st = page.locator('[data-combo=interests] .af-combo-status').inner_text()
            ok(f'[{config}] interests: no list -> graceful message', 'Chưa tải được' in st or 'Không có mối quan tâm' in st or st == '', st)
            page.fill('#combo-interests-input', '12345'); page.wait_for_timeout(200); page.keyboard.press('Enter')
            n = page.evaluate("[...document.querySelectorAll('[data-combo=interests] input[name=interest_ids]')].filter(i => i.value).length")
            ok(f'[{config}] basic level: raw ID not accepted', n == 0, n)
            page.fill('#combo-interests-input', '')
            page.click('[data-level-btn=advanced]')
            page.fill('#combo-interests-input', '12345'); page.wait_for_timeout(200); page.keyboard.press('Enter')
            v = page.evaluate("[...document.querySelectorAll('[data-combo=interests] input[name=interest_ids]')].map(i=>i.value).filter(Boolean)")
            ok(f'[{config}] advanced: manual ID escape hatch -> hidden interest_ids', v == ['12345'], v)
            page.click('[data-level-btn=basic]')
        else:
            page.fill('#combo-interests-input', 'trang'); page.wait_for_timeout(700)
            ok(f'[{config}] interests remote search', page.locator('[data-combo=interests] [role=option]', has_text='Trang điểm').count() == 1)
            shot(page, 'combo-interests-remote', full=False)
            page.locator('[data-combo=interests] [role=option]', has_text='Trang điểm').click()
            v = page.evaluate("[...document.querySelectorAll('[data-combo=interests] input[name=interest_ids]')].map(i=>i.value).filter(Boolean)")
            ok(f'[{config}] remote pick name -> hidden interest id 10002', '10002' in v, v)
            page.fill('#combo-locations-input', 'hà nội'); page.wait_for_timeout(700)
            page.locator('[data-combo=locations] [role=option]', has_text='Hà Nội').click()
            v = page.evaluate("[...document.querySelectorAll('[data-combo=locations] input[name=location_ids]')].map(i=>i.value)")
            ok(f'[{config}] province -> location_ids (not locations)', v == ['1581129'], v)

        # ---- locks: Smart+ / RF_REACH / VALUE / GMV
        page.click('[data-tier-btn="1"]') if vis('[data-tier-btn="1"]') else page.click('.af-steps a[href="#step-campaign"]')
        pick('input[name=mode][value=smart_plus]')
        ok(f'[{config}] Smart+ disables non-Smart+ objective (REACH)', page.is_disabled('input[name=objective][value=REACH]'))
        pick('input[name=mode][value=legacy]')
        pick('input[name=objective][value=RF_REACH]')
        st = page.evaluate("""() => ({pl: [...document.querySelectorAll('input[name=placement]')].filter(x=>!x.disabled).map(x=>x.value),
            bt: document.getElementById('budget-type').value, btDis: [...document.getElementById('budget-type').options].filter(o=>o.disabled).map(o=>o.value),
            bid: document.getElementById('bid-type').value, endReq: document.querySelector('[name=end_time]').required,
            sched: document.getElementById('schedule-type').value})""")
        ok(f'[{config}] RF_REACH locks: placement tiktok only', st['pl'] == ['tiktok'], st)
        ok(f'[{config}] RF_REACH locks: lifetime budget, cost_cap bid, range schedule, end_time required',
           st['bt'] == 'lifetime' and 'daily' in st['btDis'] and st['bid'] == 'cost_cap' and st['sched'] == 'range' and st['endReq'], st)
        page.click('.af-steps a[href="#sec-delivery"]')
        ok(f'[{config}] cost_cap shows bid amount table', vis('#bid-amounts'))
        ok(f'[{config}] lock hint shown', vis('#placement-lock') or vis('#bid-lock') or vis('#budget-lock'))
        txt = page.inner_text('#sec-delivery') + page.inner_text('#sec-placement')
        ok(f'[{config}] no raw API code in lock hints', 'BID_TYPE' not in txt and 'PLACEMENT_' not in txt and '(CLICK)' not in txt, txt[:200])
        shot(page, 'tier2-rf-reach-locks')
        # invalid field in hidden tier -> reveal
        page.click('.af-steps a[href="#step-campaign"]')
        page.fill('input[name=name]', 'Kiểm tra RF')
        page.fill('input[name=end_time]', '', force=True) if False else page.evaluate("document.querySelector('[name=end_time]').value=''")
        page.click('button[name=action][value=save]')
        page.wait_for_timeout(300)
        act = page.evaluate("document.activeElement && document.activeElement.name")
        ok(f'[{config}] submit with invalid field in tier 2 -> tier 2 shown + focused', vis('#tier-adgroup') and act == 'end_time', act)
        # VALUE goal removes cost_cap
        page.click('.af-steps a[href="#step-campaign"]')
        pick('input[name=objective][value=WEB_CONVERSIONS]')
        page.click('.af-steps a[href="#sec-delivery"]')
        page.select_option('#opt-goal', 'VALUE')
        bd = page.evaluate("[...document.getElementById('bid-type').options].filter(o=>o.disabled).map(o=>o.value)")
        ok(f'[{config}] VALUE goal disables Chi phí mục tiêu (cost_cap)', bd == ['cost_cap'], bd)
        goal_txt = page.evaluate("[...document.getElementById('opt-goal').options].map(o=>o.textContent).join('|')")
        ok(f'[{config}] goal options show names only', '(' not in goal_txt and 'CONVERT' not in goal_txt, goal_txt)
        # CBO switch
        lvl0 = page.evaluate("document.getElementById('budget-level').value")
        page.click('.af-steps a[href="#sec-budget"]')
        page.click('#cbo-switch')
        lvl1 = page.evaluate("document.getElementById('budget-level').value")
        parent = page.evaluate("document.getElementById('budget-block').parentElement.id")
        ok(f'[{config}] CBO switch flips budget_level and moves budget block', lvl0 != lvl1 and parent == ('slot-budget-adgroup' if lvl1 == 'adgroup' else 'slot-budget-campaign'), (lvl0, lvl1, parent))
        if lvl1 != 'adgroup':
            page.click('#cbo-switch'); parent = page.evaluate("document.getElementById('budget-block').parentElement.id")
        page.click('.af-steps a[href="#sec-schedule"]')
        ok(f'[{config}] ABO: budget inside Ngân sách và lịch trình', vis('#sec-schedule #budget-block'))
        shot(page, 'tier2-abo-budget')
        # GMV Max
        page.click('.af-steps a[href="#step-campaign"]')
        pick('input[name=objective][value=GMV_MAX]')
        st = page.evaluate("""() => ({next: !document.getElementById('tier-next').hidden, t2: !document.querySelector('[data-tier-btn="2"]').closest('li').hidden,
            slot: document.getElementById('budget-block').parentElement.id, roas: document.querySelector('[name=roas_bid]').required && !document.querySelector('[name=roas_bid]').disabled,
            hid: [...document.querySelectorAll('input[type=hidden][name=deep_bid_type],input[type=hidden][name=product_specific_type]')].map(i=>i.value+':'+i.disabled),
            daily: [...document.getElementById('budget-type').options].filter(o=>!o.disabled).map(o=>o.value)})""")
        ok(f'[{config}] GMV Max hides tiers 2–3 (no Tiếp tục, tier tab hidden)', not st['next'] and not st['t2'], st)
        ok(f'[{config}] GMV Max: budget in campaign, daily only, roas_bid required, fixed hidden values enabled',
           st['slot'] == 'slot-budget-campaign' and st['daily'] == ['daily'] and st['roas'] and st['hid'] == ['VO_MIN_ROAS:false', 'ALL:false'], st)
        shot(page, 'tier1-gmv-max')

        # ---- end-to-end save into the temp store (mock data dir; no TikTok call)
        page.goto(base + '/wizard?level=basic'); page.wait_for_load_state('networkidle')
        page.fill('input[name=name]', 'BC kiểm tra trình duyệt')
        pick('input[name=mode][value=legacy]')
        pick('input[name=objective][value=TRAFFIC]')
        page.click('#tier-next')
        page.fill('#combo-locations-input', 'thai'); page.wait_for_timeout(350); page.keyboard.press('Enter')
        page.click('#tier-next')
        page.fill('input[name=landing_url]', 'https://example.vn/kiem-tra')
        # 1st submit without video -> server validation error; values must round-trip (chip name + hidden code)
        page.click('button[name=action][value=save]'); page.wait_for_load_state('networkidle')
        rt = page.evaluate("({err: !!document.querySelector('.af-alert-danger'), loc: (document.querySelector('[data-combo=locations] input[name=locations]')||{}).value, chip: [...document.querySelectorAll('[data-combo=locations] .af-chip span')].map(x=>x.textContent)})")
        ok(f'[{config}] server error round-trip keeps picked location (name + code)', rt['err'] and 'TH' in (rt['loc'] or '').split(',') and 'Thái Lan' in rt['chip'], rt)
        shot(page, 'error-roundtrip')
        import tempfile
        vid = Path(tempfile.mkdtemp()) / 'kiem-tra.mp4'; box = lambda t, d: (8 + len(d)).to_bytes(4, 'big') + t + d  # minimal ISO-BMFF (same shape as tests/test_qa_r18.py)
        vid.write_bytes(box(b'ftyp', b'mp42\x00\x00\x00\x00mp42') + box(b'mdat', b'\x00' * 32))
        pick('#step-ad') if False else page.click('.af-steps a[href="#sec-creative"]')
        page.set_input_files('input[name=new_videos]', str(vid))
        before = {t['id'] for t in store.list_templates()}
        page.click('button[name=action][value=save]'); page.wait_for_load_state('networkidle')
        new = [t for t in store.list_templates() if t['id'] not in before]
        spec = (store.get_template(new[0]['id']) or {}).get('spec') if new else {}
        locs = spec.get('locations') if spec else None
        ok(f'[{config}] save: template stored with picked location codes', bool(new) and 'TH' in str(locs), {'locations': locs, 'url': page.url, 'errors': page.evaluate("(document.querySelector('.af-alert-danger')||{}).innerText || ''")})
        ok(f'[{config}] save: advanced-hidden defaults submitted (status, dark_post)', bool(spec) and spec.get('status') in ('DISABLE', 'ENABLE') and spec.get('dark_post') in ('ON', 'OFF'), {k: (spec or {}).get(k) for k in ('status', 'dark_post', 'utm')})

        # ---- templates list + narrow
        page.goto(base + '/templates'); page.wait_for_load_state('networkidle'); shot(page, 'templates-list')
        m = b.new_context(viewport={'width': 390, 'height': 844}, locale='vi-VN', is_mobile=True, device_scale_factor=2).new_page()
        m.on('pageerror', lambda e: js_errors.append(str(e)))
        m.goto(base + '/wizard'); m.wait_for_load_state('networkidle'); m.locator('#tierbar').scroll_into_view_if_needed(); shot(m, 'narrow-tier1', full=False)
        ok(f'[{config}] narrow: tier bar visible', m.locator('#tierbar').is_visible())
        m.click('[data-tier-btn="2"]'); m.locator('#sec-targeting').scroll_into_view_if_needed(); shot(m, 'narrow-tier2', full=False)
        ok(f'[{config}] narrow: tier bar switches to tier 2', m.locator('#tier-adgroup').is_visible())
        ok(f'[{config}] no JS errors', not js_errors, js_errors[:3])
        b.close()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--app', required=True); ap.add_argument('--screens', default='')
    ap.add_argument('--json', default=''); ap.add_argument('--config', default='')
    a = ap.parse_args()
    if a.config:
        if a.screens: Path(a.screens).mkdir(parents=True, exist_ok=True)
        try:
            run(a.config, a.app, a.screens)
        except Exception as e:  # report, don't hide
            import traceback; traceback.print_exc(); ok(f'[{a.config}] run completed', False, repr(e))
        Path(a.json).write_text(json.dumps(R, ensure_ascii=False, indent=1))
        sys.exit(0)
    out = Path(a.json).resolve() if a.json else Path('/tmp/browser_check.json')
    screens = str(Path(a.screens).resolve()) if a.screens else ''
    allr = []
    for cfg in ('fallback', 'remote'):
        part = out.with_name(out.stem + f'.{cfg}.json')
        subprocess.run([sys.executable, __file__, '--app', str(Path(a.app).resolve()), '--config', cfg, '--json', str(part)] + (['--screens', screens] if screens else []), check=False)
        allr += json.loads(part.read_text()) if part.exists() else [{'check': f'[{cfg}] produced results', 'ok': False}]
    passed = sum(r['ok'] for r in allr)
    print(f'browser_check: {passed}/{len(allr)} checks passed')
    out.write_text(json.dumps({'passed': passed, 'total': len(allr), 'results': allr}, ensure_ascii=False, indent=1))
    sys.exit(0 if passed == len(allr) else 1)


if __name__ == '__main__':
    main()
