"""B10 回归：CSRF 判定分支矩阵（2026-12-04 审核）。

背景：`_setup_csrf` 原先是一个 162 行 / CC 34 的嵌套函数，五种情形混在一起
（内网豁免 / 豁免路径 / 仅 Bearer / 仅 cookie / 两者都有）。每条分支都对应一次
真实事故：

- 仅 Bearer 走 Origin 白名单 ← 否则浏览器跨站写请求可用 Bearer 头伪装；
- 「Bearer + 会话 cookie」必须按 double-submit 收口 ← 否则
  `credentials:'include'` + 伪造 Bearer 头即可借受害者 cookie 认证
  （2026-10-17 审计 F-BE-CORE-07）；
- 「Bearer + 仅 csrf cookie」必须放行 ← 否则带 cookie jar 的 Bearer 客户端
  从第二个写请求起一律 403（e2e / contract_snapshot 都踩过）。

本文件直接测拆分后的纯函数 `csrf_denial(request)`，不需要起 app。
变异锚点：
- 删掉 `has_session_cookie` 分支 → 第 5 条变红；
- 把 `has_any_cookie` 改成 `has_session_cookie` → 第 3 条变红；
- 豁免列表去掉 vitals → 第 2 条变红。
"""
from __future__ import annotations

import pytest
from starlette.requests import Request

from fastapi_app.core import middleware


def _make_request(
    *,
    path: str = '/api/v1/orders',
    method: str = 'POST',
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    client: tuple[str, int] | None = ('10.1.2.3', 12345),
) -> Request:
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if cookies:
        cookie_header = '; '.join(f'{k}={v}' for k, v in cookies.items())
        raw_headers.append((b'cookie', cookie_header.encode()))
    scope = {
        'type': 'http',
        'method': method,
        'path': path,
        'query_string': b'',
        'headers': raw_headers,
        'scheme': 'http',
        'server': ('test', 80),
        'client': client,
    }
    return Request(scope)


@pytest.fixture(autouse=True)
def _force_production(monkeypatch):
    """默认按生产口径测（内网豁免在非生产下会短路，掩盖其余分支）。

    ``is_production`` 是**只读属性**（按请求读 APP_ENV），只能改环境变量。
    """
    monkeypatch.setenv('APP_ENV', 'production')
    assert middleware.settings.is_production is True, 'APP_ENV=production 未生效，本文件失去意义'


def test_lan_bypass_only_in_dev(monkeypatch):
    """非生产 + 内网 IP → 豁免；生产（同 IP）→ 仍校验。"""
    req = _make_request(client=('192.168.1.10', 5000))

    monkeypatch.setenv('APP_ENV', 'test')
    assert middleware.settings.is_production is False
    assert middleware.csrf_denial(req) is None, '开发环境内网直连应豁免'

    monkeypatch.setenv('APP_ENV', 'production')
    assert middleware.settings.is_production is True
    assert middleware.csrf_denial(req) is not None, '生产环境不得豁免内网来源'


@pytest.mark.parametrize('path,method', [
    ('/api/v1/auth/login', 'POST'),
    ('/api/v1/monitoring/vitals', 'POST'),
    ('/api/v1/orders', 'GET'),
    ('/static/uploads/x.png', 'POST'),
])
def test_exempt_paths_and_safe_methods(path, method):
    assert middleware.csrf_denial(_make_request(path=path, method=method)) is None


def test_bearer_only_requires_allowed_origin(monkeypatch):
    monkeypatch.setattr(
        middleware.settings, 'BACKEND_CORS_ORIGINS', ['https://erp.example.com'], raising=False,
    )
    bearer = {'authorization': 'Bearer abc'}

    denied = middleware.csrf_denial(_make_request(headers=bearer))
    assert denied is not None and denied.status_code == 403

    ok = middleware.csrf_denial(_make_request(
        headers={**bearer, 'origin': 'https://erp.example.com'},
    ))
    assert ok is None


def test_bearer_with_only_csrf_cookie_passes():
    """带 cookie jar 的 Bearer 客户端：此前的 403 回归点。"""
    req = _make_request(
        headers={'authorization': 'Bearer abc'},
        cookies={'fastapi_csrf_token': 't'},
    )
    assert middleware.csrf_denial(req) is None, (
        'Bearer + 仅 csrf cookie 必须放行，否则带 cookie jar 的客户端第二个写请求起全 403'
    )


def test_bearer_plus_session_cookie_requires_double_submit():
    """F-BE-CORE-07：伪造 Bearer 头 + 受害者会话 cookie 必须被 double-submit 拦住。"""
    req = _make_request(
        headers={'authorization': 'Bearer forged'},
        cookies={'access_token': 'victim', 'fastapi_csrf_token': 't'},
    )
    denied = middleware.csrf_denial(req)
    assert denied is not None and denied.status_code == 403, (
        '带会话 cookie 的 Bearer 请求必须校验 double-submit，否则可借受害者 cookie 认证'
    )

    ok = middleware.csrf_denial(_make_request(
        headers={'authorization': 'Bearer forged', 'X-CSRF-Token': 't'},
        cookies={'access_token': 'victim', 'fastapi_csrf_token': 't'},
    ))
    assert ok is None


def test_cookie_only_requires_double_submit():
    denied = middleware.csrf_denial(_make_request(cookies={'access_token': 'a'}))
    assert denied is not None and denied.status_code == 403

    ok = middleware.csrf_denial(_make_request(
        headers={'X-CSRF-Token': 't'},
        cookies={'access_token': 'a', 'fastapi_csrf_token': 't'},
    ))
    assert ok is None


def test_double_submit_mismatch_is_rejected():
    denied = middleware.csrf_denial(_make_request(
        headers={'X-CSRF-Token': 'wrong'},
        cookies={'access_token': 'a', 'fastapi_csrf_token': 't'},
    ))
    assert denied is not None and denied.status_code == 403
