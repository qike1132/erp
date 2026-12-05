"""撤销「已失效来源」对应的 pending 采购单。

**三条来源失效路径共用同一套撤销逻辑**（`_revoke_targets`）：否则会留下拿着已不存在来源
的单，且来源订单停在「已备货」再也无法重生成：

1. **删空某产品 BOM**（`revoke_pending_purchase_orders_for_product`）：该产品的物料没了，
   按旧 BOM 生成的单不该留；只处理「删空」，改 BOM（BOM 还在）不动，避免反复重下单丢损耗率。
2. **删除备货记录 StockIn**（`revoke_pending_purchase_orders_for_stockin`）：来源记录没了，
   引用它的 pending 单是孤儿。**备货删除此前漏了这条清理。**
3. **删除客户订单 Order**（`revoke_pending_purchase_orders_for_order`，ORDER_DELETED 订阅调用）：
   与旧 `cleanup_orphan_pending_purchase_orders` 的区别是**会重算同单其余来源订单的状态**——
   一张采购单按客户聚合、可能覆盖同客户多张订单，删一张会把其余订单永久卡在「已备货」。

撤销后把来源**订单**状态重算回真实值（没备货/出货 → 回「待备货」），订单就能重新出现在
「待生成」里、来源恢复后照常自动生成。**已下单完成**的采购单不动（那是已发生的历史）。
"""
import logging
from functools import partial

from sqlalchemy import exists, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.services.purchase_utils import parse_source_order_ids

logger = logging.getLogger(__name__)


class PartialRevocationError(RuntimeError):
    """部分 pending 采购单撤销失败（``failed_po_ids`` 非空）。

    2026-11-17 上线前审计 V-27：``_revoke_targets`` 早就把失败单单独放在
    ``failed_po_ids`` 里返回，但**唯一调用方把它直接丢弃**（只 logger.info 一行），
    于是「撤销失败」在链路上表现成「撤销成功」，事件 handler 正常返回、
    死信文件里永远没有痕迹（AGENTS §6.1-9 要求 handler 失败落 deadletter）。
    单独一个类型便于上层区分「部分失败（可重试/可告警）」与真正的编程错误；
    消息里带 po_ids，落死信后可直接按 id 重试。
    """


def raise_if_partial_failure(result: dict) -> None:
    """``failed_po_ids`` 非空即抛 —— 撤销失败不得被当成正常返回值吞掉。

    必须在**事务提交之后**调用（调用方 ``async with db_transaction(db)`` 之外）：
    在事务内抛会让已成功的撤销一起回滚，把「部分失败」变成「全失败」。
    """
    failed = result.get('failed_po_ids') or []
    if failed:
        raise PartialRevocationError(
            f'撤销 pending 采购单部分失败：{len(failed)} 张未删成功（po_ids={failed}）；'
            '其余单已撤销，请按 id 排查后重试'
        )


