"""
中间件注册模块

从 main.py 提取，包含：
- 请求 ID
- CSRF 保护
- CORS 配置
- TrustedHost
- GZip 压缩
- 请求体大小限制（10MB）
- Prometheus 请求追踪
- 安全响应头

中间件执行顺序（请求进入时，由外到内；Starlette 中后注册的位于外层）：
1. 安全响应头
2. Prometheus 请求指标采集
3. 请求体大小限制（10MB）
4. GZip 响应压缩（>1000 bytes）
5. TrustedHost 主机头校验
6. CORS 跨域处理
7. CSRF token 校验（非 GET/HEAD 请求，豁免登录/登出）
8. 请求 ID 注入

注：2026-10-17 审计 P2-25 修正——此前 docstring 写的是注册顺序且漏列
request_id/security_headers，与实际执行顺序几乎相反。
"""

import ipaddress
import logging
import os
import re
import secrets
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from fastapi_app.core.config import settings

# 允许透传的 X-Request-ID 形态：仅安全字符且不超过 audit_log.request_id 的列宽（36）
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,36}")

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_SIZE = 10 * 1024 * 1024

# ---------------------------------------------------------------------------
# 安全降级登记（P0-10）
# 生产环境的安全能力缺失必须可观测、不静默：登记降级原因，由 /api/health 以
# degraded / security_degraded 字段暴露（保持既有状态码语义，不把整体误判为 503）。
# 注：原 CSRF/itsdangerous 触发点经逐字节核查不可达（try 内只 import ipaddress /
# secrets，均为标准库），常量与 except 分支已于 2026-10-01 按裁决删除，见 _setup_csrf。
# ---------------------------------------------------------------------------
_DEGRADED_REASONS: list[str] = []


def record_degradation(reason: str) -> None:
    """登记一条安全降级原因（幂等，进程级）。"""
    if reason not in _DEGRADED_REASONS:
        _DEGRADED_REASONS.append(reason)


def degraded_reasons() -> list[str]:
    """当前生效的安全降级原因（空列表 = 无降级）。"""
    return list(_DEGRADED_REASONS)


def clear_degradations() -> None:
    """清空降级登记（仅供测试重置进程级状态）。"""
    _DEGRADED_REASONS.clear()


_DEGRADED_REDIS_KEY = "security_degraded_reasons"
_DEGRADED_TTL = 300


async def publish_degradation(reason: str) -> None:
    """把降级原因广播到 Redis，供 /api/health 跨 worker 汇总（best-effort）。

    用**单个键存列表**而非按 reason 分键 + KEYS：KEYS 是 O(全键空间) 阻塞命令，
    而 /api/health 会被监督器高频轮询，不能给它加 Redis 阻塞点。
    并发读改写可能丢一次更新，但下次降级会重新登记，且 TTL 只 5 分钟。
    """
    record_degradation(reason)
    try:
        from fastapi_app.core.redis_wrapper import safe_get, safe_set

        remote = await safe_get(_DEGRADED_REDIS_KEY, [], context="安全降级原因")
        reasons = set(remote) if isinstance(remote, list) else set()
        reasons.add(reason)
        await safe_set(
            _DEGRADED_REDIS_KEY, sorted(reasons), timeout=_DEGRADED_TTL,
            context="安全降级原因",
        )
    except Exception as e:  # defensive: 降级上报本身不得影响主流程
        logger.debug("降级原因上报失败（忽略）: %s", e)


async def degraded_reasons_all() -> list[str]:
    """本地 + Redis 的降级原因并集（多 worker 下每个进程各报各的，必须汇总）。"""
    reasons = set(degraded_reasons())
    try:
        from fastapi_app.core.redis_wrapper import safe_get

        remote = await safe_get(_DEGRADED_REDIS_KEY, [], context="安全降级原因")
        if isinstance(remote, list):
            reasons.update(str(r) for r in remote)
    except Exception as e:  # defensive: 汇总失败时退回本地列表
        logger.debug("降级原因汇总失败（退回本地）: %s", e)
    return sorted(reasons)

