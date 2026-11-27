#!/usr/bin/env python3
"""AdFlow redesigned templates — render check + screenshots.

Usage:
  .venv/bin/python render_check.py              # render every template (several context variants), exit 1 on any exception
  .venv/bin/python render_check.py --screens    # + serve a stub app and take 1280px full-page screenshots into screens/

The stub app registers every endpoint name used by the original app.py (same URL rules), plus the
proposed new endpoints for assets/license pages. A second app WITHOUT the new endpoints is also rendered
to prove the nav / form guards ("Sắp có") work on the unmodified backend.
"""
from __future__ import annotations
import copy
import re
import json
import sys
import threading
import traceback
import types
from pathlib import Path

from flask import Flask, Response, flash, render_template, request

import builder as _builder

HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------- fake `builder` (B) — constants copied from recovered builder.py
B = types.SimpleNamespace()
B.LEGACY_DEADLINE = '31/12/2026'
B.CURRENCIES = ('VND', 'USD', 'GBP')
B.DEFAULT_MINIMUMS = {'campaign_daily': {'USD': 50, 'GBP': 50, 'VND': 500000}, 'adgroup_daily': {'USD': 20, 'GBP': 20, 'VND': 200000}}
B.AGE_GROUPS = [('AGE_18_24', '18-24'), ('AGE_25_34', '25-34'), ('AGE_35_44', '35-44'), ('AGE_45_54', '45-54'), ('AGE_55_100', '55+')]
B.GENDERS = [('GENDER_UNLIMITED', 'Tất cả'), ('GENDER_FEMALE', 'Nữ'), ('GENDER_MALE', 'Nam')]
B.CTAS = [('SHOP_NOW', 'Shop now / Mua ngay'), ('ORDER_NOW', 'Order now / Đặt hàng'), ('LEARN_MORE', 'Learn more / Tìm hiểu thêm'),
          ('BUY_NOW', 'Buy now'), ('SIGN_UP', 'Sign up / Đăng ký'), ('CONTACT_US', 'Contact us / Liên hệ'), ('GET_QUOTE', 'Get quote / Nhận báo giá')]
B.objective_label = _builder.objective_label
B.OPT_EVENTS = [('SHOPPING', 'Hoàn tất thanh toán (CompletePayment)'), ('ON_WEB_ORDER', 'Đặt hàng (PlaceAnOrder)'),
                ('INITIATE_ORDER', 'Bắt đầu thanh toán (InitiateCheckout)'), ('ON_WEB_CART', 'Thêm vào giỏ (AddToCart)'),
                ('ON_WEB_DETAIL', 'Xem nội dung (ViewContent)'), ('FORM', 'Gửi biểu mẫu (SubmitForm)')]
B.DEFAULT_TEMPLATE = {
    'mode': 'smart_plus', 'objective': 'WEB_CONVERSIONS', 'campaign_name': '{account_name} - {date} - #{index}',
    'adgroup_name': '{campaign_name} - Nhóm QC', 'ad_name': '{campaign_name} - QC', 'budget_level': 'adgroup', 'budget_type': 'daily',
    'budgets': {'VND': 500000, 'USD': 20, 'GBP': 20}, 'placement': 'tiktok', 'locations': 'VN', 'age_groups': [],
    'gender': 'GENDER_UNLIMITED', 'languages': '', 'smart_targeting': 'AUTO', 'schedule_type': 'continuous', 'start_time': '',
    'end_time': '', 'dayparting_enabled': False, 'daypart_from': 8, 'daypart_to': 24, 'daypart_days': [0, 1, 2, 3, 4, 5, 6],
    'optimization_event': 'SHOPPING', 'pixel_match': '', 'bid_type': 'lowest', 'bid_amounts': {'VND': 0, 'USD': 0, 'GBP': 0},
    'identity_mode': 'tiktok', 'custom_display_name': '', 'custom_avatar_media': None, 'videos': [], 'cover_media': None,
    'ad_texts': [], 'cta': 'SHOP_NOW', 'cta_language': 'en', 'landing_url': '',
    'utm': 'utm_source=tiktok&utm_medium=paid&utm_campaign={campaign_name}', 'status': 'DISABLE', 'dark_post': 'ON'}


def merged_template(data):
    t = copy.deepcopy(B.DEFAULT_TEMPLATE)
    for k, v in (data or {}).items():
        if isinstance(v, dict) and isinstance(t.get(k), dict):
            t[k].update(v)
            continue
        t[k] = v
    return t


B.merged_template = merged_template

# ---------------------------------------------------------------- fake data (shapes mirror storage.py)
CONNECTIONS = [
    {'id': 1, 'label': 'BC chính – Shop Hà Nội', 'access_token': 'x', 'created_at': '2026-11-01 09:12:00', 'last_sync_at': '2026-11-19 23:40:11', 'last_error': None, 'bc_count': 2, 'adv_count': 6},
    {'id': 2, 'label': 'Agency khách B', 'access_token': 'y', 'created_at': '2026-11-10 14:03:00', 'last_sync_at': '2026-11-19 22:05:43',
     'last_error': 'Business Center 7301…: không có quyền xem tài khoản quảng cáo (40001). Kiểm tra vai trò của bạn trong BC.', 'bc_count': 1, 'adv_count': 3},
]
BCS = [
    {'bc_id': '7301000000000000001', 'name': 'Demo Shop Vietnam', 'user_role': 'ADMIN', 'status': 'ENABLE', 'advertiser_count': 4, 'connections': ['BC chính – Shop Hà Nội']},
    {'bc_id': '7301000000000000002', 'name': 'Shop Thời Trang Mai', 'user_role': 'STANDARD', 'status': 'ENABLE', 'advertiser_count': 2, 'connections': ['BC chính – Shop Hà Nội']},
    {'bc_id': '7301000000000000003', 'name': 'Agency Client B', 'user_role': 'ADMIN', 'status': 'ENABLE', 'advertiser_count': 3, 'connections': ['Agency khách B']},
]


def adv(i, name, status, cur, bal, bcs, role='ADMIN', company='Công ty TNHH Demo', authorized=False, conns=('BC chính – Shop Hà Nội',)):
    names = {b['bc_id']: b['name'] for b in BCS}
    return {'advertiser_id': f'71234567890000{i:05d}', 'name': name, 'status': status, 'currency': cur,
            'timezone': 'Asia/Ho_Chi_Minh' if cur == 'VND' else ('Europe/London' if cur == 'GBP' else 'Etc/GMT'),
            'balance': bal, 'company': company, 'country': 'VN', 'role': role, 'bc_id_list': list(bcs),
            'bc_names': ', '.join(names.get(b, b) for b in bcs), 'connections': list(conns), 'connection_ids': [1], 'authorized': authorized}


ADVERTISERS = [
    adv(1, 'Acc_Main_01', 'STATUS_ENABLE', 'VND', 12500000.0, ['7301000000000000001'], authorized=True),
    adv(2, 'Acc_Shop_A', 'STATUS_ENABLE', 'VND', 3200000.5, ['7301000000000000001']),
    adv(3, 'Acc_Shop_B', 'STATUS_LIMIT', 'VND', 0.0, ['7301000000000000001'], role='OPERATOR'),
    adv(4, 'Mai Fashion US', 'STATUS_ENABLE', 'USD', 845.2, ['7301000000000000002'], company='Mai Fashion LLC'),
    adv(5, 'Mai Fashion UK', 'STATUS_PENDING_CONFIRM', 'GBP', 120.0, ['7301000000000000002'], company='Mai Fashion Ltd'),
    adv(6, 'ClientB_VN_01', 'STATUS_ENABLE', 'VND', 50000000.0, ['7301000000000000003'], conns=('Agency khách B',)),
    adv(7, 'ClientB_VN_02', 'STATUS_DISABLE', 'VND', None, ['7301000000000000003'], conns=('Agency khách B',)),
    adv(8, 'Tài khoản lẻ (không BC)', 'STATUS_ENABLE', 'USD', 15.75, [], role='', authorized=True),
]

