"""
Token 黑名单/撤销（core/deps 拆分子模块）

职责：已撤销 token 的 jti 黑名单管理。
Redis 不可用时降级到进程级本地 LRU 缓存（fail-open/fail-closed 双模式）。
"""
import asyncio
import logging
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

from fastapi import HTTPException, status

logger = logging.getLogger(__name__)


class _LRUSet:
    """进程级 LRU 集合，用于 token 黑名单的本地降级缓存

    多 worker 间不共享，仅作为 Redis 故障时的降级方案。
    使用 threading.Lock 保护 OrderedDict 操作，确保多线程安全。

    ``evictions``：累计被逐出的条目数。**逐出即代表撤销信息丢失**（该 jti 在
    Redis 不可用时会被判为「未撤销」），因此非零值本身就是一条告警信号
    —— 2026-12-04 代码审核 B12 加，配合容量上调一起暴露风险。
    """

    def __init__(self, maxsize: int = 1000):
        self._maxsize = maxsize
        self._data: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()
        self.evictions = 0

    def add(self, key: str) -> None:
        with self._lock:
            self._data[key] = None
            self._data.move_to_end(key)
            if len(self._data) > self._maxsize:
                self._data.popitem(last=False)
                self.evictions += 1

    def contains(self, key: str) -> bool:
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                return True
            return False

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


# 2026-12-04 代码审核 B12：容量从 1000 提到 10000。
#
# 这个 LRU 是 Redis 故障期**唯一的**撤销依据（fail-closed 路径在此查询）。原容量
# 1000 在「批量登出 / 全员改密」场景下会被瞬间打满 —— bump_token_version 会一次性
# 吊销大量 token，被逐出的最早 jti 在 Redis 仍不可用时会被判定为「未撤销」，
# 即已登出的 token 重新生效。10000 按「并发会话数上限」估算（内网 ERP 量级），
# 且每个条目只是一个 32 字符 hex，内存开销可忽略。
_LOCAL_REVOKED_JTIS = _LRUSet(maxsize=10000)

# 撤销广播频道：Redis 正常时各 worker 通过它同步本地 LRU，避免登出后其他 worker 放行
_REVOCATION_CHANNEL = "token_revoked"


def _note_redis_failure(exc: Exception) -> None:
    """把裸客户端命令的失败告知缓存管理器（自愈/退避）。

    裸客户端路径不经过 `RedisCacheManager` 的包装方法，因此**不会**自动触发
    降级与退避 —— 而 `is_token_revoked(fail_closed=True)` 正是那条 fail-closed
    路径：若不告知，Redis 持续不可用时每个请求都会真连一次（最多 5s）并各打日志。
    告知后连接类错误会让客户端降级、并对后续所有调用方短路直到退避窗口过期。
    """
    # 走 redis_wrapper 的钩子，不直接依赖 utils.redis_cache（见该模块的同名函数说明）
    from fastapi_app.core.redis_wrapper import note_command_failure
    note_command_failure(exc)


async def revoke_token(jti: str, exp: int) -> None:
    """将 token 的 jti 加入 Redis 黑名单，TTL 设为 token 剩余有效期

    登出时调用，确保已签发的 token 无法继续使用。
    Redis 不可用时静默失败（token 仍会自然过期），但会同步写入本地 LRU 缓存作为降级。
    """
    remaining = max(exp - int(datetime.now(UTC).timestamp()), 0)
    if remaining <= 0:
        return
    # 始终写入本地 LRU 缓存（无论 Redis 是否可用），作为后续 Redis 故障时的降级依据
    _evictions_before = _LOCAL_REVOKED_JTIS.evictions
    _LOCAL_REVOKED_JTIS.add(jti)
    if _LOCAL_REVOKED_JTIS.evictions > _evictions_before:
        # B12：容量被打满意味着最早的撤销记录已丢失。Redis 若同时不可用，
        # 这些 jti 会被判为「未撤销」→ 已登出 token 重新生效。
        # 只在首次/每 N 次逐出时告警，避免批量登出时刷屏。
        if _LOCAL_REVOKED_JTIS.evictions == 1 or _LOCAL_REVOKED_JTIS.evictions % 1000 == 0:
            logger.warning(
                "本地 token 撤销缓存已满并发生逐出（累计 %d 次，容量 %d）："
                "Redis 不可用期间，被逐出的 jti 对应的已登出 token 可能被放行",
                _LOCAL_REVOKED_JTIS.evictions, _LOCAL_REVOKED_JTIS._maxsize,
            )
    try:
        from fastapi_app.core.redis_wrapper import get_client, note_command_success

        redis = get_client()
        if redis:
            await redis.set(f"token_blacklist:{jti}", "1", ex=remaining)
            # 广播到其他 worker 的本地 LRU；Redis 正常时这是唯一的跨进程通道
            await redis.publish(_REVOCATION_CHANNEL, jti)
            note_command_success()
    except Exception as e:  # defensive: Redis 故障时本地 LRU 缓存已写入，继续服务
        _note_redis_failure(e)
        logger.debug("token 黑名单写入失败", exc_info=True)