# H-2（2026-09-29）：路径级请求体上限。全局 10MB 会把业务侧**已经声明支持**的更大
# 上传一并挡死（备份 500MB、Excel 导入 50MB），上线后首次整库还原/大导入即 413。
# 放宽只为让请求抵达端点，体积的真正校验仍由端点内的常量负责：
#   * 备份  -> services/backup/_constants.py::MAX_BACKUP_FILE_SIZE
#   * 导入  -> api/v1/endpoints/tasks.py::MAX_IMPORT_FILE_SIZE
# core 层不能 import services/backup（会与 backup 域形成循环依赖），故此处用常量 +
# 环境变量覆盖；tests/test_request_body_limit_paths.py 的 parity 用例锁住
# 「中间件上限 >= 业务声明上限」，防止两处漂移。
# ⚠️ 边缘 nginx 也要同步放行，见部署文件 config/nginx-windows.conf（**不是** config/nginx.conf）。
_BACKUP_UPLOAD_BODY_LIMIT = int(os.environ.get('MAX_BACKUP_UPLOAD_BYTES', str(512 * 1024 * 1024)))
_IMPORT_UPLOAD_BODY_LIMIT = int(os.environ.get('MAX_IMPORT_UPLOAD_BYTES', str(64 * 1024 * 1024)))

# M2（2026-10-25 上线前检查）：multipart 请求体 = 文件本体 + 边界/字段头开销（O>0）。
# 文件上限恰好等于请求体上限时，「合法的恰好 10MiB 文件」会因 multipart 开销
# F+O > 10MiB 在抵达端点**之前**被 413——端点级校验根本没机会执行。故对
# 「端点内按 10MiB 文件上限校验」的上传路径，外层 body 预算 =
# 文件上限 + multipart 余量（2MiB 覆盖边界/字段头；余量只放行到端点，真正的
# 文件级校验仍在端点常量，对用户承诺的 10MiB 语义不变）。
_MULTIPART_OVERHEAD_BYTES = 2 * 1024 * 1024
_EXCEL_UPLOAD_BODY_LIMIT = int(os.environ.get(
    'MAX_EXCEL_UPLOAD_BODY_BYTES', str(10 * 1024 * 1024 + _MULTIPART_OVERHEAD_BYTES)))

# M1（2026-10-31 评审）：无 Content-Length（chunked/流式）请求的**独立缓冲预算**。
# 生产链路 nginx 以 HTTP/1.0 反代且默认缓冲请求体（proxy_request_buffering on），
# 到达 uvicorn 的请求必然携带 Content-Length——chunked 只可能来自直连 :5002 的
# 手工/异常客户端。此前该分支沿用路径级上限（导入路径可达 64MB），每个并发请求
# 在中间件内缓冲 ~2×预算（chunk 列表 + join），构成内存放大面。现独立收紧为
# 2MB（MAX_CHUNKED_BODY_BYTES 可覆盖）：正常大上传请走 nginx（带 CL，不受影响）；
# 直连客户端超预算得到明确 413。备份路径维持 411 前置（见下方分支）。
_CHUNKED_BODY_LIMIT = int(os.environ.get('MAX_CHUNKED_BODY_BYTES', str(2 * 1024 * 1024)))