async def _revoke_targets(db: AsyncSession, targets: list) -> dict:
    """撤销给定的 pending 采购单，并把其来源订单状态重算回真实值。调用方负责事务。

    Returns:
        dict：``{'revoked', 'orders_reset'}``；部分单删不掉时额外带 ``failed_po_ids``。
        **``failed_po_ids`` 非空 = 本次撤销部分失败**，调用方必须在提交后用
        :func:`raise_if_partial_failure` 处置（事件路径抛给 dispatcher 落死信），
        不得像 2026-11-17 审计 V-27 前那样只记一行 INFO 就丢掉。
    """
    if not targets:
        return {'revoked': 0, 'orders_reset': 0}

    from fastapi_app.services.order_utils import compute_order_statuses_batch
    from fastapi_app.services.purchase_order_crud import delete_purchase_order
    from fastapi_app.shared_models import Order
    from fastapi_app.shared_models.purchase_order import PurchaseOrderSku

    # 受影响来源**订单**：只认 sku 行里 source_record_type='order' 的，
    # 避开 order.id 与 stockin.id 撞号（见 shared_models/purchase_order.py 的说明）。
    order_ids = {
        sid for _po, sid in (await db.execute(
            select(PurchaseOrderSku.po_id, PurchaseOrderSku.source_order_id).where(
                PurchaseOrderSku.po_id.in_([po.id for po in targets]),
                PurchaseOrderSku.source_record_type == 'order',
            )
        )).all() if sid
    }

    failed_po_ids: list[int] = []
    for po in targets:
        # 逐单 savepoint 隔离（2026-11-16 上线前审计 A-27）：原来一张单删不掉
        # （已有来料登记 / 并发已删 / 外键）会让**整批**回滚，该订单其余 pending 单
        # 全部残留成孤儿，而 handler 又自吞异常、死信不落盘 —— 只留一条 ERROR 日志。
        # 口径同 services/purchase/bom_sync.py 的逐单隔离。
        try:
            async with db.begin_nested():
                await delete_purchase_order(db, po.id)  # 一并清明细 + SKU 快照
        except Exception as exc:  # broad-except: 逐单隔离，单张失败不得拖垮其余单
            failed_po_ids.append(po.id)
            logger.error('撤销 pending 采购单失败 po_id=%s（该单已回滚）: %s', po.id, exc)

    orders_reset = 0
    if order_ids:
        orders = list((await db.execute(
            select(Order).where(Order.id.in_(order_ids))
        )).scalars().all())
        status_map = await compute_order_statuses_batch(db, orders)
        for order in orders:
            new_status = status_map[order.id]
            if new_status != order.status:
                order.status = new_status
                orders_reset += 1
        await db.flush()

    if failed_po_ids:
        # 失败单必须与「无变化」分开表达：混进 revoked 里，上游就只看得到成功数。
        # 调用方**必须**用 raise_if_partial_failure 处置（V-27），否则等于静默丢失败。
        return {'revoked': len(targets) - len(failed_po_ids), 'orders_reset': orders_reset,
                'failed_po_ids': failed_po_ids}
    return {'revoked': len(targets), 'orders_reset': orders_reset}


async def _product_source_ids(db: AsyncSession, product_id: int) -> list[int]:
    """该产品涉及的来源记录 id（客户订单 id / 备货记录 id）。

    口径是 :func:`fetch_po_sku_pids_map` 回退链（``order_item`` → ``order`` →
    ``stock_in``）的**超集**：三条来源各自单独查、不做优先级仲裁，保证 SQL 侧
    不会漏掉真正的目标采购单；「这张单是否真含该产品」仍由调用方的精确映射判定。
    """
    from fastapi_app.shared_models import StockIn
    from fastapi_app.shared_models.order import Order
    from fastapi_app.shared_models.order_item import OrderItem

    order_item_ids = (await db.execute(
        select(OrderItem.order_id).where(OrderItem.product_id == product_id)
    )).scalars().all()
    order_ids = (await db.execute(
        select(Order.id).where(Order.product_id == product_id)
    )).scalars().all()
    stockin_ids = (await db.execute(
        select(StockIn.id).where(StockIn.product_id == product_id)
    )).scalars().all()
    return sorted({int(x) for x in (*order_item_ids, *order_ids, *stockin_ids)})