TPL_DATA_1 = {'mode': 'smart_plus', 'objective': 'WEB_CONVERSIONS', 'budget_level': 'campaign', 'budgets': {'VND': 1000000, 'USD': 50, 'GBP': 50},
              'videos': [11, 12, 99], 'cover_media': 21, 'ad_texts': ['Sale 11.11 giảm đến 50% – mua ngay', 'Freeship toàn quốc cho đơn từ 299k'],
              'landing_url': 'https://shop.cua-ban.vn/sale', 'age_groups': ['AGE_18_24', 'AGE_25_34'], 'dayparting_enabled': True, 'daypart_from': 9, 'daypart_to': 23}
TPL_DATA_2 = {'mode': 'legacy', 'objective': 'TRAFFIC', 'identity_mode': 'custom', 'custom_display_name': 'Shop Mai', 'budget_type': 'lifetime',
              'budgets': {'VND': 3000000, 'USD': 0, 'GBP': 0}, 'status': 'ENABLE', 'bid_type': 'cost_cap', 'bid_amounts': {'VND': 2500, 'USD': 0.3, 'GBP': 0.3},
              'schedule_type': 'range', 'start_time': '2026-11-21T08:00', 'end_time': '2026-11-30T23:00', 'custom_avatar_media': 22}
TEMPLATES = [
    {'id': 1, 'name': 'Smart+ Chuyển đổi – Sale 11.11', 'data': TPL_DATA_1, 'created_at': '2026-11-05 10:00:00', 'updated_at': '2026-11-19 21:30:02'},
    {'id': 2, 'name': 'Legacy Traffic – Bộ sưu tập Đông', 'data': TPL_DATA_2, 'created_at': '2026-11-06 10:00:00', 'updated_at': '2026-11-18 08:11:45'},
    {'id': 3, 'name': 'Mẫu mặc định', 'data': {}, 'created_at': '2026-11-07 10:00:00', 'updated_at': '2026-11-07 10:00:00'},
]
MEDIA = {
    11: {'id': 11, 'kind': 'video', 'filename': 'ao-khoac-15s.mp4', 'size': 18_874_368},
    12: {'id': 12, 'kind': 'video', 'filename': 'unbox-sale-1111-vertical.mp4', 'size': 42_100_000},
    21: {'id': 21, 'kind': 'image', 'filename': 'cover-sale.jpg', 'size': 210_000},
    22: {'id': 22, 'kind': 'image', 'filename': 'avatar-shop-mai.png', 'size': 90_000},
}
JOBS = [
    {'id': 14, 'template_name': 'Smart+ Chuyển đổi – Sale 11.11', 'dry_run': 0, 'status': 'running', 'created_at': '2026-11-20 00:05:10', 'finished_at': None, 'total': 6, 'ok': 2, 'failed': 1},
    {'id': 13, 'template_name': 'Smart+ Chuyển đổi – Sale 11.11', 'dry_run': 1, 'status': 'finished', 'created_at': '2026-11-19 23:58:40', 'finished_at': '2026-11-19 23:59:30', 'total': 6, 'ok': 4, 'failed': 2},
    {'id': 12, 'template_name': 'Legacy Traffic – Bộ sưu tập Đông', 'dry_run': 0, 'status': 'finished', 'created_at': '2026-11-18 09:00:00', 'finished_at': '2026-11-18 09:04:00', 'total': 3, 'ok': 3, 'failed': 0},
    {'id': 11, 'template_name': 'Mẫu mặc định', 'dry_run': 1, 'status': 'queued', 'created_at': '2026-11-17 15:20:00', 'finished_at': None, 'total': 0, 'ok': 0, 'failed': 0},
]
JOB = {'id': 13, 'template_id': 1, 'template_name': 'Smart+ Chuyển đổi – Sale 11.11', 'dry_run': 1, 'status': 'finished', 'concurrency': 3,
       'created_at': '2026-11-19 23:58:40', 'template': TPL_DATA_1}
JOB_LEGACY = dict(JOB, id=12, dry_run=0, template_name='Legacy Traffic – Bộ sưu tập Đông', template=TPL_DATA_2)
JOB_ITEMS = [
    {'idx': 1, 'advertiser_id': '7123456789000000001', 'account_name': 'Acc_Main_01', 'currency': 'VND', 'status': 'ok', 'campaign_id': None, 'adgroup_id': None, 'ad_ids': [], 'error_vi': 'Đạt: pixel Shop Main · SHOPPING', 'error_raw': None},
    {'idx': 2, 'advertiser_id': '7123456789000000002', 'account_name': 'Acc_Shop_A', 'currency': 'VND', 'status': 'ok', 'campaign_id': None, 'adgroup_id': None, 'ad_ids': [], 'error_vi': None, 'error_raw': None},
    {'idx': 3, 'advertiser_id': '7123456789000000004', 'account_name': 'Mai Fashion US', 'currency': 'USD', 'status': 'done', 'campaign_id': '1849000000000001', 'adgroup_id': '1849000000000101', 'ad_ids': ['1849000000001001', '1849000000001002'], 'error_vi': None, 'error_raw': None},
    {'idx': 4, 'advertiser_id': '7123456789000000006', 'account_name': 'ClientB_VN_01', 'currency': 'VND', 'status': 'adgroup', 'campaign_id': '1849000000000002', 'adgroup_id': None, 'ad_ids': [], 'error_vi': None, 'error_raw': None},
    {'idx': 5, 'advertiser_id': '7123456789000000003', 'account_name': 'Acc_Shop_B', 'currency': 'VND', 'status': 'failed', 'campaign_id': None, 'adgroup_id': None, 'ad_ids': [],
     'error_vi': 'Ngân sách thấp hơn mức tối thiểu của TikTok (200.000 VND / ngày cho nhóm QC).', 'error_raw': 'code=40002 | Budget is lower than the minimum | /smart_plus/adgroup/create/'},
    {'idx': 6, 'advertiser_id': '7123456789000000005', 'account_name': 'Mai Fashion UK', 'currency': 'GBP', 'status': 'skipped', 'campaign_id': None, 'adgroup_id': None, 'ad_ids': [], 'error_vi': 'Không có pixel — bỏ qua.', 'error_raw': None},
]


def _pix(pid, name, status, events):
    return {'pixel_id': pid, 'pixel_name': name, 'pixel_code': 'C' + pid[-4:], 'activity_status': status, 'events': events}


def _ident(iid, name, itype='TT_USER', bc=None, push=True):
    return {'identity_id': iid, 'display_name': name, 'identity_type': itype, 'identity_authorized_bc_id': bc, 'can_push_video': push}