_PATH_BODY_LIMITS: tuple[tuple[str, int], ...] = (
    # 匿名 Web Vitals：小 JSON 即可，禁止借通用 10MB 预算放大内存与日志。
    ('/api/v1/monitoring/vitals', 64 * 1024),
    ('/api/v1/backup/', _BACKUP_UPLOAD_BODY_LIMIT),
    ('/api/v1/tasks/import-', _IMPORT_UPLOAD_BODY_LIMIT),
    # batch 七个导入端点 + packaging 上传：端点内文件上限 10MiB
    # （import_guard / production_summary / batch_import_parser 三处同口径声明）。
    ('/api/v1/batch/', _EXCEL_UPLOAD_BODY_LIMIT),
    # 精确到 packaging/upload：该前缀下其余 11 个端点是纯 JSON 小请求，整前缀
    # 放宽属扩大化（评审 finding 5）。middleware 是 startswith 匹配，写全路径即可。
    ('/api/v1/production-summary/packaging/upload', _EXCEL_UPLOAD_BODY_LIMIT),
    # 暂存导入 / 计划上传 / OCR / 板房上传：端点内均声明 10MiB 文件上限，
    # 但此前未进放宽名单，临界文件会在端点前被全局 10MB 拦成 413
    # （2026-10-30 审计 A-M8）。
    ('/api/v1/staging-orders/import', _EXCEL_UPLOAD_BODY_LIMIT),
    ('/api/v1/staging-stockins/import', _EXCEL_UPLOAD_BODY_LIMIT),
    ('/api/v1/staging-stockouts/import', _EXCEL_UPLOAD_BODY_LIMIT),
    ('/api/v1/production-plans/upload', _EXCEL_UPLOAD_BODY_LIMIT),
    ('/api/v1/plans/upload', _EXCEL_UPLOAD_BODY_LIMIT),
    # OCR 端点刻意维持全局 10MB：端点自身按「单文件 10MB」校验并返回 400，
    # 中间件若放宽会让 test_oversized_rejected_by_middleware 的 413 契约失效。
)


def max_body_size_for_path(path: str) -> int:
    """返回该请求路径允许的最大请求体字节数。

    只有业务侧已声明上限的路径放宽，其余路径维持全局 10MB。
    """
    for prefix, limit in _PATH_BODY_LIMITS:
        if path.startswith(prefix):
            return limit
    return MAX_REQUEST_BODY_SIZE


def _body_too_large_response(limit: int) -> Response:
    mb = limit // 1024 // 1024
    return Response(
        content=f'{{"detail":"请求体过大，最大允许{mb}MB"}}',
        status_code=413,
        media_type="application/json",
    )

def _route_metric_endpoint(request: Request) -> str:
    """只使用路由模板作为指标标签；未匹配请求统一归入固定桶。"""
    route = request.scope.get('route')
    path = getattr(route, 'path', None)
    return path if isinstance(path, str) and path else '{unmatched}'


def setup_middleware(app: FastAPI) -> None:
    """注册所有中间件到 FastAPI 应用"""

    _setup_request_id(app)
    _setup_csrf(app)
    _setup_cors(app)
    _setup_trusted_host(app)
    _setup_gzip(app)
    _setup_body_size_limit(app)
    _setup_prometheus(app)
    _setup_security_headers(app)


def _setup_request_id(app: FastAPI) -> None:
    """X-Request-ID 中间件 - 链路追踪支持

    - 从请求头 X-Request-ID 读取，无则生成 UUID 前8位
    - 保存到 request.state.request_id 供业务/审计使用
    - 注入响应头 X-Request-ID 返回给客户端
    """

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        incoming_rid = request.headers.get("X-Request-ID")
        # P1（2026-10-24）：客户端请求头必须校验后再采用。原先原样透传任意长度/字符，
        # 而 audit_log.request_id 是 varchar(36) —— 带 37+ 字符的 X-Request-ID 会让
        # 审计批量 INSERT 以 22001 失败，整批审计条目丢失（可主动规避本人操作审计）。
        # 只接受 [A-Za-z0-9_-] 且 ≤36 字符，其余回退为服务端生成。
        if incoming_rid and not _REQUEST_ID_RE.fullmatch(incoming_rid):
            incoming_rid = None
        request_id = incoming_rid or str(uuid.uuid4())[:8]
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    logger.info("X-Request-ID 链路追踪中间件已启用")


_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