async def _candidate_pending_po_ids(db: AsyncSession, source_ids: list[int]) -> set[int]:
    """SQL 侧反查：来源 id 命中 ``source_ids`` 的 pending 采购单 id 集合。

    主路径（审计 Z02-R4 处方）：经 ``purchase_order_sku`` 快照表反查 po_id
    （走 ``idx_purchase_order_sku_source`` 索引），**不再把全部 pending 单当实体载入内存**。

    兜底：**没有快照行**的历史 pending 单（快照表是迁移 047 之后才有的），其来源
    id 只能从采购单自身字段取；这类单只取 id + 来源两列，在 Python 侧做精确元素
    匹配（口径同 ``order/beile.py``，不用 LIKE，避免 '6509' 误命中 '[65091]'）。
    快照表整体不可用（迁移未执行）时退化为「全部 pending 单」，与旧实现同口径。
    """
    from fastapi_app.services.purchase_order_sku import po_sku_available
    from fastapi_app.shared_models.purchase_order import (
        PurchaseOrder,
        PurchaseOrderSku,
        PurchaseOrderStatus,
    )

    if not source_ids:
        return set()

    candidate_ids: set[int] = set()
    if await po_sku_available(db):
        snapshot_po_ids = select(PurchaseOrderSku.po_id).where(
            PurchaseOrderSku.source_order_id.in_(source_ids),
        )
        rows = await db.execute(
            select(PurchaseOrder.id).where(
                PurchaseOrder.status == PurchaseOrderStatus.PENDING,
                PurchaseOrder.id.in_(snapshot_po_ids),
            )
        )
        candidate_ids = {row[0] for row in rows.all()}
        legacy_filter = ~exists().where(PurchaseOrderSku.po_id == PurchaseOrder.id)
    else:
        legacy_filter = true()

    legacy_rows = (await db.execute(
        select(
            PurchaseOrder.id,
            PurchaseOrder.source_order_id,
            PurchaseOrder.source_order_ids,
        ).where(
            PurchaseOrder.status == PurchaseOrderStatus.PENDING,
            legacy_filter,
        )
    )).all()
    wanted = set(source_ids)
    for po_id, single_id, json_ids in legacy_rows:
        ids = set(parse_source_order_ids(json_ids))
        if single_id:
            ids.add(int(single_id))
        if ids & wanted:
            candidate_ids.add(po_id)
    return candidate_ids


