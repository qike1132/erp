"""
订单域共享辅助（事件发布 / 缓存失效 / 异常）

从 order_crud.py 拆出，供 beile 与命令/查询子模块共同引用，
避免子模块间循环依赖。行为与原 order_crud.py 完全一致。
"""
import asyncio
import logging

from fastapi_app.core.cache import CacheDomain
from fastapi_app.core.cache_invalidation import InvalidationStrategy, cache_mgr
from fastapi_app.core.domain_events import DomainEvent, DomainEventType, publish_with_retry
from fastapi_app.core.exception_handler import RUNTIME_INFRA_EXCEPTIONS
from fastapi_app.services.notification_service import StockEvent, publish_event

logger = logging.getLogger(__name__)

# 持有后台任务引用，防止被 GC 回收（Python asyncio 官方推荐模式）
_pending_tasks: set[asyncio.Task] = set()

# StockEvent → 领域事件映射（原 core/event_bus.safe_publish_event 语义，event_bus 下线后由本模块自持）
_STOCK_TO_DOMAIN_EVENT_MAP = {
    StockEvent.ORDER_CREATED: DomainEventType.ORDER_CREATED,
    StockEvent.ORDER_UPDATED: DomainEventType.ORDER_STATUS_CHANGED,
    # ORDER_DELETED 领域事件由 endpoint 层在事务提交后直接发布（order.py），此处不映射
}


async def _safe_publish_event(event_type: str, data: dict) -> None:
    """安全发布库存事件（WebSocket 实时通知 + 领域事件总线）。

    core/event_bus.safe_publish_event 的等价实现：
    1. publish_event → WebSocket 广播，失败仅记警告；
    2. StockEvent 映射为领域事件后经 publish_with_retry 发布（失败重试一次，
       仍失败则内部记 ERROR 日志，不向主流程抛出）。
    """
    try:
        await publish_event(event_type, data)
    except RUNTIME_INFRA_EXCEPTIONS:
        logger.warning("事件发布失败: %s", event_type, exc_info=True)

    domain_event_type = _STOCK_TO_DOMAIN_EVENT_MAP.get(event_type)
    if domain_event_type:
        await publish_with_retry(DomainEvent(event_type=domain_event_type, domain='order', payload=data))


async def _safe_invalidate_purchase_cache():
    """安全清除采购中心缓存，失败仅记录警告"""
    await cache_mgr.invalidate(InvalidationStrategy.PURCHASE)


async def _invalidate_po_sku_snapshot(db, order_id: int) -> int:
    """失效该订单在 pending 采购单里的逐 SKU 快照（失败仅记警告，不阻断主流程）。

    M-02（2026-12-05 审计）：删/改订单明细后**没有任何路径**重算
    ``purchase_order_sku`` —— ``write_po_sku_rows`` 只在生成采购单时调用，
    ``resync_po_sku_spare`` 只重算 ``spare_qty`` 不动 ``order_qty``，
    ``commands.py`` 原本零 ``PurchaseOrderSku`` 引用。后果见
    ``purchase_order_sku.invalidate_po_sku_for_order`` docstring。

    延迟 import：``order`` 与 ``purchase`` 之间已有循环依赖边界
    （``purchase_center_service`` 订阅 ORDER_DELETED 事件来解耦），不在模块顶层引。

    失败不抛：快照失效是「让下游回退到 OrderItem 现算」，失败最坏是继续用旧快照
    （即修复前的行为），不该让删单/改单整体失败。
    """
    try:
        from fastapi_app.services.purchase_order_sku import invalidate_po_sku_for_order
        return await invalidate_po_sku_for_order(db, order_id)
    except Exception as exc:  # defensive: 快照失效失败不阻断删单/改单
        logger.warning(
            "逐 SKU 快照失效失败 order_id=%s: %s（下游将继续用旧快照）",
            order_id, exc, exc_info=True,
        )
        return 0


async def _invalidate_order_domains() -> None:
    """失效订单/库存与报表域缓存（供 post-commit 兜底回调复用）。

    L-10（2026-11-21 审计）：原 commands.py / deduction.py 各持一份逐字重复实现，
    收敛到本模块单源（§9 对账单 #3 归一位置）。
    """
    await cache_mgr.invalidate(
        InvalidationStrategy.DOMAIN,
        CacheDomain.ORDER_AND_INVENTORY | CacheDomain.REPORT,
    )


def schedule_post_commit_event(session, event_type: str, data: dict) -> None:
    """注册「事务提交成功后」再发布的实时事件（WebSocket + 领域事件）。

    必须在 commit 之后广播：客户端收到事件会立刻重取列表，若事件先于提交发出，
    重取读到的是**尚未提交**的旧数据（订单仍在），并以前端该次读取的时间戳作为
    dataUpdatedAt 缓存，staleTime 内不再回取——表现为「删除/改数量后关联页面
    延迟约 30 秒才更新」。

    仅在使用 db_transaction 的调用链上生效（其 commit 成功后执行回调）；
    自行 commit 的入口需在提交后调用 run_post_commit_callbacks。

    挂载实现委托 core.domain_events.schedule_post_commit_callback
    （post-commit 调度唯一事实来源，2026-10-15 收敛）。
    """
    from fastapi_app.core.domain_events import schedule_post_commit_callback

    async def _publish() -> None:
        await _safe_publish_event(event_type, data)

    schedule_post_commit_callback(session, _publish)


def _log_background_task_exception(task: asyncio.Task) -> None:
    """后台任务完成回调：记录未捕获异常，防止 fire-and-forget 任务静默失败"""
    if not task.cancelled() and task.exception() is not None:
        logger.error('后台事件发布任务失败', exc_info=task.exception())


class PermissionDeniedError(Exception):
    """用户无权限执行此操作"""
    pass
