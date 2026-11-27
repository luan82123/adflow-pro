"""Shared harness: copy the real AdFlow source to a temp dir, overlay this package, boot it in mock mode.
Never touches the source tree passed in --app (read-only copy). Mock TikTok server only (no live API)."""
from __future__ import annotations
import logging, os, shutil, socket, sys, tempfile, threading, time, urllib.request
from pathlib import Path

logging.getLogger("werkzeug").setLevel(logging.ERROR)
_HERE = Path(__file__).resolve().parent
PKG = _HERE.parents[1] if (_HERE.parents[1] / "templates" / "template_edit.html").is_file() else _HERE.parent
IGNORE = shutil.ignore_patterns('.git', '__pycache__', '.venv', 'venv', 'data', '*.db', '.pytest_cache', 'dist', 'build')


def overlay_copy(app_src: Path, with_package: bool = True) -> Path:
    dst = Path(tempfile.mkdtemp(prefix='adflow-uxam-')) / 'app'
    shutil.copytree(app_src, dst, ignore=IGNORE)
    static_src = app_src / "data" / "targeting_static.json"
    if static_src.is_file():
        (dst / "data").mkdir(exist_ok=True)
        shutil.copy2(static_src, dst / "data" / "targeting_static.json")
    if with_package:
        for sub in ('templates', 'static'):
            src = PKG / sub
            if src.exists():
                shutil.copytree(src, dst / sub, dirs_exist_ok=True)
    return dst


def _free_port() -> int:
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


def boot(app_dir: Path, extra_routes=None):
    """Return (flask_app, mock_port). extra_routes(app) may register optional endpoints before first request."""
    sys.path.insert(0, str(app_dir)); os.chdir(app_dir)
    port = _free_port()
    data = Path(tempfile.mkdtemp(prefix='adflow-uxam-data-'))
    env = {'ADFLOW_MOCK_PORT': str(port), 'ADFLOW_MODE': 'mock', 'ADFLOW_API_BASE': f'http://127.0.0.1:{port}/open_api/v1.3',
           'ADFLOW_AUTH_BASE': f'http://127.0.0.1:{port}', 'ADFLOW_DATA': str(data), 'ADFLOW_DB': str(data / 'adflow.db'),
           'ADFLOW_OPEN_MOCK': '1', 'ADFLOW_SUPPORT': '0', 'ADFLOW_APP_ID': 'mock-app', 'ADFLOW_APP_SECRET': 'mock-secret'}
    os.environ.update(env); os.environ.pop('ADFLOW_TOKEN_KEY', None)
    from mock_tiktok import create_mock_app
    import mock_tiktok
    mapp = create_mock_app()
    threading.Thread(target=lambda: mapp.run(host='127.0.0.1', port=port, threaded=True, use_reloader=False), daemon=True).start()
    for _ in range(100):
        try:
            urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=0.3); break
        except Exception:
            time.sleep(0.05)
    from appconfig import load_config
    import app as app_module
    mock_tiktok.reset()
    application = app_module.create_app(load_config(), start_scheduler=False)
    app_module.seed_mock_connection(application)
    application.config['TESTING'] = True
    if extra_routes:
        extra_routes(application)
    return application, port


def save_template(application, name, spec):
    store = application.extensions['adflow']['store']
    import builder
    t = builder.TemplateData(spec)
    return store.save_template(name, t.as_dict())


def stub_targeting_routes(application):
    """Giữ chữ ký cũ. App đã có route thật thì không đăng ký lần nữa."""
    if application.view_functions.get("api_targeting_regions"):
        return
    _register_stub_targeting_routes(application)


def _register_stub_targeting_routes(application):
    """Proposed routes (DEV_TODO §2) as local stubs — data from builder fallbacks/mocks, no TikTok call."""
    from flask import jsonify, request
    import builder

    def _q():
        return (request.args.get('q') or '').strip().lower()

    def regions():
        q = _q()
        rows = [  # illustrative ids for the stub only
                {'id': '1562822', 'name': 'Việt Nam', 'region_code': 'VN', 'level': 'COUNTRY'},
                {'id': '1580578', 'name': 'Thành phố Hồ Chí Minh', 'region_code': 'VN', 'level': 'PROVINCE', 'parent_id': '1562822'},
                {'id': '1581129', 'name': 'Hà Nội', 'region_code': 'VN', 'level': 'PROVINCE', 'parent_id': '1562822'},
                {'id': '1605651', 'name': 'Thái Lan', 'region_code': 'TH', 'level': 'COUNTRY'}]
        items = [r for r in rows if not q or q in r['name'].lower()]
        return jsonify({'ok': True, 'items': items, 'fallback': False, 'warning': ''})

    def languages():
        q = _q()
        items = [{'id': c, 'name': n} for c, n in [('vi', 'Tiếng Việt'), ('en', 'Tiếng Anh'), ('th', 'Tiếng Thái')] if not q or q in n.lower()]
        return jsonify({'ok': True, 'items': items})

    def interests():
        q = _q()
        rows = [{'id': '10001', 'name': 'Làm đẹp và chăm sóc cá nhân', 'parent_name': 'Làm đẹp', 'level': 1},
                {'id': '10002', 'name': 'Trang điểm', 'parent_name': 'Làm đẹp', 'level': 2},
                {'id': '20001', 'name': 'Thời trang nữ', 'parent_name': 'Thời trang', 'level': 2}]
        items = [r for r in rows if not q or q in r['name'].lower()]
        return jsonify({'ok': True, 'items': items, 'fallback': True, 'warning': ''})

    application.add_url_rule('/api/targeting/regions', 'api_targeting_regions', regions)
    application.add_url_rule('/api/targeting/languages', 'api_targeting_languages', languages)
    application.add_url_rule('/api/targeting/interests', 'api_targeting_interests', interests)