async def revoke_pending_purchase_orders_for_product(db: AsyncSession, product_id: int) -> dict:
    """若该产品当前**已无任何 BOM 物料**，撤销其 pending 采购单并重算来源订单状态。

    Returns:
        dict: ``{'revoked': 撤销的采购单数, 'orders_reset': 状态被改写的订单数}``。
    """
    from fastapi_app.services.purchase._common import (
        _resolve_pids_from_sku_lines,
        fetch_po_sku_pids_map,
    )
    from fastapi_app.services.purchase._unprocessed import _fetch_bom_product_ids
    from fastapi_app.shared_models.purchase_order import PurchaseOrder, PurchaseOrderStatus

    # 仍有 BOM 物料 → 不动（本函数只处理「删空」）。
    # 复用未处理列表的同一口径（三类 BOM 表 UNION ALL 一次查完），单条查询无 N+1。
    if await _fetch_bom_product_ids(db, [product_id]):
        return {'revoked': 0, 'orders_reset': 0}

    # 与自动生成侧互斥：撤销删的是「按旧 BOM 生成的 pending 单」，若此刻并发的保存
    # BOM 触发自动生成、且生成侧已越过来源锁，就会出现「删空 BOM 已确认 → 生成侧仍
    # 按旧 BOM 落单」的交错，留下引用空 BOM 的孤儿 pending 单。锁必须在任何查询/行锁
    # /删除之前取（与生成侧同为「先锁后读」，两侧锁序一致才无 AB-BA）。
    source_ids = await _product_source_ids(db, product_id)
    if source_ids:
        # **两种来源类型都锁**：`_product_source_ids` 返回的是**裸 id**，而本仓
        # `order.id` 与 `stockin.id` 会撞号（见 shared_models/purchase_order.py），
        # 无法在此判别类型。多锁一类只会降低一点并发度、不会误伤；漏锁才会留孤儿单。
        from fastapi_app.services.purchase_order_idempotency import acquire_source_locks

        await acquire_source_locks(
            db, [f'{t}:{i}' for i in source_ids for t in ('order', 'stockin')],
        )

    # 先在 SQL 侧把范围缩到「可能含该产品」的候选单：旧实现把**全部** pending 单
    # 当实体载入内存再逐单反推产品归属，pending 越多越慢（审计 Z02-R4）。
    candidate_ids = await _candidate_pending_po_ids(db, source_ids)
    if not candidate_ids:
        return {'revoked': 0, 'orders_reset': 0}

    pending = list((await db.execute(
        select(PurchaseOrder).where(
            PurchaseOrder.id.in_(candidate_ids),
            PurchaseOrder.status == PurchaseOrderStatus.PENDING,
        )
    )).scalars().unique().all())
    # 精确判定仍走原口径（来源订单 → order_item / order / stock_in 三级回退），
    # 只是作用范围从「全部 pending 单」收窄到候选集，判定结果与旧实现逐字一致。
    pids_map = await fetch_po_sku_pids_map(db, pending)
    # **备货来源的采购单必须再补一次快照反查**（2026-11-07 生产缺陷）：
    # `fetch_po_sku_pids_map` 的来源只读采购单主表的 `source_order_id/source_order_ids`，
    # 而「一键生成」的备货单这两个字段是 NULL，来源只落在 `purchase_order_sku` 快照里
    # → pids_map 恒为空 → 下面的 `product_id in pids` 永不命中 → **删空 BOM 也撤不掉单**
    # （实证：PO-20261106-0003 删空 BOM 后仍可下单，日志 `revoked: 0`，而同函数对
    #   客户订单来源的 product 20909 是 `revoked: 1`）。
    # 与工厂汇总 `purchase_order_query.get_factory_order_summary` 同款补丁：用**直接读表**
    # 的 `fetch_po_sku_map`（而不是 `fetch_po_sku_lines_map` —— 后者同样从主表
    # `source_order_ids` 出发，对这类单也是空的，一开始就写错过）取逐 SKU 快照，
    # 再用产品名反查 Product.id。**只在对不上时才查**：没有任何空 pids 的单就不发
    # 这次查询，普通客户订单来源的撤销路径查询次数与改动前逐字一致。
    if any(not pids for pids in pids_map.values()):
        from fastapi_app.services.purchase_order_sku import fetch_po_sku_map

        sku_rows = await fetch_po_sku_map(db, [po.id for po in pending])
        await _resolve_pids_from_sku_lines(db, pids_map, sku_rows)
    targets = [po for po in pending if product_id in pids_map.get(po.id, [])]

    result = await _revoke_targets(db, targets)
    logger.info('删空 BOM 撤销 pending 采购单: product_id=%s %s', product_id, result)
    return result


