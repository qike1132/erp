"""
Web Vitals 监控端点 - 接收并持久化前端真实用户体验指标

数据流
------
    前端 utils/webVitals.ts
      └─ navigator.sendBeacon ──> POST /api/v1/monitoring/vitals
                                      ├─> web_vital 表（持久化，形成可验收基线）
                                      └─> 进程内 deque（/summary 的快速回退路径）

**为什么要落库**（本模块 2026-09-14 改造的核心动因）
----------------------------------------------------
此前指标只存在**进程内存**（`dict[str, deque]`），有三个硬伤，导致
"前端体验提升 X%" 永远无法验收：

1. 重启即丢 —— 无法形成跨时间基线；
2. 多 worker 各自独立（本模块原 docstring 自认 per-worker）；
3. 仅 poor / needs-improvement 打日志，正常样本不落任何地方。

**未认证端点的防护**
--------------------
sendBeacon 无法携带 auth header，故本端点按设计不认证。写入侧因此自带四层
防护，**不依赖全局限流**（限流由 `RATE_LIMIT_ENABLED` 控制，默认开启；本端点
的 30/minute 限制实际生效）：

1. 单请求批次上限 `_MAX_BATCH`；
2. **取值域白名单**（2026-12-04 审核 B2）：`name` 仅限 Web Vitals 标准指标名，
   `rating` 仅限三档；`path` 只保留本站相对路径（丢弃 host/query/fragment）。
   非法样本丢弃并计数告警 —— 否则内网任意主机可灌任意 name 污染聚合维度；
3. 保留期清理 `_RETENTION_DAYS`，进程内节流至 `_CLEANUP_INTERVAL_SECONDS` 一次；
4. 落库失败**熔断**（`_persist_disabled`）—— 表未迁移或持续失败时短路后续写入，
   只告警一次，绝不拖慢或影响上报链路。
"""
import logging
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError

from fastapi_app.core.database import get_async_db_context
from fastapi_app.core.deps import get_current_user_id
from fastapi_app.core.limiter import limiter, rate_limit_key
from fastapi_app.shared_models import WebVital

logger = logging.getLogger(__name__)
# POST /vitals：由前端 sendBeacon 上报，无法携带 auth header，因此不作认证（router.py 也不注入全局 dependency）
# GET /vitals/summary：管理端查看汇总数据，需要登录认证，在端点函数参数中单独声明 Depends
router = APIRouter()

# 单请求批次上限（前端已按 5s 节流，此处为防御性上限）
_MAX_BATCH = 50
# 进程内统计窗口：仅供 /summary 在落库不可用时回退，不作为数据源
_MAX_ENTRIES = 500
_MAX_KEYS = 100
# 保留期：超期样本被清理，防止未认证端点导致表无限增长
_RETENTION_DAYS = 30
# 清理节流：避免每个上报请求都跑一次 DELETE
_CLEANUP_INTERVAL_SECONDS = 3600
# 落库失败后的重试冷却：熔断期间短路写入，冷却结束自动重试
# （自愈设计 —— 若因"迁移尚未执行"而失败，执行迁移后无需重启进程即可恢复）
_PERSIST_RETRY_SECONDS = 300

# 落库失败时的兜底异常集合（与 core/database.py 的宽容处理口径一致）
_PERSIST_ERRORS = (SQLAlchemyError, RuntimeError, OSError, ValueError)



class VitalEntry(BaseModel):
    # 匿名入口：字段上界同时约束进程内 key、日志与 DB，禁止超长字符串放大。
    name: str = Field(max_length=16)
    value: float = Field(allow_inf_nan=False)
    rating: str = Field(max_length=24)
    delta: float = Field(allow_inf_nan=False)
    navigationType: str = Field(max_length=24)
    timestamp: int = Field(ge=0)


class VitalsPayload(BaseModel):
    vitals: list[VitalEntry]