OPTS = [
    {'advertiser_id': '7123456789000000001', 'name': 'Acc_Main_01', 'currency': 'VND',
     'pixels': [_pix('7290001', 'Shop Pixel Main', 'ACTIVE', ['SHOPPING', 'ON_WEB_CART', 'ON_WEB_DETAIL']), _pix('7290002', 'Landing Pixel', 'ACTIVE', ['FORM'])],
     'identities': [_ident('6900001', '@shopmai.official'), _ident('6900002', '@shopmai.sale', 'BC_AUTH_TT', '7301000000000000001', None)],
     'errors': [], 'precheck': [], 'auto': {'pixel_id': '7290001', 'optimization_event': 'SHOPPING', 'identity_id': '6900001'}},
    {'advertiser_id': '7123456789000000002', 'name': 'Acc_Shop_A', 'currency': 'VND',
     'pixels': [_pix('7290003', 'Shop A Pixel', 'ACTIVE', ['SHOPPING', 'ON_WEB_ORDER'])],
     'identities': [_ident('6900003', '@shop.a', push=False), _ident('6900004', '@shop.a.backup')],
     'errors': [], 'precheck': [], 'auto': {'pixel_id': '7290003', 'optimization_event': 'ON_WEB_ORDER', 'identity_id': '6900004'}},
    {'advertiser_id': '7123456789000000003', 'name': 'Acc_Shop_B', 'currency': 'VND',
     'pixels': [], 'identities': [_ident('6900005', '@shop.b')],
     'errors': [], 'precheck': ['Không có pixel — tài khoản sẽ bị bỏ qua.', 'Ngân sách 150.000 VND < tối thiểu 200.000 VND/ngày.'],
     'auto': {'identity_id': '6900005'}},
    {'advertiser_id': '7123456789000000004', 'name': 'Mai Fashion US', 'currency': 'USD',
     'pixels': [_pix('7290010', 'US Store', 'INACTIVE', [])], 'identities': [],
     'errors': ['Identity TT_USER: Không có quyền truy cập tài khoản TikTok (40001).'], 'precheck': [],
     'auto': {'pixel_id': '7290010', 'optimization_event': 'SHOPPING'}},
]
MINIMUMS = B.DEFAULT_MINIMUMS
OBJECTIVE_KEYS = ['REACH', 'RF_REACH', 'TRAFFIC', 'VIDEO_VIEWS', 'ENGAGEMENT', 'APP_PROMOTION', 'LEAD_GENERATION', 'WEB_CONVERSIONS', 'PRODUCT_SALES', 'GMV_MAX']
OBJECTIVES_CTX = [  # backend-provided variant (subset + custom labels) to prove the picker is data-driven
    {'key': 'consideration', 'label': 'Cân nhắc (backend)', 'items': [
        {'key': 'TRAFFIC', 'label': 'Lưu lượng (từ backend)', 'desc': 'Nhãn lấy từ context objectives', 'smart_plus': False, 'icon': 'traffic'}]},
    {'key': 'conversion', 'label': 'Chuyển đổi (backend)', 'items': [
        {'key': 'WEB_CONVERSIONS', 'label': 'Chuyển đổi web (từ backend)', 'desc': 'Cần Pixel', 'smart_plus': True},
        {'key': 'NEW_OBJECTIVE_X', 'label': 'Mục tiêu mới', 'desc': 'Không có icon riêng -> icon mặc định', 'smart_plus': False}]}]
PX_ACCOUNTS = [{'id': '7123456789000000001', 'name': 'Acc_Main_01'}, {'id': '7123456789000000002', 'name': 'Acc_Shop_A'},
               {'id': '7123456789000000004', 'name': 'Mai Fashion US'}, {'id': '7123456789000000003', 'name': 'Acc_Shop_B'}]
_P_MAIN = {'pixel_id': '7290001', 'name': 'Shop Pixel Main', 'events': ['COMPLETE_PAYMENT', 'ADD_TO_CART', 'PAGE_VIEW', 'INITIATE_CHECKOUT']}
PIXELS_BY_ACCOUNT = {
    '7123456789000000001': [_P_MAIN, {'pixel_id': '7290002', 'name': 'Landing Pixel', 'events': ['SUBMIT_FORM', 'PAGE_VIEW']}],
    '7123456789000000002': [_P_MAIN, {'pixel_id': '7290003', 'name': 'Shop A Pixel', 'events': ['COMPLETE_PAYMENT', 'ADD_TO_CART', 'PAGE_VIEW']}],
    '7123456789000000004': [{'pixel_id': '7290010', 'name': 'US Store', 'events': ['PAGE_VIEW']},
                            {'pixel_id': '7290011', 'name': 'Mai Fashion Pixel', 'events': ['COMPLETE_PAYMENT', 'ADD_TO_CART', 'CONTACT']}],
    '7123456789000000003': [],  # account without pixel
}
BC_PIXELS_TPL = [_P_MAIN, {'pixel_id': '7290099', 'name': 'BC Pixel Mới', 'events': ['COMPLETE_PAYMENT', 'SHOPPING_X']}]
PIXEL_CTX = dict(accounts=PX_ACCOUNTS, pixels_by_account=PIXELS_BY_ACCOUNT, bc_pixels=BC_PIXELS_TPL)
INVITES = [
    {'created_at': '20/11 00:10', 'email': 'ops@agency.vn', 'role': 'OPERATOR', 'accounts': '2 TKQC', 'status': 'sent'},
    {'created_at': '19/11 18:02', 'email': 'viewer@shop.vn', 'role': 'ANALYST', 'accounts': 'Acc_Main_01', 'status': 'pending'},
    {'created_at': '18/11 09:40', 'email': 'bad@x.com', 'role': 'OPERATOR', 'accounts': 'Acc_Shop_A', 'status': 'failed', 'error': 'Email chưa là thành viên BC (40002)'},
]
BC_PIXELS = [
    {'pixel_id': '7290001', 'pixel_name': 'Shop Pixel Main', 'bc_id': '7301000000000000001', 'activity_status': 'ACTIVE', 'events': ['PAGE_VIEW', 'SHOPPING', 'ON_WEB_CART']},
    {'pixel_id': '7290002', 'pixel_name': 'Landing Pixel', 'bc_id': '7301000000000000001', 'activity_status': 'ACTIVE', 'events': ['FORM']},
    {'pixel_id': '7290010', 'pixel_name': 'US Store', 'bc_id': '7301000000000000002', 'activity_status': 'INACTIVE', 'events': []},
]
PIXEL_LINKS = [
    {'advertiser_id': '7123456789000000001', 'account_name': 'Acc_Main_01', 'pixel_id': '7290001', 'pixel_name': 'Shop Pixel Main', 'events': ['PAGE_VIEW', 'SHOPPING'], 'status': 'shared'},
    {'advertiser_id': '7123456789000000002', 'account_name': 'Acc_Shop_A', 'pixel_id': None, 'pixel_name': None, 'events': [], 'status': 'missing'},
    {'advertiser_id': '7123456789000000006', 'account_name': 'ClientB_VN_01', 'pixel_id': '7290099', 'pixel_name': 'Client B Pixel', 'events': ['SHOPPING'], 'status': 'other_bc'},
]
LICENSE = {'status': 'active', 'plan': 'pro', 'key_masked': 'ADFLOW-****-****-7Q2K', 'expires_at': '01/03/2027', 'seats_used': 3, 'seats': 5, 'machine_id': 'WIN-8F2A…C1'}

# ---------------------------------------------------------------- render cases: (name, template, path, method, context)
def tpl_by_id(tid):
    return next(tp for tp in TEMPLATES if tp['id'] == tid)