_CSRF_EXEMPT_PATHS = frozenset({
    "/api/v1/auth/login",
    # web vitals 上报使用 sendBeacon，无法携带自定义 header，豁免 CSRF
    "/api/v1/monitoring/vitals",
})

_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _csrf_cookie_secure() -> bool:
    """CSRF cookie 是否打 ``Secure``。

    运行时判定而非 import 时固化：测试进程会先设 APP_ENV=test 再 import main.py，
    固化的话 monkeypatch APP_ENV=production 后仍读不到「生产默认 true」。
    语义：显式 ``CSRF_COOKIE_SECURE`` 优先，否则生产默认 true、非生产 false。
    """
    return os.getenv(
        "CSRF_COOKIE_SECURE",
        "true" if settings.is_production else "",
    ).lower() in ("true", "1", "yes")


def _is_lan_ip(ip_str: str) -> bool:
    """是否内网段地址（CSRF 攻击几乎不可能来自内网，开发环境据此豁免）。"""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip in net for net in _LAN_NETWORKS)


def _is_csrf_origin_allowed(origin: str | None, *, is_production: bool) -> bool:
    """Origin 白名单判定（仅用于 **仅带 Bearer** 的请求）。

    生产：必须与 ``BACKEND_CORS_ORIGINS`` 精确匹配（尾斜杠归一）；
    开发：内置本地端口集合 + ``DEV_CORS_ORIGINS`` 追加项。
    """
    if not origin:
        return False
    candidate = origin.rstrip('/')
    if is_production:
        return any(candidate == o.rstrip('/') for o in settings.BACKEND_CORS_ORIGINS)
    dev_origins = {
        "http://localhost",
        "http://localhost:3000",
        "http://localhost:5173",
        "http://localhost:4173",
        "http://localhost:8080",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8080",
    }
    extra = os.getenv('DEV_CORS_ORIGINS', '')
    if extra:
        dev_origins.update(o.strip().rstrip('/') for o in extra.split(',') if o.strip())
    return candidate in dev_origins


def _csrf_double_submit_ok(request: Request) -> bool:
    """double-submit 判定：cookie 与请求头都存在且等值。"""
    csrf_cookie = request.cookies.get("fastapi_csrf_token")
    csrf_header = request.headers.get("X-CSRF-Token")
    if not csrf_cookie or not csrf_header:
        return False
    return secrets.compare_digest(csrf_cookie, csrf_header)


def csrf_denial(request: Request) -> Response | None:
    """CSRF 判定（纯函数）：返回 403 响应表示拒，None 表示放行。

    分支矩阵（B10，2026-12-04 审核：原 ``_setup_csrf`` 162 行 / CC 34）：
    1. 非生产 + 内网来源 → 豁免（纯内网直连调试场景；生产必须经反代，故不豁免）；
    2. 豁免路径（登录 / vitals）、非 ``/api/`` 路径、安全方法 → 放行；
    3. 仅 Bearer（无 cookie）→ 校验 Origin 白名单；
    4. 无 Bearer → double-submit（cookie + X-CSRF-Token 等值）；
    5. **两者都有** → 若带会话 cookie（access/refresh）则按 double-submit 收口，
       否则视为正常 Bearer 客户端（它们每次响应都会拿到 csrf cookie）。
       缺这条会让「伪造 Bearer 头 + 受害者 cookie」绕过全部校验
       （2026-10-17 审计 F-BE-CORE-07）。
    """
    is_production = settings.is_production

    if not is_production:
        client_ip = request.client.host if request.client else None
        if client_ip and _is_lan_ip(client_ip):
            return None

    path = request.url.path
    if (
        path in _CSRF_EXEMPT_PATHS
        or not path.startswith("/api/")
        or request.method.upper() in _CSRF_SAFE_METHODS
    ):
        return None

    has_bearer = request.headers.get("authorization", "").startswith("Bearer ")
    # 「是否带 cookie」用**任意** cookie 判据（与改造前逐字一致）：本中间件每次响应都
    # 下发 fastapi_csrf_token，若只认会话 cookie，带 cookie jar 的 Bearer 客户端会从
    # 第二个写请求起被一律 403（e2e 写路径用例、contract_snapshot 都会踩到）。
    has_any_cookie = bool(request.cookies)
    # 「是否带会话 cookie」只看 access/refresh 两个键：缺这条会让「伪造 Bearer 头 +
    # 受害者 cookie」绕过全部校验（2026-10-17 审计 F-BE-CORE-07）。
    has_session_cookie = bool(
        request.cookies.get("access_token") or request.cookies.get("refresh_token")
    )

    if has_bearer and not has_any_cookie:
        origin = request.headers.get("origin") or request.headers.get("referer")
        if not _is_csrf_origin_allowed(origin, is_production=is_production):
            logger.warning("CSRF保护：Bearer Token请求Origin验证失败: %s", origin)
            return JSONResponse(status_code=403, content={"detail": "跨站请求被拒绝"})
        return None

    if not has_bearer or has_session_cookie:
        if not _csrf_double_submit_ok(request):
            return JSONResponse(status_code=403, content={"detail": "CSRF token 验证失败"})
    return None