async def _revoke_by_source(db: AsyncSession, record_type: str, source_id: int) -> dict:
    """按「来源记录类型 + id」撤销引用它的 pending 采购单（SKU 快照精确匹配）。

    用 ``source_record_type`` 判别而非裸 id：本仓 ``order.id`` 与 ``stockin.id`` 会撞号
    （见 shared_models/purchase_order.py），裸 id 匹配会误删他类来源的单。

    **必须在调用方事务内执行**：这里取的 ``PURCHASE_GENERATE_SOURCE`` advisory lock 是
    事务级锁，**锁随调用方事务提交/回滚释放**（``acquire_advisory_lock_async`` 走
    ``pg_advisory_xact_lock``）。若调用方没有包在事务里，语句自动提交后锁立刻释放，
    等于没取；需要短事务的调用方请自己 ``db_transaction(db)`` 包住（见
    ``_run_stockin_deleted``）。锁必须在任何行锁/删除**之前**取，否则「查完 po_ids
    → 生成侧插单」的窗口仍然存在。
    """
    from fastapi_app.services.purchase_order_idempotency import acquire_source_locks
    from fastapi_app.shared_models.purchase_order import PurchaseOrder, PurchaseOrderSku, PurchaseOrderStatus

    # M-03（2026-12-05 审计）：锁范围必须覆盖**目标采购单的全部来源**，不能只锁被删的那一个。
    #
    # 原实现只锁 `f'{record_type}:{source_id}'`（单个），而生成侧
    # `acquire_source_locks` 按 `sorted(composite_ids)` 逐个取全部来源。一张采购单
    # 覆盖同客户多张订单时，撤销路径只锁被删的那一张，**同单其余来源订单仍可被并发生成侧
    # 插入** —— `_revoke_targets` 依据删除前的 `order_ids` 快照重算，并发插入的新来源可能
    # 落在已删 PO 的 sku 快照上变成孤儿。
    #
    # 修法：**一次**查询取回全部候选来源 → **一次** `acquire_source_locks(sorted(...))`。
    #
    # ⚠️ **必须一次锁全部、不能分两步**（这是本条最易踩的坑）：
    # 若「先锁被删来源，再补锁其余来源」，当被删来源在排序中靠后时（如删 B、其余是 A/C），
    # 撤销侧第 1 步先锁 B，而生成侧按 sorted 要 A→B→C —— T1 持 A 等 B、T2 持 B 等 A
    # ⇒ **AB-BA 死锁**（比原缺陷的孤儿更严重）。两侧都必须在**同一轮**按 sorted 顺序取锁。
    #
    # `po_ids` 为空时也照锁：保住原注释的防交错保护（「锁晚了则『删空 BOM 撤销』与
    # 『并发保存 BOM 触发自动生成』可能交错，留下引用空 BOM 的孤儿 pending 单」）。
    # 空时锁集退化为「被删来源」单元素 —— 单元素无排序问题，不会 AB-BA。
    #
    # 为什么不多加查询：`fastapi_app/tests/test_purchase_auto_generate.py:40` 写明
    # 「**按调用顺序编排**的 `db.execute` 序列：多一次查询会把整段编排错位」，
    # 实测加两轮让 4 条用例炸在 `StopAsyncIteration`。本方案只 1 次查询。
    #
    # 用 `row[i]` 索引取而非元组解包：按调用序列编排的 mock 对所有查询返回同一形状，
    # 解包会因列数不符炸（实测 `too many values to unpack`）。
    # B-1（OCR 评审，2026-12-06）：用**子查询**收窄扫描范围，仍是 1 次 `execute`。
    #
    # 原写法 `where(source_record_type.is_not(None), source_order_id.is_not(None))`
    # 把整张 `purchase_order_sku` 拉进内存（全表扫）。该表按「1 客户 1 单 × 每来源每
    # 产品一行」增长，与订单量同阶；且 `_revoke_by_source` 在 `ORDER_DELETED` 提交后
    # 回调里跑（独立事务），慢查询占的是那条连接。
    #
    # 子查询 `po_id IN (SELECT po_id WHERE source_record_type=? AND source_order_id=?)`
    # 让内层走 `idx_purchase_order_sku_source`（`shared_models/purchase_order.py:341`），
    # 外层再按 `po_id` 索引取全部来源 —— 扫描范围从全表收窄到「该来源命中的 PO」。
    _source_po_ids = (
        select(PurchaseOrderSku.po_id)
        .where(
            PurchaseOrderSku.source_record_type == record_type,
            PurchaseOrderSku.source_order_id == source_id,
        )
        .scalar_subquery()
    )
    sku_rows = (await db.execute(
        select(
            PurchaseOrderSku.po_id,
            PurchaseOrderSku.source_record_type,
            PurchaseOrderSku.source_order_id,
        ).where(
            PurchaseOrderSku.po_id.in_(_source_po_ids),
            PurchaseOrderSku.source_record_type.is_not(None),
            PurchaseOrderSku.source_order_id.is_not(None),
        )
    )).all()

    # 该来源命中的 po_id
    po_ids = {
        row[0] for row in sku_rows
        if row[1] == record_type and row[2] == source_id
    }

    # 锁集 = 这些 PO 的**全部**来源（typed，跨 order/stockin）+ 被删来源本身
    all_source_ids = {
        f'{row[1]}:{row[2]}' for row in sku_rows if row[0] in po_ids
    }
    all_source_ids.add(f'{record_type}:{source_id}')
    await acquire_source_locks(db, sorted(all_source_ids))

    if not po_ids:
        return {'revoked': 0, 'orders_reset': 0}

    targets = list((await db.execute(
        select(PurchaseOrder).where(
            PurchaseOrder.id.in_(po_ids),
            PurchaseOrder.status == PurchaseOrderStatus.PENDING,
        )
    )).scalars().unique().all())

    result = await _revoke_targets(db, targets)
    logger.info('删除来源记录撤销 pending 采购单: %s=%s %s', record_type, source_id, result)
    return result