def cases():
    t1, t2 = merged_template(TPL_DATA_1), merged_template(TPL_DATA_2)
    return [
        ('index', 'index.html', '/', 'GET', dict(connections=CONNECTIONS, advertisers=ADVERTISERS, bcs=BCS, config_ready=True, templates=TEMPLATES)),
        ('index_empty', 'index.html', '/', 'GET', dict(connections=[], advertisers=[], bcs=[], config_ready=False, templates=[])),
        ('templates_list', 'templates_list.html', '/templates', 'GET', dict(templates=TEMPLATES)),
        ('templates_list_empty', 'templates_list.html', '/templates', 'GET', dict(templates=[])),
        ('template_edit', 'template_edit.html', '/templates/1/edit', 'GET', dict(t=t1, name=TEMPLATES[0]['name'], tid=1, media=MEDIA, errors=[])),
        ('template_edit_legacy_errors', 'template_edit.html', '/templates/2/edit', 'GET',
         dict(t=t2, name=TEMPLATES[1]['name'], tid=2, media=MEDIA, errors=['Chế độ Smart+ chỉ hỗ trợ mục tiêu Chuyển đổi trên web.', 'Chưa có video nào.', 'Chưa có nội dung quảng cáo.'])),
        ('template_edit_new', 'template_edit.html', '/templates/new', 'GET', dict(t=merged_template(None), name='', tid=None, media={}, errors=[])),
        ('template_edit_objectives_passed', 'template_edit.html', '/templates/1/edit', 'GET', dict(t=t1, name='x', tid=1, media=MEDIA, errors=[], objectives=OBJECTIVES_CTX)),
        *[(f'template_edit_obj_{k}', 'template_edit.html', '/templates/1/edit', 'GET',
           dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': k}), name=f'Obj {k}', tid=1, media=MEDIA, errors=[])) for k in OBJECTIVE_KEYS],
        ('template_edit_obj_LEAD_GENERATION_website', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': 'LEAD_GENERATION', 'lead_destination': 'EXTERNAL_WEBSITE'}), name='Lead web', tid=1, media=MEDIA, errors=[])),
        ('template_edit_obj_PRODUCT_SALES_store', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': 'PRODUCT_SALES', 'product_source': 'STORE', 'promotion_type': 'LIVE_SHOPPING'}), name='Shop', tid=1, media=MEDIA, errors=[])),
        ('template_edit_obj_PRODUCT_SALES_legacy_tiktok_shop', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': 'PRODUCT_SALES', 'product_source': 'TIKTOK_SHOP'}), name='Shop old', tid=1, media=MEDIA, errors=[])),
        ('template_edit_obj_GMV_MAX_live', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': 'GMV_MAX', 'shopping_ads_type': 'LIVE', 'budget_type': 'daily'}), name='GMV', tid=1, media=MEDIA, errors=[],
              stores=[{'store_id': '7495000000001', 'name': 'Mai Fashion Shop'}])),
        ('template_edit_rules_passed', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'mode': 'legacy', 'objective': 'TRAFFIC'}), name='x', tid=1, media=MEDIA, errors=[],
              objective_rules={'TRAFFIC': {'smart_plus': False, 'goals': [['CLICK', 'Nhấp (backend)', 'CPC']], 'placements': ['tiktok'], 'bid_types': ['lowest'],
                                           'budget_types': ['daily'], 'promotion_types': [], 'pixel': 'optional', 'fields': []}})),
        ('template_edit_pixel_single', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'pixel_mode': 'single', 'pixel_id': '7290001'}), name=TEMPLATES[0]['name'], tid=1, media=MEDIA, errors=[], **PIXEL_CTX)),
        ('template_edit_pixel_per_account', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'pixel_mode': 'per_account', 'pixel_map': {'7123456789000000001': '7290001'}}), name=TEMPLATES[0]['name'], tid=1, media=MEDIA, errors=[], **PIXEL_CTX)),
        ('template_edit_pixel_accounts_only', 'template_edit.html', '/templates/1/edit', 'GET',
         dict(t=merged_template({**TPL_DATA_1, 'pixel_mode': 'bogus'}), name='x', tid=1, media=MEDIA, errors=[], accounts=PX_ACCOUNTS)),
        ('bulk_mapping', 'bulk_mapping.html', '/bulk/prepare', 'POST', dict(tpl=TEMPLATES[0], t=t1, opts=OPTS)),
        ('bulk_mapping_legacy_custom', 'bulk_mapping.html', '/bulk/prepare', 'POST', dict(tpl=TEMPLATES[1], t=t2, opts=OPTS)),
        ('jobs_list', 'jobs_list.html', '/jobs', 'GET', dict(jobs=JOBS)),
        ('jobs_list_empty', 'jobs_list.html', '/jobs', 'GET', dict(jobs=[])),
        ('job_view', 'job_view.html', '/jobs/13', 'GET', dict(job=JOB, t=t1)),
        ('job_view_legacy_real', 'job_view.html', '/jobs/12', 'GET', dict(job=JOB_LEGACY, t=t2)),
        ('settings', 'settings.html', '/settings', 'GET', dict(minimums=MINIMUMS, data_dir=r'C:\Users\shop\AppData\Roaming\AdFlow', ready=True)),
        ('settings_not_ready', 'settings.html', '/settings', 'GET', dict(minimums=MINIMUMS, data_dir='/home/u/.adflow', ready=False, app_id='app-demo', redirect_uri='http://127.0.0.1:8765/callback', app_mode='MOCK')),
        ('manual_code', 'manual_code.html', '/manual-code', 'GET', {}),
        ('auth_error', 'auth_error.html', '/callback', 'GET', dict(title='Đăng nhập chưa thành công', message='TikTok từ chối thông tin ứng dụng AdFlow. Vui lòng liên hệ người bán.',
                                                                 seller=['App ID/secret nhúng trong bản build không khớp app trên TikTok.'], detail='code=40101 | invalid secret | /oauth2/access_token/ | request_id=2026112000',
                                                                 redirect_uri='http://127.0.0.1:8765/callback', app_id='app-demo')),
        ('auth_error_plain', 'auth_error.html', '/callback', 'GET', dict(title='Chưa đăng nhập', message='Bạn chưa xác nhận cấp quyền.', seller=[], detail='', redirect_uri='r', app_id='a')),
        ('bye', 'bye.html', '/quit', 'POST', {}),
        ('assets_users', 'assets_users.html', '/assets/users', 'GET', dict(bcs=BCS, advertisers=ADVERTISERS, invites=INVITES)),
        ('assets_users_noctx', 'assets_users.html', '/assets/users', 'GET', {}),
        ('assets_pixels', 'assets_pixels.html', '/assets/pixels', 'GET', dict(bcs=BCS, advertisers=ADVERTISERS, bc_pixels=BC_PIXELS, pixel_links=PIXEL_LINKS)),
        ('assets_pixels_noctx', 'assets_pixels.html', '/assets/pixels', 'GET', {}),
        ('license', 'license.html', '/license', 'GET', dict(license=LICENSE)),
        ('license_noctx', 'license.html', '/license', 'GET', {}),
        ('license_unknown_plan', 'license.html', '/license', 'GET', dict(license={'status': 'expired', 'plan': 'enterprise'})),
        ('login', 'login.html', '/login', 'GET', dict(mode='mock', email='', next='/accounts', csrf='')),
        ('media_library', 'media_library.html', '/creatives', 'GET', dict(rows=[], csrf='')),
        ('media_library_rows', 'media_library.html', '/creatives', 'GET', dict(
            rows=[{'id': 1, 'filename': 'clip.mp4', 'kind': 'video', 'video_id': 'v1', 'size': 1048576, 'can_delete': True}],
            csrf='tok')),
        ('monitor', 'monitor.html', '/ai', 'GET', dict(
            emergency=False, csrf='', accounts=[], rules=[], actions=[],
            caps=types.SimpleNamespace(max_budget_change_pct_per_action=20, max_budget_change_pct_per_24h=50, max_actions_per_10min=5))),
    ]


# ---------------------------------------------------------------- app with stub routes for every endpoint
ORIGINAL_RULES = [  # (rule, endpoint, methods) — taken from recovered app.py
    ('/', 'index', ['GET']), ('/settings', 'settings', ['GET', 'POST']), ('/login', 'login', ['GET']), ('/callback', 'callback', ['GET']),
    ('/manual-code', 'manual_code', ['GET', 'POST']), ('/__adflow__/ping', 'ping', ['GET']), ('/quit', 'quit_app', ['POST']),
    ('/connections/<int:cid>/refresh', 'refresh', ['POST']), ('/connections/refresh-all', 'refresh_all', ['POST']),
    ('/connections/<int:cid>/rename', 'rename', ['POST']), ('/connections/<int:cid>/delete', 'delete', ['POST']),
    ('/export.csv', 'export_csv', ['GET', 'POST']), ('/api/advertisers', 'api_advertisers', ['GET']),
    ('/templates', 'templates_list', ['GET']), ('/templates/new', 'template_edit', ['GET', 'POST']), ('/templates/<int:tid>/edit', 'template_edit', ['GET', 'POST']),
    ('/templates/<int:tid>/duplicate', 'template_duplicate', ['POST']), ('/templates/<int:tid>/delete', 'template_delete', ['POST']),
    ('/bulk/prepare', 'bulk_prepare', ['POST']), ('/bulk/start', 'bulk_start', ['POST']),
    ('/jobs', 'jobs_list', ['GET']), ('/jobs/<int:jid>', 'job_view', ['GET']), ('/api/jobs/<int:jid>', 'job_api', ['GET']),
    ('/creatives', 'media_library', ['GET']), ('/creatives/upload', 'upload_creative', ['POST']),
    ('/media/<int:mid>/delete', 'delete_media', ['POST']),
    ('/jobs/<int:jid>/retry', 'job_retry', ['POST']), ('/jobs/<int:jid>/run-real', 'job_run_real', ['POST']), ('/jobs/<int:jid>/export.csv', 'job_export', ['GET']),
]
NEW_RULES = [  # proposed routes for the new pages (see INTEGRATION.md)
    ('/assets/users', 'assets_users', ['GET']), ('/assets/users/invite', 'assets_users_invite', ['POST']),
    ('/assets/pixels', 'assets_pixels', ['GET']), ('/assets/pixels/share', 'assets_pixels_share', ['POST']), ('/assets/pixels/unlink', 'assets_pixels_unlink', ['POST']),
    ('/license', 'license_page', ['GET']), ('/license/activate', 'license_activate', ['POST']),
]