def _write_csrf_cookie(request: Request, response: Response) -> None:
    """回写 CSRF cookie。

    仅在请求**未携带**有效 CSRF cookie 时生成新 token：此前每次响应（含 GET）都轮换
    cookie，浏览器多标签/并发请求下旧 cookie 会被新值覆盖，导致基于 cookie 的校验偶发 403。

    ``Secure`` 必须随**实际请求 scheme** 判定，不能只看全局 is_production：浏览器只对
    可信来源（https / localhost / 127.0.0.1）接受 Secure cookie，局域网明文 HTTP
    （如 http://192.168.0.95:3000）会直接丢弃 ⇒ 前端读不到 token ⇒ 所有写请求 403。
    ``CSRF_COOKIE_SECURE`` 的语义是「https 下是否打 Secure」，不具备「明文 HTTP 强制开启」
    的能力（对 _is_https 硬门控）——强制开启只会复现上面那次故障。
    """
    csrf_token = request.cookies.get("fastapi_csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
    )
    has_bearer = request.headers.get("authorization", "").startswith("Bearer ")
    secure = _csrf_cookie_secure() if (is_https and not has_bearer) else False
    response.set_cookie(
        key="fastapi_csrf_token",
        value=csrf_token,
        max_age=86400,
        # httponly=False 是 double-submit 的固有设计：前端必须能读它才能回填
        # X-CSRF-Token；会话凭据本身（access/refresh）始终 httpOnly。
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )
    if has_bearer:
        # 只有 Bearer 客户端读不到 cookie，用响应头带回
        response.headers["X-CSRF-Token"] = csrf_token


def _setup_csrf(app: FastAPI) -> None:
    """注册 CSRF 中间件（判定本身在 :func:`csrf_denial`，可脱离 app 单测）。"""

    @app.middleware("http")
    async def conditional_csrf_middleware(request: Request, call_next):
        denial = csrf_denial(request)
        if denial is not None:
            return denial
        response = await call_next(request)
        _write_csrf_cookie(request, response)
        return response

    logger.info("CSRF 配置：API 变更请求需验证 CSRF token，Bearer Token 请求验证 Origin")