async def _consume_revocation_messages(redis) -> None:
    """订阅一个连接的生命周期：异常/取消时也必须关闭 pubsub，避免连接池泄漏。"""
    import contextlib

    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(_REVOCATION_CHANNEL)
        async for message in pubsub.listen():
            if message.get("type") != "message":
                continue
            data = message.get("data")
            jti = data.decode("utf-8") if isinstance(data, bytes) else str(data)
            _LOCAL_REVOKED_JTIS.add(jti)
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()


async def _revocation_listener() -> None:
    """订阅撤销广播并写入本进程 LRU；断线退避重连。"""
    backoff = 5
    while True:
        try:
            from fastapi_app.core.redis_wrapper import get_client

            redis = get_client()
            if redis is None:
                await asyncio.sleep(backoff)
                continue
            await _consume_revocation_messages(redis)
        except Exception:  # defensive: 监听失败不得拖垮进程
            logger.warning("撤销广播监听断开，%ss 后重连", backoff, exc_info=True)
            await asyncio.sleep(backoff)


_revocation_task: asyncio.Task | None = None


async def start_revocation_listener() -> None:
    """启动撤销广播监听器（幂等）。"""
    global _revocation_task
    if _revocation_task is None or _revocation_task.done():
        _revocation_task = asyncio.create_task(
            _revocation_listener(), name="token-revocation-listener"
        )
        logger.info("token 撤销广播监听器已启动")


async def stop_revocation_listener() -> None:
    """停止撤销广播监听器。"""
    global _revocation_task
    if _revocation_task is not None and not _revocation_task.done():
        _revocation_task.cancel()
        import contextlib

        with contextlib.suppress(asyncio.CancelledError):
            await _revocation_task
    _revocation_task = None


# fail-open 降级 critical 日志的上次记录时间（monotonic），用于限频避免刷屏
_last_revocation_critical_at = 0.0
_REVOCATION_CRITICAL_INTERVAL = 60.0  # 限频时间窗（秒）


def _log_revocation_degraded(exc_info: bool = False) -> None:
    """Redis 黑名单校验降级（fail-open）时记录 critical 日志（60 秒时间窗限频）"""
    global _last_revocation_critical_at
    now = time.monotonic()
    if now - _last_revocation_critical_at < _REVOCATION_CRITICAL_INTERVAL:
        return
    _last_revocation_critical_at = now
    logger.critical(
        "Redis 黑名单校验不可用，token 撤销检查降级为本地缓存（fail-open），已撤销的 token 可能被放行",
        exc_info=exc_info,
    )


async def _record_fail_open() -> None:
    """把 fail-open 降级登记到 /api/health（本地 + Redis，供跨 worker 汇总）。"""
    from fastapi_app.core.middleware import publish_degradation

    await publish_degradation("token_revocation_fail_open")


async def is_token_revoked(jti: str | None, *, fail_closed: bool = False) -> bool:
    """检查 token 是否已被撤销（在黑名单中）

    Redis 不可用时降级到本地 LRU 缓存：
    - 本地缓存命中则返回 True（已撤销）
    - 本地缓存未命中：
      - fail_closed=True（敏感端点）：抛出 401 拒绝请求（fail-closed）
      - fail_closed=False（默认）：返回 False 放行（fail-open），并记录限频 critical 日志
    本地缓存是进程级的，多 worker 间不共享，作为降级方案可接受。
    """
    if not jti:
        return False
    try:
        from fastapi_app.core.redis_wrapper import get_client, note_command_success

        redis = get_client()
        if redis:
            revoked = bool(await redis.exists(f"token_blacklist:{jti}"))
            note_command_success()
            return revoked
        # Redis 客户端未初始化，降级到本地 LRU 缓存
        if _LOCAL_REVOKED_JTIS.contains(jti):
            return True
        if fail_closed:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='令牌状态校验不可用，请重新登录')
        await _record_fail_open()
        _log_revocation_degraded()
        return False
    except HTTPException:
        raise
    except Exception as e:  # defensive: Redis 不可用时降级到本地 LRU 缓存
        # 告知缓存管理器（连接类错误会降级并短路后续请求，见 _note_redis_failure）
        _note_redis_failure(e)
        if _LOCAL_REVOKED_JTIS.contains(jti):
            return True
        if fail_closed:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='令牌状态校验不可用，请重新登录') from None
        await _record_fail_open()
        _log_revocation_degraded(exc_info=True)
        return False