def make_app(with_new=True, serve=False):
    app = Flask(__name__, template_folder=str(HERE / 'templates'), static_folder=str(HERE / 'static'))
    app.secret_key = 'render-check'
    app.config['TESTING'] = True

    @app.context_processor
    def _inject():
        return {'B': B, 'locked_features': set()}

    # preview pages served in --screens mode: endpoint -> case name
    preview = {'index': 'index', 'templates_list': 'templates_list', 'template_edit': 'template_edit', 'bulk_prepare': 'bulk_mapping',
               'jobs_list': 'jobs_list', 'job_view': 'job_view', 'settings': 'settings', 'manual_code': 'manual_code',
               'assets_users': 'assets_users', 'assets_pixels': 'assets_pixels', 'license_page': 'license'}
    by_name = {c[0]: c for c in cases()}

    def make_view(endpoint):
        def view(**kw):
            if not serve:
                return ''
            if endpoint == 'job_api':
                summary = {}
                for it in JOB_ITEMS:
                    summary[it['status']] = summary.get(it['status'], 0) + 1
                return Response(json.dumps({'id': kw.get('jid'), 'status': 'finished', 'running': False, 'dry_run': True, 'summary': summary, 'items': JOB_ITEMS}, ensure_ascii=False), mimetype='application/json')
            name = request.args.get('case') or preview.get(endpoint)
            if not name:
                return ''
            if name == 'index':
                flash('“BC chính – Shop Hà Nội”: 2 Business Center, 6 tài khoản quảng cáo.', 'success')
                flash('Business Center 7301…: không có quyền xem tài khoản quảng cáo (40001).', 'warning')
            _, tpl, _, _, ctx = by_name[name]
            return render_template(tpl, **ctx)
        view.__name__ = 'v_' + endpoint
        return view

    rules = ORIGINAL_RULES + (NEW_RULES if with_new else [])
    seen = {}
    for rule, ep, methods in rules:
        if serve and ep == 'bulk_prepare':
            methods = ['GET', 'POST']  # preview only
        if ep not in seen:
            seen[ep] = make_view(ep)
        app.add_url_rule(rule, endpoint=ep, view_func=seen[ep], methods=methods)
    return app


def referenced_endpoints():
    import re
    eps = set()
    for f in (HERE / 'templates').glob('*.html'):
        src = f.read_text(encoding='utf-8')
        eps |= set(re.findall(r"url_for\(\s*['\"]([a-z_]+)['\"]", src))
        eps |= set(re.findall(r"has_ep\(\s*['\"]([a-z_]+)['\"]", src))
        eps |= set(re.findall(r"\(\s*'(assets_[a-z]+)'\s*,", src))  # tabs list
    return sorted(eps)


EXPECTED_ACTIVE = {  # template -> left-nav item that must be highlighted ('' = none)
    'index.html': 'Tài khoản QC', 'bulk_mapping.html': 'Tài khoản QC',
    'templates_list.html': 'Mẫu chiến dịch', 'template_edit.html': 'Mẫu chiến dịch',
    'jobs_list.html': 'Lịch sử chạy', 'job_view.html': 'Lịch sử chạy', 'media_library.html': 'Thư viện', 'settings.html': 'Cài đặt',
    'assets_users.html': 'Tài sản BC', 'assets_pixels.html': 'Tài sản BC', 'license.html': 'Gói & bản quyền',
    'manual_code.html': '', 'auth_error.html': '', 'bye.html': ''}


def run_render_check():
    failures, ok = [], 0
    out_dir = HERE / 'screens' / 'html'
    out_dir.mkdir(parents=True, exist_ok=True)
    for with_new in (True, False):
        app = make_app(with_new=with_new)
        known = {r.endpoint for r in app.url_map.iter_rules()}
        missing = [e for e in referenced_endpoints() if e not in known and e != 'static']
        label = 'with-new-routes' if with_new else 'original-routes-only'
        print(f'== {label}: {len(known)} endpoints registered; referenced but not registered: {missing or "none"}')
        for name, tpl, path, method, ctx in cases():
            if not with_new and tpl in ('assets_users.html', 'assets_pixels.html', 'license.html'):
                path = '/'  # page has no route on the original app; render it anyway to prove guards
            try:
                with app.test_request_context(path, method=method):
                    if name == 'index':
                        flash('Đã lưu mẫu.', 'success'); flash('Lỗi thử', 'danger')
                    if tpl == "template_edit.html":
                        ctx = dict(ctx)
                        ctx.setdefault("apps", [])
                        ctx.setdefault("shop_identities", [])
                    html = render_template(tpl, **ctx)
                assert '<html' in html and '</html>' in html, 'incomplete document'
                if name.startswith('template_edit_obj_'):
                    k = name[len('template_edit_obj_'):].split('_website')[0].split('_store')[0].split('_legacy')[0].split('_live')[0]
                    assert re.search(r'value="%s"[^>]*\bchecked' % k, html), f'objective {k} not preselected'
                if name.startswith('template_edit_obj_'):
                    k = name[len('template_edit_obj_'):].split('_website')[0].split('_store')[0].split('_legacy')[0].split('_live')[0]
                    goals = re.findall(r'data-billing="([A-Z]+)"', html)
                    exp_goals = {'REACH': 1, 'RF_REACH': 1, 'TRAFFIC': 2, 'VIDEO_VIEWS': 2, 'ENGAGEMENT': 2, 'APP_PROMOTION': 4, 'LEAD_GENERATION': 1,
                                 'WEB_CONVERSIONS': 3, 'PRODUCT_SALES': 3, 'GMV_MAX': 0}[k]
                    assert len(goals) == exp_goals, f'{k}: server-rendered goals {len(goals)} != {exp_goals}'
                    assert 'id="objective-rules"' in html, 'rules table JSON missing'
                if name == 'template_edit_obj_PRODUCT_SALES_legacy_tiktok_shop' or name == 'template_edit_obj_PRODUCT_SALES_store':
                    assert re.search(r'name="product_source" value="STORE" checked', html), 'STORE (or legacy TIKTOK_SHOP) not preselected'
                if name == 'template_edit_obj_LEAD_GENERATION_website':
                    assert re.search(r'name="lead_destination" value="EXTERNAL_WEBSITE" checked', html)
                if name == 'template_edit_obj_GMV_MAX_live':
                    assert re.search(r'name="shopping_ads_type" value="LIVE" checked', html) and 'Mai Fashion Shop' in html
                if name == 'template_edit_rules_passed':
                    assert 'Nhấp (backend)' in html and 'TRAFFIC_LANDING_PAGE_VIEW' not in html, 'objective_rules context ignored'
                if name == 'template_edit_objectives_passed':
                    assert 'Lưu lượng (từ backend)' in html and 'value="REACH"' not in html, 'objectives context ignored'
                if name in ('template_edit', 'template_edit_new'):
                    assert all(f'value="{k}"' in html for k in OBJECTIVE_KEYS), 'fallback objectives incomplete'
                    assert 'id="pixel-empty"' in html, 'pixel empty-state missing'
                if name == 'template_edit_pixel_per_account':
                    assert html.count('name="pixel_map[') == 3 and 'Không có pixel' in html, 'per-account table wrong'
                exp = EXPECTED_ACTIVE.get(tpl, '')
                if not with_new and tpl in ('assets_users.html', 'assets_pixels.html', 'license.html'):
                    exp = 'Tài khoản QC'  # rendered at '/' because the route does not exist on the original app
                m = re.search(r'<a title="([^"]+)" class="is-active"', html)
                got = m.group(1) if m else ''
                assert got == exp, f'nav active: expected {exp!r}, got {got!r}'
                if with_new:
                    (out_dir / f'{name}.html').write_text(html, encoding='utf-8')
                else:
                    if tpl in ('assets_users.html', 'assets_pixels.html', 'license.html') or name == 'index':
                        assert 'Sắp có' in html, 'nav guard did not render "Sắp có"'
                ok += 1
                print(f'  OK   {name:30s} {tpl:22s} {len(html):>7,d} bytes')
            except Exception:
                failures.append((label, name))
                print(f'  FAIL {name:30s} {tpl}')
                traceback.print_exc()
    all_tpls = {p.name for p in (HERE / 'templates').glob('*.html')}
    covered = {c[1] for c in cases()} | {'base.html', '_macros.html', '_legacy_banner.html', '_assets_tabs.html'}
    if all_tpls - covered:
        failures.append(('coverage', sorted(all_tpls - covered)))
        print('Templates not covered by a case:', sorted(all_tpls - covered))
    print(f'\nRESULT: {ok} renders OK, {len(failures)} failures')
    print('Endpoints referenced by templates:', ', '.join(referenced_endpoints()))
    return not failures