def _setup_security_headers(app: FastAPI) -> None:
    """安全响应头中间件

    CSP 策略说明：
    - 生产环境移除 'unsafe-eval'（仅 Vite HMR 需要）
    - 生产环境 style-src 使用 per-request nonce 替代 'unsafe-inline'（防 XSS 注入）
    - 开发环境保留 'unsafe-inline'（Vue 内联样式 + HMR 需要）
    - frame-ancestors 'none' 防止点击劫持
    """
    is_production = settings.is_production

    # 生产环境 WSS 域名白名单：从 WS_ALLOWED_ORIGINS 读取（逗号分隔）
    # 未配置时回退到 'wss:'（保持向后兼容，但日志告警）
    _ws_origins_raw = os.getenv("WS_ALLOWED_ORIGINS", "")
    if is_production and _ws_origins_raw:
        _ws_sources = " ".join(
            f"wss://{o.strip()}" for o in _ws_origins_raw.split(",") if o.strip()
        )
        _connect_src = f"'self' {_ws_sources}" if _ws_sources else "'self'"
    elif is_production:
        logger.warning("生产环境未配置 WS_ALLOWED_ORIGINS，CSP connect-src 回退到 wss:（建议收紧）")
        _connect_src = "'self' wss:"
    else:
        _connect_src = "'self' ws: wss:"

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        # 为每个请求生成唯一 CSP nonce
        import secrets as _secrets
        _csp_nonce = _secrets.token_urlsafe(16)
        request.state.csp_nonce = _csp_nonce

        response = await call_next(request)

        # 动态构建 CSP（包含 per-request nonce）
        if is_production:
            csp = (
                "default-src 'self'; "
                "script-src 'self'; "
                f"style-src 'self' 'nonce-{_csp_nonce}'; "
                "img-src 'self' data: blob:; "
                "font-src 'self' data:; "
                f"connect-src {_connect_src}; "
                "frame-ancestors 'none'; "
                "base-uri 'self'; "
                "form-action 'self'"
            )
        else:
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "font-src 'self' data:; "
                f"connect-src {_connect_src}; "
                "frame-ancestors 'none'; "
                "base-uri 'self'; "
                "form-action 'self'"
            )

        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        if is_production:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
        return response

    mode_label = "生产（无 unsafe-eval/ws:）" if is_production else "开发（含 unsafe-eval/ws:）"
    logger.info("安全头部已配置（CSP 模式: %s）", mode_label)


def _setup_cors(app: FastAPI) -> None:
    is_dev = not settings.is_production
    if is_dev:
        _dev_origins = [
            "http://localhost",
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:4173",
            "http://localhost:8080",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8080",
        ]
        # 额外开发环境 origin 可通过环境变量 DEV_CORS_ORIGINS 添加（逗号分隔）
        extra_origins = os.getenv('DEV_CORS_ORIGINS', '')
        if extra_origins:
            _dev_origins.extend(o.strip() for o in extra_origins.split(',') if o.strip())
        app.add_middleware(
            CORSMiddleware,
            allow_origins=_dev_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Accept", "Origin", "X-CSRF-Token"],
            expose_headers=["X-CSRF-Token"],
        )
    else:
        # 生产环境 CORS 源通过 CORS_ORIGINS 环境变量配置
        # Capacitor 移动端如需 null 源，需显式添加: CORS_ORIGINS=https://erp.example.com,null
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.BACKEND_CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
            expose_headers=["X-CSRF-Token"],
        )


def _setup_trusted_host(app: FastAPI) -> None:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.ALLOWED_HOSTS,
    )


def _setup_gzip(app: FastAPI) -> None:
    """启用 GZip 压缩（默认始终开启，由显式环境变量关闸）。

    此前按 `settings.is_production` 推断「生产环境由 Nginx 统一压缩」，把「谁能
    压缩」这个**运行时事实**硬编码成了环境名推断。实测（2026-09-17）nginx 缺席时
    全站零压缩：/metrics 从 gzip 后约 2.5KB 膨胀到 18.7KB，传输浪费约 86%。
    所谓「双重压缩」担忧不成立——nginx 对**已带 Content-Encoding 的**上游响应
    不会二次压缩；反之漏压缩是 3-8 倍传输浪费的实打实损失。
    确需关闸时用显式环境变量 APP_GZIP_DISABLED=true，而非靠环境名推断。
    """
    if os.getenv("APP_GZIP_DISABLED", "").strip().lower() in ("true", "1", "yes"):
        logger.info("GZip 压缩已被 APP_GZIP_DISABLED 显式关闭")
        return
    app.add_middleware(GZipMiddleware, minimum_size=1000)