async def revoke_pending_purchase_orders_for_order(db: AsyncSession, order_id: int) -> dict:
    """删除客户订单后，撤销引用它的 pending 采购单，并重算**其余**来源订单的状态。

    与 ORDER_DELETED 订阅配套。比旧的 ``cleanup_orphan_pending_purchase_orders`` 多一步：
    把同张采购单里**其他**来源订单的状态重算回真实值——否则删一张单会把同客户其余订单
    永久卡在「已备货」（它们不会再有采购单，也回不到「待生成」）。

    Returns:
        dict: ``{'revoked': ..., 'orders_reset': ...}``。
    """
    return await _revoke_by_source(db, 'order', order_id)


async def revoke_pending_purchase_orders_for_stockin(db: AsyncSession, stockin_id: int) -> dict:
    """删除备货记录后，撤销引用它的 pending 采购单并重算来源订单状态。

    与客户订单删除走 ORDER_DELETED 事件清理同款；备货删除此前漏了这条清理。

    Returns:
        dict: ``{'revoked': ..., 'orders_reset': ...}``。
    """
    return await _revoke_by_source(db, 'stockin', stockin_id)


async def _run_stockin_deleted(stockin_id: int) -> None:
    """备货记录删除提交后：撤销其 pending 采购单 + 失效采购缓存（best-effort）。"""
    try:
        from fastapi_app.core.database import require_async_session_local
        from fastapi_app.core.exceptions import db_transaction
        from fastapi_app.services.purchase._auto_generate import invalidate_purchase_caches

        session_factory = require_async_session_local()
        async with session_factory() as db:
            async with db_transaction(db):
                result = await revoke_pending_purchase_orders_for_stockin(db, stockin_id)
        # 提交之后再判部分失败（V-27）：事务内抛会把已撤掉的单一起回滚。
        # 缓存失效要先跑：命中部分失败时若直接抛，采购列表会继续展示已撤销的单直到 TTL
        # 到期（2026-11-17 OCR 复审 M3）。这里没有 handler/死信可落（本路径是提交后回调），
        # 故由下面的 broad-except 记 WARNING + 堆栈；关键是**不再把失败静默丢在一行 INFO 里**。
        await invalidate_purchase_caches()
        raise_if_partial_failure(result)
    except PartialRevocationError:
        logger.error('删除备货记录后撤销采购单部分失败（其余单已撤销）', exc_info=True)
    except Exception:  # broad-except: 清理失败不得影响备货删除主流程
        logger.warning('删除备货记录后撤销采购单失败（不影响本次删除）', exc_info=True)


def schedule_stockin_deleted_side_effects(session, stockin_id: int) -> None:
    """注册「备货记录删除提交成功后」的撤销副作用。

    与 ``_auto_generate.schedule_*`` 同款：回调挂到 ``session.info['post_commit_callbacks']``，
    由 ``db_transaction`` / ``get_async_db`` 在提交成功后执行。
    """
    info = getattr(session, 'info', None)
    if not isinstance(info, dict):
        return
    info.setdefault('post_commit_callbacks', []).append(partial(_run_stockin_deleted, stockin_id))