class VitalsReceiveResponse(BaseModel):
    ok: bool = True
    error: str = ""
    # 落库是否成功。前端 sendBeacon 不读响应，此字段用于排查"表为空"的原因
    # （最常见：迁移 pg_standalone_041_web_vital 尚未执行）。
    persisted: bool = False


class VitalsSummaryResponse(BaseModel):
    note: str = ""
    metrics: dict = {}


_vital_stats: dict[str, deque[float]] = {}
_last_cleanup_at: float = 0.0
# 熔断截止时刻（monotonic）。在此之前短路写入，避免每请求都失败并刷日志。
_persist_disabled_until: float = 0.0


# ---------------------------------------------------------------------------
# 匿名入口的取值域约束（2026-12-04 代码审核 B2）
# ---------------------------------------------------------------------------
# 本端点是**匿名**的（sendBeacon 带不了鉴权头），此前 name / rating 只做长度截断，
# 内网任意主机都能往 web_vital 灌任意字符串：污染 /vitals/summary 的聚合维度
# （每个新 name 都是一条新的统计行），也让「前端体验基线」失去可比性。
#
# 现在按 Web Vitals 标准指标名做白名单。清单与前端 utils/webVitals.ts 注册的
# 回调保持一致（onLCP/onCLS/onINP/onTTFB + FCP 兼容旧版），rating 用库的三档。
_ALLOWED_VITAL_NAMES = frozenset({'LCP', 'CLS', 'INP', 'TTFB', 'FCP'})
_ALLOWED_VITAL_RATINGS = frozenset({'good', 'needs-improvement', 'poor'})

# 被拒样本计数（进程级）+ 节流告警：让「有人在灌脏数据」可见，而不是静默丢弃。
_rejected_sample_count = 0
_rejected_warned_at = 0.0
_REJECTED_WARN_INTERVAL_SECONDS = 300

# path 落库上限（与 _persist 里的 path[:500] 同量级，这里先收窄到路由长度量级）
_MAX_VITAL_PATH_LENGTH = 200


def _is_valid_vital(entry: VitalEntry) -> bool:
    """指标名与评级必须落在白名单内（其余字段由 Pydantic 的长度/数值约束兜住）。"""
    return (
        entry.name in _ALLOWED_VITAL_NAMES
        and entry.rating in _ALLOWED_VITAL_RATINGS
    )


def _note_rejected(count: int) -> None:
    """记录被白名单拒绝的样本数；告警按 5 分钟节流，避免刷日志。"""
    global _rejected_sample_count, _rejected_warned_at
    _rejected_sample_count += count
    now = time.monotonic()
    if now - _rejected_warned_at < _REJECTED_WARN_INTERVAL_SECONDS:
        return
    _rejected_warned_at = now
    logger.warning(
        'WebVitals: 已丢弃 %d 个非白名单样本（累计 %d）。合法指标名=%s，评级=%s。'
        '若前端新增指标，需同步 _ALLOWED_VITAL_NAMES。',
        count, _rejected_sample_count,
        sorted(_ALLOWED_VITAL_NAMES), sorted(_ALLOWED_VITAL_RATINGS),
    )


def _normalize_path(referer: str) -> str:
    """从 Referer 提取**本站相对路径**；无法解析返回空串（不落库）。

    为什么不直接落 referer（2026-12-04 审核 B2）：
    1. referer 是完整 URL，查询串可能带业务参数（如 ?customer=某客户名），
       落进 web_vital.path 属于把业务数据复制到监控表；
    2. 外部源可灌任意长文本（原实现只做 500 字符截断，仍可写满整列）。
    这里只保留 path 部分并限长，host/query/fragment 一律丢弃。
    """
    if not referer:
        return ''
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(referer)
    except ValueError:
        return ''
    # 无 scheme 的相对路径（如 `/report/daily`）是合法输入，直接放行。
    # 有 scheme 时只认 http/https：`file:///c:/x` 会解析出 `/c:/x`，
    # `javascript:alert(1)` 也可能带出以 / 开头的 path——它们都不是本站页面。
    if parts.scheme and parts.scheme not in ('http', 'https'):
        return ''
    path = parts.path or ''
    if not path.startswith('/'):
        return ''
    return path[:_MAX_VITAL_PATH_LENGTH]