def run_screens(port=8799):
    from werkzeug.serving import make_server
    from playwright.sync_api import sync_playwright
    app = make_app(with_new=True, serve=True)
    srv = make_server('127.0.0.1', port, app, threaded=True)
    th = threading.Thread(target=srv.serve_forever, daemon=True); th.start()
    shots = [('index', '/'), ('templates_list', '/templates'), ('template_edit', '/templates/1/edit'),
             ('template_edit_legacy_errors', '/templates/2/edit?case=template_edit_legacy_errors'),
             ('bulk_mapping', '/bulk/prepare'), ('jobs_list', '/jobs'), ('job_view', '/jobs/13'),
             ('settings', '/settings'), ('license', '/license'), ('assets_users', '/assets/users'),
             ('assets_pixels', '/assets/pixels'), ('auth_error', '/callback?case=auth_error'), ('manual_code', '/manual-code')]
    out = HERE / 'screens'
    tailwind_ok = True
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={'width': 1280, 'height': 900})
        for name, path in shots:
            pg.goto(f'http://127.0.0.1:{port}{path}', wait_until='networkidle')
            pg.wait_for_timeout(400)
            if not pg.evaluate("typeof window.tailwind !== 'undefined'"):
                tailwind_ok = False
            pg.screenshot(path=str(out / f'{name}.png'), full_page=True)
            print('  shot', out / f'{name}.png')
            if name in ('template_edit', 'bulk_mapping', 'job_view'):  # sticky footer/summary are only meaningful in a real viewport
                pg.screenshot(path=str(out / f'{name}_viewport.png'))
                print('  shot', out / f'{name}_viewport.png')
        js_ok = run_js_checks(pg, f'http://127.0.0.1:{port}', out)
        b.close()
    srv.shutdown()
    if not js_ok:
        raise SystemExit('JS checks failed')
    print('Tailwind CDN loaded:', tailwind_ok)