def _setup_body_size_limit(app: FastAPI) -> None:
    @app.middleware("http")
    async def limit_request_body_size(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH"):
            limit = max_body_size_for_path(request.url.path)
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > limit:
                        return _body_too_large_response(limit)
                except ValueError:
                    return Response(
                        content='{"detail":"无效的Content-Length"}',
                        status_code=400,
                        media_type="application/json",
                    )
            else:
                # 无 Content-Length（chunked/流式上传）：备份路径要求带长度（nginx 正常
                # 代理会带），否则 411；其余路径按 M1 独立预算 min(路径上限, 2MB) 计数，
                # 边读边判、超限即拒——不允许借 chunked 绕过任何路径级上限，也不给
                # 直连客户端 64MB 级的内存放大面（见 _CHUNKED_BODY_LIMIT 注释）。
                if request.url.path.startswith('/api/v1/backup'):
                    return Response(
                        content='{"detail":"备份上传必须携带 Content-Length"}',
                        status_code=411,
                        media_type="application/json",
                    )
                no_length_limit = min(limit, _CHUNKED_BODY_LIMIT)
                received = 0
                chunks: list[bytes] = []
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > no_length_limit:
                        return _body_too_large_response(no_length_limit)
                    chunks.append(chunk)
                request._body = b"".join(chunks)
        response = await call_next(request)
        response.headers["X-API-Version"] = "v1"
        return response


def _setup_prometheus(app: FastAPI) -> None:
    try:
        from fastapi_app.core.metrics import (
            METRICS_AVAILABLE,
            REQUEST_COUNT,
            REQUEST_LATENCY,
            REQUESTS_IN_PROGRESS,
        )
    except ImportError:
        return

    if not METRICS_AVAILABLE:
        return

    @app.middleware("http")
    async def prometheus_middleware(request: Request, call_next):
        # P1-14②（2026-11-17 审计）：/api/health 与 /api/health/db 不再整体跳过 ——
        # 两个都是**字面量路径**（label 基数固定），跳过它们换来的只有「端点慢了
        # 看不见」：实测生产 20 条慢请求里没有一条 /api/health，而 erp-prod.log 里
        # 已有 373 次探针 TimeoutError，端到端无法归因。保留 /metrics、/、/nginx-health
        # 的跳过（前三者由各自的抓取/探活机制覆盖，且 / 会随任意路径建 label）。
        skip_paths = {"/metrics", "/", "/nginx-health"}
        if request.url.path in skip_paths:
            return await call_next(request)

        method = request.method
        # 路由匹配发生在 call_next 内；匹配前不能使用原始 URL，否则任意 404 路径
        # 都会创建永久 label。in-progress 在匹配前统一归入固定 pending 桶。
        pending_endpoint = '{pending}'
        REQUESTS_IN_PROGRESS.labels(method=method, endpoint=pending_endpoint).inc()
        start_time = time.time()

        try:
            response = await call_next(request)
            status = response.status_code
        except Exception:  # defensive: record metrics for unexpected errors before re-raising
            status = 500
            raise
        finally:
            elapsed = time.time() - start_time
            endpoint = _route_metric_endpoint(request)
            REQUEST_COUNT.labels(method=method, endpoint=endpoint, status=status).inc()
            REQUEST_LATENCY.labels(method=method, endpoint=endpoint).observe(elapsed)
            REQUESTS_IN_PROGRESS.labels(method=method, endpoint=pending_endpoint).dec()
            if elapsed > 3.0:
                logger.warning(
                    "慢请求: %s %s → %s (%.2fs)",
                    method, endpoint, status, elapsed,
                )

        return response