def _safe_log_text(value: str, limit: int) -> str:
    """匿名日志字段统一截断并转义换行，避免磁盘放大与日志伪造。"""
    return value.replace('\r', '\\r').replace('\n', '\\n')[:limit]


def _remember(entry: VitalEntry) -> None:
    """写入进程内统计（/summary 的降级数据源）。"""
    key = f"{entry.name[:16]}:{entry.rating[:24]}"
    if key not in _vital_stats:
        if len(_vital_stats) >= _MAX_KEYS:
            return
        _vital_stats[key] = deque(maxlen=_MAX_ENTRIES)
    _vital_stats[key].append(entry.value)


async def _maybe_cleanup() -> None:
    """按保留期删除过期样本。

    节流标志在 await 之前同步置位 —— asyncio 单线程下这可正确阻止
    并发请求同时触发清理（惊群）。
    """
    global _last_cleanup_at
    now = time.monotonic()
    if now - _last_cleanup_at < _CLEANUP_INTERVAL_SECONDS:
        return
    _last_cleanup_at = now

    cutoff = datetime.now(UTC) - timedelta(days=_RETENTION_DAYS)
    async with get_async_db_context() as db:
        await db.execute(delete(WebVital).where(WebVital.created_at < cutoff))
    logger.info('WebVitals 已清理 %s 天前的历史样本', _RETENTION_DAYS)


async def _persist(entries: list[VitalEntry], path: str) -> bool:
    """把**已通过白名单**的上报样本写入 web_vital 表。

    任何失败都不得影响上报链路 —— 前端 sendBeacon 是 fire-and-forget，
    但异常若冒泡会导致 500，污染错误率指标。故此处全量兜底并熔断。

    入参约束：`entries` 必须已经过 `_is_valid_vital` 过滤、`path` 必须已经过
    `_normalize_path` 归一（只含本站相对路径）。本函数不再重复校验——
    校验只在入口做一次，避免两处口径漂移。
    """
    global _persist_disabled_until
    if time.monotonic() < _persist_disabled_until:
        return False
    try:
        async with get_async_db_context() as db:
            db.add_all([
                WebVital(
                    name=e.name[:16],
                    value=e.value,
                    rating=e.rating[:24],
                    delta=e.delta,
                    navigation_type=(e.navigationType or '')[:24] or None,
                    path=path[:500] or None,
                )
                for e in entries
            ])
    except _PERSIST_ERRORS as exc:
        _persist_disabled_until = time.monotonic() + _PERSIST_RETRY_SECONDS
        logger.warning(
            'WebVitals 落库失败，%s 秒内不再重试。请确认已执行迁移 '
            'pg_standalone_041_web_vital：%s', _PERSIST_RETRY_SECONDS, exc,
        )
        return False

    # 清理失败不应影响落库结果，单独兜底
    try:
        await _maybe_cleanup()
    except _PERSIST_ERRORS:
        logger.warning('WebVitals 保留期清理失败（不影响上报）', exc_info=True)
    return True


async def _summarize_from_db(hours: int) -> dict:
    """按指标名 × 评级聚合，返回 count / avg / p95。"""
    cutoff = datetime.now(UTC) - timedelta(hours=hours)
    async with get_async_db_context() as db:
        rows = (await db.execute(
            select(
                WebVital.name,
                WebVital.rating,
                func.count().label('n'),
                func.avg(WebVital.value).label('avg_value'),
                func.percentile_cont(0.95).within_group(WebVital.value).label('p95'),
            )
            .where(WebVital.created_at >= cutoff)
            .group_by(WebVital.name, WebVital.rating)
        )).all()

    result: dict[str, dict] = {}
    for name, rating, n, avg_value, p95 in rows:
        result.setdefault(name, {})[rating] = {
            'count': int(n),
            'avg': round(float(avg_value), 1),
            'p95': round(float(p95), 1),
        }
    return result