def run_js_checks(pg, base, out):
    """Click through the objective picker + pixel block in a real browser and assert behaviour."""
    results = []

    def check(label, cond):
        results.append((label, bool(cond)))
        print(f"  {'PASS' if cond else 'FAIL'} js: {label}")

    def click_radio(name, value):
        pg.click(f'label:has(input[name="{name}"][value="{value}"])')
        pg.wait_for_timeout(80)

    def hidden(sel):
        return pg.eval_on_selector(sel, 'e => e.hidden || !!e.closest("[hidden]")')

    def disabled(sel):
        return pg.eval_on_selector(sel, 'e => e.disabled')

    def form_keys():
        return pg.evaluate("() => Array.from(new FormData(document.getElementById('tpl-form')).keys())")

    def value(sel):
        return pg.eval_on_selector(sel, 'e => e.value')

    def radio_checked(name):
        return pg.evaluate(f"() => (document.querySelector('input[name={name}]:checked') || {{}}).value || ''")

    def options(sel):
        return pg.eval_on_selector(sel, 'e => Array.from(e.options).map(o => o.value)')

    def shot_at(sel, name):
        pg.eval_on_selector(sel, 'e => { e.scrollIntoView(); window.scrollBy(0, -72); }')
        pg.wait_for_timeout(150)
        pg.screenshot(path=str(out / name))
        print('  shot', out / name)

    # --- objective picker + rules table (TPL1: Smart+ / WEB_CONVERSIONS, no pixel context) ---
    pg.goto(f'{base}/templates/1/edit', wait_until='networkidle'); pg.wait_for_timeout(300)
    smart_on = [k for k in OBJECTIVE_KEYS if not disabled(f'input[name=objective][value={k}]')]
    check(f'Smart+ gating: only WEB_CONVERSIONS/APP_PROMOTION/LEAD_GENERATION enabled -> {smart_on}', sorted(smart_on) == ['APP_PROMOTION', 'LEAD_GENERATION', 'WEB_CONVERSIONS'])
    check('Smart+: PRODUCT_SALES card dimmed with lock text', pg.eval_on_selector('.af-obj-card[data-objective=PRODUCT_SALES]', 'e => e.classList.contains("is-disabled") && !e.querySelector(".af-obj-lock").hidden'))
    check('WEB_CONVERSIONS: goals CONVERT/VALUE/CLICK, billing OCPM', options('#opt-goal') == ['CONVERT', 'VALUE', 'CLICK'] and pg.inner_text('#billing-text') == 'OCPM' and value('#billing-event') == 'OCPM')
    check('WEB_CONVERSIONS: sales_destination visible+enabled, pixel block visible + "Bắt buộc"', not hidden('#objset-sales') and not disabled('input[name=sales_destination]') and not hidden('#sec-optimization') and pg.inner_text('#pixel-status-badge') == 'Bắt buộc')
    check('WEB_CONVERSIONS: app section hidden + app_id disabled', hidden('#objset-app') and disabled('[name=app_id]'))
    check('pixel empty-state shown without context', not hidden('#pixel-empty'))
    check('summary shows objective + group + goal/billing', pg.inner_text('#sum-objective') == 'Chuyển đổi trên web' and pg.inner_text('#sum-objective-group') == 'Chuyển đổi'
          and pg.inner_text('#sum-goal') == 'Chuyển đổi' and pg.inner_text('#sum-billing') == 'OCPM')
    pg.select_option('#opt-goal', 'CLICK'); pg.wait_for_timeout(80)
    check('goal CLICK -> billing CPC (display, hidden field, summary)', pg.inner_text('#billing-text') == 'CPC' and value('#billing-event') == 'CPC' and pg.inner_text('#sum-billing') == 'CPC')
    pg.select_option('#bid-type', 'cost_cap'); pg.select_option('#opt-goal', 'VALUE'); pg.wait_for_timeout(80)
    check('goal VALUE -> cost_cap option disabled, bid reset to lowest, lock hint shown',
          pg.eval_on_selector('#bid-type option[value=cost_cap]', 'o => o.disabled') and value('#bid-type') == 'lowest' and not hidden('#bid-lock') and 'VALUE' in pg.inner_text('#bid-lock'))
    pg.select_option('#opt-goal', 'CONVERT'); pg.wait_for_timeout(80)
    check('goal CONVERT -> cost_cap allowed again, hint hidden', not pg.eval_on_selector('#bid-type option[value=cost_cap]', 'o => o.disabled') and hidden('#bid-lock'))
    shot_at('#sec-objective', 'objective_smart.png')

    click_radio('mode', 'legacy')
    check('Thủ công: all objectives enabled', not any(disabled(f'input[name=objective][value={k}]') for k in OBJECTIVE_KEYS))
    shot_at('#sec-objective', 'objective_manual.png')

    click_radio('objective', 'APP_PROMOTION')
    keys = form_keys()
    check('APP_PROMOTION: app_promotion_type + app_id visible/enabled; goals INSTALL/IN_APP_EVENT/VALUE/CLICK',
          not hidden('#objset-app') and not disabled('[name=app_id]') and options('[name=app_promotion_type]') == ['APP_INSTALL', 'APP_RETARGETING'] and options('#opt-goal') == ['INSTALL', 'IN_APP_EVENT', 'VALUE', 'CLICK'])
    check('APP_PROMOTION: pixel block hidden, pixel fields disabled', hidden('#sec-optimization') and disabled('select[name=optimization_event]') and disabled('[name=pixel_match]'))
    check('APP_PROMOTION: FormData has app_*/optimization_goal/billing_event, none of the other objectives\' fields',
          {'app_id', 'app_promotion_type', 'optimization_goal', 'billing_event'} <= set(keys)
          and not {'optimization_event', 'pixel_mode', 'pixel_match', 'lead_destination', 'lead_form_id', 'frequency_cap', 'product_source', 'promotion_type', 'sales_destination', 'shopping_ads_type'} & set(keys))
    check('summary objective updated', pg.inner_text('#sum-objective') == 'Quảng bá ứng dụng' and pg.inner_text('#sum-objective-group') == 'Cân nhắc')
    shot_at('#sec-objective-settings', 'objective_app_promotion.png')

    click_radio('objective', 'LEAD_GENERATION')
    check('LEAD instant form: lead_form_id enabled, pixel hidden, "Tạo biểu mẫu" stays disabled',
          not hidden('#objset-lead') and not disabled('[name=lead_form_id]') and hidden('#sec-optimization') and disabled('#objset-lead button') and hidden('#objset-app'))
    click_radio('lead_destination', 'EXTERNAL_WEBSITE')
    check('LEAD website: lead_form_id hidden+disabled, pixel visible + "Bắt buộc"', hidden('#objset-lead-form') and disabled('[name=lead_form_id]') and not hidden('#sec-optimization') and pg.inner_text('#pixel-status-badge') == 'Bắt buộc')
    click_radio('objective', 'PRODUCT_SALES')
    check('PRODUCT_SALES+CATALOG: catalog_id enabled, store_id disabled, pixel required, promotion WEBSITE/VIDEO_SHOPPING/LIVE_SHOPPING',
          not disabled('[name=catalog_id]') and disabled('#objset-product [name=store_id]') and not hidden('#sec-optimization') and pg.inner_text('#pixel-status-badge') == 'Bắt buộc'
          and options('#promotion-type') == ['WEBSITE', 'VIDEO_SHOPPING', 'LIVE_SHOPPING'])
    click_radio('product_source', 'STORE')
    check('PRODUCT_SALES+STORE: store_id enabled, catalog_id disabled, pixel block hidden', not disabled('#objset-product [name=store_id]') and disabled('[name=catalog_id]') and hidden('#sec-optimization'))
    click_radio('objective', 'TRAFFIC')
    check('TRAFFIC: goals CLICK/TRAFFIC_LANDING_PAGE_VIEW (CPC/OCPM), promotion WEBSITE/APP_ANDROID/APP_IOS',
          options('#opt-goal') == ['CLICK', 'TRAFFIC_LANDING_PAGE_VIEW'] and pg.inner_text('#billing-text') == 'CPC' and options('#promotion-type') == ['WEBSITE', 'APP_ANDROID', 'APP_IOS'])
    pg.select_option('#opt-goal', 'TRAFFIC_LANDING_PAGE_VIEW'); pg.wait_for_timeout(80)
    check('TRAFFIC landing page view -> OCPM', pg.inner_text('#billing-text') == 'OCPM')
    check('TRAFFIC: pixel block visible as optional (badge, hint, pixel_id not required)',
          not hidden('#sec-optimization') and pg.inner_text('#pixel-status-badge') == 'Tuỳ chọn' and not hidden('#pixel-optional-hint') and not pg.eval_on_selector('#pixel-id', 'e => e.required'))
    check('TRAFFIC: objective-settings section hidden + all its inputs disabled',
          hidden('#sec-objective-settings') and pg.evaluate("() => Array.from(document.querySelectorAll('#sec-objective-settings input,#sec-objective-settings select')).every(i => i.disabled)"))
    click_radio('objective', 'ENGAGEMENT')
    keys = form_keys()
    check('ENGAGEMENT: FOLLOWERS→OCPM / PROFILE_VIEWS, promotion_type hidden+disabled+not submitted',
          options('#opt-goal') == ['FOLLOWERS', 'PROFILE_VIEWS'] and pg.inner_text('#billing-text') == 'OCPM' and hidden('#promo-wrap') and disabled('#promotion-type') and 'promotion_type' not in keys)
    pg.select_option('#opt-goal', 'PROFILE_VIEWS'); pg.wait_for_timeout(80)
    check('ENGAGEMENT PROFILE_VIEWS -> CPC', pg.inner_text('#billing-text') == 'CPC')
    check('ENGAGEMENT: placement locked to TikTok (automatic disabled, lock hint)',
          radio_checked('placement') == 'tiktok' and disabled('input[name=placement][value=automatic]') and not hidden('#placement-lock'))
    click_radio('objective', 'VIDEO_VIEWS')
    check('VIDEO_VIEWS: ENGAGED_VIEW/_FIFTEEN, CPV, TikTok only', options('#opt-goal') == ['ENGAGED_VIEW', 'ENGAGED_VIEW_FIFTEEN'] and pg.inner_text('#billing-text') == 'CPV'
          and disabled('input[name=placement][value=automatic]') and radio_checked('placement') == 'tiktok')
    check('VIDEO_VIEWS: landing URL still visible/enabled with optional hint', not disabled('[name=landing_url]') and not hidden('#landing-optional-hint'))
    click_radio('objective', 'REACH')
    check('REACH: CPM, TikTok+Pangle card visible, automatic disabled, rf note hidden',
          pg.inner_text('#billing-text') == 'CPM' and not hidden('label:has(input[name=placement][value=tiktok_pangle])') and disabled('input[name=placement][value=automatic]') and hidden('#rf-note'))
    click_radio('placement', 'tiktok_pangle')
    check('REACH: summary placement TikTok + Pangle', pg.inner_text('#sum-placement') == 'TikTok + Pangle')
    click_radio('objective', 'TRAFFIC')
    check('leaving REACH: TikTok+Pangle hidden, placement reset to tiktok, automatic re-enabled',
          hidden('label:has(input[name=placement][value=tiktok_pangle])') and radio_checked('placement') == 'tiktok' and not disabled('input[name=placement][value=automatic]'))

    pg.select_option('#budget-type', 'daily'); pg.select_option('#schedule-type', 'continuous')
    click_radio('objective', 'RF_REACH')
    check('RF_REACH: bid forced cost_cap (lowest disabled) + lock', value('#bid-type') == 'cost_cap' and pg.eval_on_selector('#bid-type option[value=lowest]', 'o => o.disabled') and not hidden('#bid-lock'))
    check('RF_REACH: budget forced lifetime (daily disabled) + lock', value('#budget-type') == 'lifetime' and pg.eval_on_selector('#budget-type option[value=daily]', 'o => o.disabled') and not hidden('#budget-lock'))
    check('RF_REACH: placement TikTok only', radio_checked('placement') == 'tiktok' and disabled('input[name=placement][value=automatic]') and hidden('label:has(input[name=placement][value=tiktok_pangle])'))
    check('RF_REACH: schedule forced range, end_time + frequency_cap required, rf note visible',
          value('#schedule-type') == 'range' and not hidden('#schedule-lock') and pg.eval_on_selector('[name=end_time]', 'e => e.required')
          and pg.eval_on_selector('[name=frequency_cap]', 'e => e.required && !e.disabled') and not hidden('#rf-note') and not hidden('#end-required-mark'))
    pg.evaluate("() => { document.querySelector('[name=end_time]').value = ''; }")
    check('RF_REACH: browser blocks submit without end date', not pg.evaluate("() => document.getElementById('tpl-form').checkValidity()"))
    shot_at('#sec-budget', 'objective_rf_reach.png')
    click_radio('objective', 'TRAFFIC')
    check('leaving RF_REACH: locks released, end_time not required', not pg.eval_on_selector('#bid-type option[value=lowest]', 'o => o.disabled')
          and not pg.eval_on_selector('#budget-type option[value=daily]', 'o => o.disabled') and not pg.eval_on_selector('[name=end_time]', 'e => e.required') and hidden('#bid-lock') and hidden('#budget-lock'))

    click_radio('objective', 'GMV_MAX')
    keys = form_keys()
    step23 = ['#step-adgroup', '#step-ad', '#sec-placement', '#sec-delivery', '#sec-targeting', '#sec-schedule', '#sec-optimization', '#sec-identity', '#sec-creative', '#sec-text']
    check('GMV_MAX: steps 2–3 sections + nav hidden', all(hidden(s) for s in step23) and hidden('a.af-step[data-step=step-adgroup]') and hidden('a.af-step[data-step=step-ad]') and not hidden('#gmv-steps-note'))
    check('GMV_MAX: every input in steps 2–3 disabled', pg.evaluate("(sels) => sels.every(s => Array.from(document.querySelectorAll(s + ' input,' + s + ' select,' + s + ' textarea')).every(i => i.disabled))", step23))
    check('GMV_MAX: budget forced daily (lifetime disabled), bid strategy hidden', value('#budget-type') == 'daily' and pg.eval_on_selector('#budget-type option[value=lifetime]', 'o => o.disabled') and hidden('#bid-type'))
    check('GMV_MAX: shopping_ads_type + one store_id submitted; no ad group/ad fields',
          'shopping_ads_type' in keys and keys.count('store_id') == 1 and not {'landing_url', 'ad_texts', 'placement', 'optimization_goal', 'billing_event', 'bid_type', 'adgroup_name', 'ad_name', 'locations', 'optimization_event'} & set(keys))
    check('GMV_MAX: summary marks ad group/ad as not applicable', 'Không áp dụng' in pg.inner_text('#sum-placement') and 'Không áp dụng' in pg.inner_text('#sum-texts'))
    pg.eval_on_selector('#sec-objective', 'e => { e.scrollIntoView(); window.scrollBy(0, 220); }'); pg.wait_for_timeout(150)
    pg.screenshot(path=str(out / 'objective_gmv_max.png')); print('  shot', out / 'objective_gmv_max.png')
    click_radio('objective', 'WEB_CONVERSIONS')
    check('back from GMV_MAX: steps visible, landing_url/placement/bid enabled', not hidden('#step-adgroup') and not hidden('#sec-text') and not disabled('[name=landing_url]')
          and not disabled('input[name=placement][value=automatic]') and not disabled('#bid-type'))

    click_radio('objective', 'TRAFFIC')
    click_radio('mode', 'smart_plus')
    check('Smart+ after TRAFFIC: objective cleared + inline message', pg.evaluate("() => !document.querySelector('input[name=objective]:checked')") and not hidden('#objective-msg'))
    click_radio('objective', 'WEB_CONVERSIONS')
    check('choosing valid objective hides message', hidden('#objective-msg'))

    # --- pixel block: single mode ---
    pg.goto(f'{base}/templates/1/edit?case=template_edit_pixel_single', wait_until='networkidle'); pg.wait_for_timeout(300)
    check('single: pixel_id enabled, pixel_map disabled', not disabled('[name=pixel_id]') and pg.evaluate("() => Array.from(document.querySelectorAll('.pixel-map-sel')).every(s => s.disabled)"))
    check('single: events = chosen pixel events', options('#opt-event') == ['COMPLETE_PAYMENT', 'ADD_TO_CART', 'PAGE_VIEW', 'INITIATE_CHECKOUT'])
    check('single: Shop Pixel Main on 2/4 accounts -> 2/4 missing + coverage 2/4', '2/4' in pg.inner_text('#pixel-missing') and pg.inner_text('#sum-pixel-cov') == '2/4 TKQC có pixel')
    check('single: share button is a link when assets_pixels exists', pg.eval_on_selector('#pixel-share-btn', 'e => e.tagName') == 'A')
    shot_at('#sec-optimization', 'pixel_single.png')
    pg.select_option('#pixel-id', '7290099'); pg.wait_for_timeout(80)
    check('single: switching pixel refills events', options('#opt-event') == ['COMPLETE_PAYMENT', 'SHOPPING_X'] and '4/4' in pg.inner_text('#pixel-missing'))
    check('event labels: known VI, unknown raw', pg.evaluate("() => Array.from(document.querySelectorAll('#opt-event option')).map(o => o.textContent)") == ['Hoàn tất thanh toán (COMPLETE_PAYMENT)', 'SHOPPING_X'])

    # --- per-account mode ---
    click_radio('pixel_mode', 'per_account')
    keys = form_keys()
    check('per_account: pixel_id disabled & not submitted; pixel_map[...] submitted', disabled('[name=pixel_id]') and 'pixel_id' not in keys and sum(k.startswith('pixel_map[') for k in keys) == 3)
    pg.click('#pixel-automatch'); pg.wait_for_timeout(80)
    got = pg.evaluate("() => Object.fromEntries(Array.from(document.querySelectorAll('.pixel-map-sel')).map(s => [s.dataset.adv, s.value]))")
    check(f'auto-match by name -> {got}', got == {'7123456789000000001': '7290001', '7123456789000000002': '7290003', '7123456789000000004': '7290011'})
    check('per_account: events = intersection of mapped pixels', options('#opt-event') == ['COMPLETE_PAYMENT', 'ADD_TO_CART'])
    check('per_account: coverage 3/4 + summary', pg.inner_text('#sum-pixel-cov') == '3/4 TKQC có pixel' and 'Không có pixel' in pg.inner_text('#pixel-per-account'))
    shot_at('#sec-optimization', 'pixel_per_account.png')
    pg.select_option('select[name="pixel_map[7123456789000000002]"]', '7290001')
    pg.select_option('select[name="pixel_map[7123456789000000004]"]', '7290010'); pg.wait_for_timeout(80)
    check('per_account: intersection still PAGE_VIEW', options('#opt-event') == ['PAGE_VIEW'])
    pg.select_option('select[name="pixel_map[7123456789000000001]"]', '7290002')
    pg.select_option('select[name="pixel_map[7123456789000000004]"]', '7290011'); pg.wait_for_timeout(80)
    check('per_account: empty intersection -> union + warning', set(options('#opt-event')) == {'SUBMIT_FORM', 'PAGE_VIEW', 'COMPLETE_PAYMENT', 'ADD_TO_CART', 'INITIATE_CHECKOUT', 'CONTACT'} and 'không có sự kiện chung' in pg.inner_text('#opt-event-hint'))
    click_radio('mode', 'legacy'); click_radio('objective', 'VIDEO_VIEWS')
    keys = form_keys()
    check('objective without pixel: no pixel_* / optimization_event submitted', not [k for k in keys if k.startswith('pixel') or k == 'optimization_event'])

    bad = [l for l, ok in results if not ok]
    print(f'JS checks: {len(results) - len(bad)}/{len(results)} passed')
    return not bad


if __name__ == '__main__':
    good = run_render_check()
    if good and '--screens' in sys.argv:
        run_screens()
    sys.exit(0 if good else 1)