def _summarize_from_memory() -> dict:
    """进程内统计（降级路径，多 worker 各自独立）。"""
    result: dict[str, dict] = {}
    for key, values in _vital_stats.items():
        # rsplit 而非 split：name 来自**未认证**的 POST /vitals，可含 ':'，
        # 用 split 会返回 3+ 项直接 ValueError（该分支在 except 内抛出、无人兜底 → 500）。
        name, rating = key.rsplit(':', 1)
        vals = list(values)
        result.setdefault(name, {})[rating] = {
            'count': len(vals),
            'avg': round(sum(vals) / len(vals), 1) if vals else 0,
            'p95': round(sorted(vals)[min(int(len(vals) * 0.95) - 1, len(vals) - 1)], 1) if len(vals) > 1 else round(vals[0], 1) if vals else 0,
        }
    return result


@router.post("/vitals", response_model=VitalsReceiveResponse)
@limiter.limit("30/minute", key_func=rate_limit_key)  # M-1：匿名端点（sendBeacon 带不了鉴权头），靠 IP/用户限流挡存储洪泛；P0-6(d) 显式绑键
async def receive_vitals(payload: VitalsPayload, request: Request):
    if len(payload.vitals) > _MAX_BATCH:
        return {"ok": False, "error": "batch too large", "persisted": False}

    # 2026-12-04 审核 B2：匿名入口必须做取值域校验。只收 Web Vitals 标准指标名
    # 与三档评级，其余一律丢弃并计数告警——否则内网任意主机都能灌任意 name，
    # 把 /vitals/summary 的聚合维度撑成不可比的脏数据。
    accepted = [v for v in payload.vitals if _is_valid_vital(v)]
    rejected = len(payload.vitals) - len(accepted)
    if rejected:
        _note_rejected(rejected)
    if not accepted:
        # 全部非法：不落库、不入进程内统计，但仍返回 200（sendBeacon 不读响应，
        # 返回错误码只会让前端把整批丢掉，反而丢失同批的合法样本）。
        return {"ok": True, "persisted": False}

    # 只保留本站相对 path（丢弃 host/query/fragment）：referer 的查询串可能带业务
    # 参数，复制进监控表属于数据扩散；外部源也可灌任意长文本。
    path = _normalize_path(request.headers.get("referer", ""))

    for v in accepted:
        if v.rating in ("poor", "needs-improvement"):
            logger.warning(
                "WebVitals: name=%s value=%.1fms rating=%s nav=%s path=%s",
                _safe_log_text(v.name, 16), v.value,
                _safe_log_text(v.rating, 24), _safe_log_text(v.navigationType, 24),
                _safe_log_text(path, _MAX_VITAL_PATH_LENGTH),
            )
        _remember(v)

    persisted = await _persist(accepted, path)
    return {"ok": True, "persisted": persisted}


@router.get("/vitals/summary", response_model=VitalsSummaryResponse)
async def vitals_summary(
    hours: int = Query(24, ge=1, le=24 * 30, description='统计时间窗（小时）'),
    _current_user_id: int = Depends(get_current_user_id),
):
    """查看 Web Vitals 汇总数据（需登录）。

    优先读持久化表 —— 跨 worker 聚合、跨重启保留，可作为体验基线；
    表不可用时回退进程内统计（多 worker 各自独立）。
    """
    try:
        metrics = await _summarize_from_db(hours)
        return {
            "note": f"来自 web_vital 表，时间窗 {hours}h",
            "metrics": metrics,
        }
    except _PERSIST_ERRORS:
        logger.warning('WebVitals 汇总读库失败，回退进程内统计', exc_info=True)
        return {
            "note": "进程内统计（多 worker 各自独立、重启即丢；请确认已执行迁移）",
            "metrics": _summarize_from_memory(),
        }
