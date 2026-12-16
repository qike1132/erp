"""暂存订单实体业务

从 staging_service.py 按实体拆出,行为与原实现完全一致。
"""
import logging
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.cache_invalidation import cache_mgr, schedule_post_commit_invalidation
from fastapi_app.core.exceptions import NotFoundError
from fastapi_app.core.state_machine import StagingAction, StagingStatus, staging_machine
from fastapi_app.core.validators import validate_quantity_range
from fastapi_app.services.batch_import_core import (
    _import_idem_key,
    _row_factory_rejected,
    _row_failure_message,
)
from fastapi_app.services.batch_service import process_order_deduction
from fastapi_app.services.numbering import generate_order_number
from fastapi_app.services.order_deduction_service import clamp_deduct_to_quantity
from fastapi_app.services.staging._generic import (
    _generic_import_staging_from_excel,
    _generic_update_staging_entity,
    _parse_deduct_flag,
)
from fastapi_app.shared_models import InventoryLog, Order, OrderItem, StagingOrder
from fastapi_app.shared_models.order import ORDER_STATUS_PENDING_STOCK

logger = logging.getLogger(__name__)


def _build_order_entity(
    fields: dict, session_id: str, product_id: int | None, qty: int,
    is_validated: bool, validation_error: str, product_name: str,
    product=None,
) -> StagingOrder:
    deduct_stock_flag, deduct_quantity = _parse_deduct_flag(
        fields.get('deduct_stock'), qty
    )
    return StagingOrder(
        session_id=session_id,
        customer=str(fields.get('customer') or '').strip(),
        product_name=product_name,
        product_barcode='',
        product_id=product_id,
        quantity=qty,
        deduct_stock=deduct_stock_flag,
        deduct_quantity=deduct_quantity,
        note=str(fields.get('note', '') or '').strip(),
        is_validated=is_validated,
        validation_error=validation_error,
        status=StagingStatus.PENDING,
    )

def _order_extra_updates(entity, data: dict, _db: AsyncSession) -> None:
    # M-22（2026-12-05 审计）：显式 `null` 会穿过 Pydantic
    # （`schemas/staging.py:30` `quantity: int | None = Field(None, gt=0)` —— `None`
    # 满足 `int | None`，而 `gt=0` 只校验非 None 值），到这里 `int(None)` 抛
    # **TypeError**，而 `db_transaction` 的 `except ValueError` 不接 → 冒泡成 **500**
    # （而非 400）。`deduct_quantity` 同理。
    #
    # 修法：把 None 显式转成 ValueError，让它走 400 通道。**不改变**「字段缺省 =
    # 不修改」的语义（`if 'quantity' in data` 仍只看键是否存在）。
    # C-4（OCR 评审，2026-12-06）：`quantity` 的 None 判定已统一到 `_generic` 的
    # `optional_int(..., reject_none=True)`，此处不再重复守卫 —— 两处判定同一输入
    # 曾给相反结论（一个「不修改」、一个「报错」），靠调用顺序侥幸正确。
    if 'quantity' in data:
        qty = int(data['quantity'])
        validate_quantity_range(qty)
    if 'deduct_stock' in data:
        entity.deduct_stock = bool(data['deduct_stock'])
    if 'deduct_quantity' in data:
        # deduct_quantity 只在 extra_updates 里出现（_generic 不处理它），故守卫留在此处
        if data['deduct_quantity'] is None:
            raise ValueError('抵扣数量不能为空')
        deduct_qty = int(data['deduct_quantity'])
        if deduct_qty < 0:
            raise ValueError('抵扣数量不能为负数')
        entity.deduct_quantity = deduct_qty
        entity.deduct_stock = deduct_qty > 0
    if 'note' in data:
        entity.note = data['note']


# ==================== 暂存订单服务 ====================

async def get_staging_orders(db: AsyncSession, session_id: str, page: int = 1, per_page: int = 100) -> dict:
    """获取暂存订单列表（支持分页）"""
    base_query = select(StagingOrder).where(
        StagingOrder.session_id == session_id, StagingOrder.status == StagingStatus.PENDING
    )
    # 总数
    count_result = await db.execute(
        select(func.count(StagingOrder.id)).where(
            StagingOrder.session_id == session_id, StagingOrder.status == StagingStatus.PENDING
        )
    )
    total = count_result.scalar() or 0
    # 分页查询
    result = await db.execute(
        base_query.order_by(StagingOrder.created_at.desc())
        .offset((page - 1) * per_page).limit(per_page)
    )
    orders = result.scalars().all()
    return {'items': [order.to_dict() for order in orders], 'total': total, 'page': page, 'per_page': per_page}

async def clear_staging_orders_by_session(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        delete(StagingOrder).where(StagingOrder.session_id == session_id)
    )
    await db.flush()
    # P2-A2 类型收窄：Core DML 运行时返回 CursorResult，execute() 只声明基类 Result
    # （与 fastapi_app/services/staging/stockout.py:82 同型写法；MagicMock/真实驱动行为均不变）
    return cast(CursorResult, result).rowcount

async def clear_staging_orders(db: AsyncSession, session_id: str):
    await clear_staging_orders_by_session(db, session_id)

async def delete_staging_order(db: AsyncSession, order_id: int, session_scope: str | None = None):
    conditions = [StagingOrder.id == order_id]
    if session_scope:
        conditions.append(StagingOrder.session_id.like(f'{session_scope}%'))
    result = await db.execute(select(StagingOrder).where(*conditions))
    order = result.scalar_one_or_none()
    if not order:
        raise NotFoundError(f"暂存订单 {order_id} 不存在")
    await db.delete(order)
    await db.flush()

async def update_staging_order(db: AsyncSession, order_id: int, data: dict,
                               session_scope: str | None = None) -> dict:
    return await _generic_update_staging_entity(
        db, order_id, data, StagingOrder, '暂存订单',
        extra_updates=_order_extra_updates,
        session_scope=session_scope,
    )

async def _purge_rejected_rows(db: AsyncSession, session_id: str) -> None:
    """删除本次确认中已了结的暂存行（rejected 被拒 + approved 已确认）。

    M-13（2026-11-21 审计）：此前只清 REJECTED——APPROVED 行确认后永久留存，
    三张 staging 表随日常确认无界增长。幂等防重由 inventory_log.uq_inventory_log_idem
    承担，删行不丢审计。

    DELETE 前必须 flush：session 为 autoflush=False，上面改的 status 尚未落库，
    Core DELETE 不会触发 autoflush → WHERE status 匹配 0 行（了结行永留表里）。
    """
    await db.flush()
    await db.execute(
        delete(StagingOrder).where(
            StagingOrder.session_id == session_id,
            StagingOrder.status.in_([StagingStatus.REJECTED, StagingStatus.APPROVED]),
        )
    )
    await db.flush()


def _confirmed_order_item(
    order: Order, staging: StagingOrder, product, deduct_quantity: int,
) -> OrderItem:
    """暂存行 → 订单明细（P1-8）：字段口径与 order_batch_create._create_order_items 一致。

    抵扣字段也按暂存行写入：暂存确认确实会扣库存（process_order_deduction），
    明细里记 0 会让订单详情/对账读到的抵扣与库存流水自相矛盾。

    ``deduct_quantity`` 由调用方按 **订单数量** 收口后传入（2026-10-17 审计 P1-17）：
    `process_order_deduction` 只扣 min(请求, 可用, 订单数量)，明细若照抄请求值，
    就会出现「明细 10 件 / 实际只扣 3 件」的账面分叉。
    """
    return OrderItem(
        order_id=order.id,
        product_id=staging.product_id,
        product_name=product.name,
        product_barcode=getattr(product, 'barcode', None),
        quantity=staging.quantity,
        deduct_stock=bool(staging.deduct_stock),
        deduct_quantity=deduct_quantity,
        note=staging.note,
    )


async def _write_confirmed_order(
    db: AsyncSession, staging: StagingOrder, *, scoped_factory: str | None,
) -> None:
    """把一条暂存订单写成正式订单（含抵扣与返单外发工序）；失败抛 ValueError。

    从 :func:`confirm_staging_orders` 抽出的单行写入体（只为满足函数长度门禁，
    语句顺序与原内联版逐字一致）。工厂闸门（H1）放在产品解析之后：他厂行抛
    ValueError，由调用方的行级 except 兜成「该行错误 + 状态 REJECT」，
    其余行照常确认（与导入路径的逐行拒绝同语义）。
    """
    from fastapi_app.shared.stock_concurrency import get_product_for_update

    validate_quantity_range(staging.quantity)

    order_no = await generate_order_number(db)

    # 锁序（2026-12-02 审计 H-2）：必须先锁 Product，再构造/flush Order。
    # Order.product_id 是 FK，INSERT 会对 Product 行取 FOR KEY SHARE；若子行先落库
    # （旧实现此处显式 flush），两路同产品并发会各自持 KEY SHARE 再抢 FOR UPDATE，
    # 形成锁升级环 → PostgreSQL 40P01。契约同 stock_in_service.create_stockin_core。
    # P2-A2 类型收窄：staging.product_id 列可空；None 时抛出的文案与 get_product_for_update 内部逐字一致
    staging_product_id = staging.product_id
    if staging_product_id is None:
        raise ValueError(f'产品ID {staging_product_id} 不存在')
    product = await get_product_for_update(db, staging_product_id)
    if not product:
        raise ValueError(f'订单{staging.customer}-{staging.product_name}产品不存在(ID:{staging.product_id})')
    # 工厂闸门（H1，2026-11-16 审计 High）：厂绑定用户不得确认他厂产品的暂存行
    if _row_factory_rejected(scoped_factory, product.factory):
        raise ValueError('产品不在你的工厂范围，已拒绝该订单')

    order = Order(
        order_no=order_no,
        customer=staging.customer,
        order_date=staging.order_date or datetime.now(UTC),  # aware UTC：order_date 列为 timestamptz，naive 值会被按本地时区解释致早 8h
        product_id=staging.product_id,
        quantity=staging.quantity,
        note=staging.note,
        status=ORDER_STATUS_PENDING_STOCK,
    )
    db.add(order)
    await db.flush()

    # 抵扣量按订单数量收口（2026-10-17 审计 P1-17）：暂存行可以填「3 件的订单抵扣 10 件」，
    # `process_order_deduction` 只扣 min(请求, 可用, 数量)；明细与落扣必须同口径，
    # 否则会出现「明细 10 件 / 库存只减 3 件」的永久分叉。
    deduct_qty = (
        clamp_deduct_to_quantity(staging.deduct_quantity, staging.quantity)
        if staging.deduct_stock else 0
    )

    # 明细（P1-8，2026-11-17 审计）：create_order（order/commands.py:157-167）与
    # 批量创建（order_batch_create._create_order_items）两条路径都写 OrderItem，
    # 只有暂存确认这条漏了 —— 这些订单在按 order.items 读取的链路上表现为
    # 「没有明细」，退回订单级摊平的单行口径，SKU 级信息（含抵扣）全部丢失。
    # 抵扣量用与实扣同口径的收口值（2026-10-17 审计 P1-17），见下方 deduct_qty。
    db.add(_confirmed_order_item(order, staging, product, deduct_qty))
    # 订单不改物理库存（2026-10-24 修复 P0）：原先此处
    # apply_stock_delta_locked(+quantity) 与 create_order 等三条路径口径相反。
    log = InventoryLog(
        product_id=staging.product_id,
        change_type='订单',
        change_quantity=staging.quantity,
        related_id=order_no,
        idem_key=_import_idem_key(
            'order', staging.customer, staging_product_id, staging.quantity,
            staging.order_date or datetime.now(UTC),
        ),
        note=f'批量导入订单：{order_no}',
    )
    db.add(log)

    # 抵扣量已按订单数量收口到 deduct_qty（见上），这里直接用它落扣
    if deduct_qty > 0:
        await process_order_deduction(
            db, order,
            staging_product_id,
            staging.quantity,
            deduct_stock=True,
            custom_deduct_quantity=deduct_qty,
            product=product,
        )

    # 返单自动带出外发工序：按 SKU 预设生成湖北外发工序（失败不影响订单创建）
    from fastapi_app.services.outsource_service import auto_generate_for_order
    await auto_generate_for_order(db, order)


async def confirm_staging_orders(
    db: AsyncSession, session_id: str, *, scoped_factory: str | None = None,
) -> tuple[int, list[str]]:
    """把暂存订单确认为正式订单，返回 ``(确认条数, 错误消息)``。

    Args:
        scoped_factory: 厂绑定用户的工厂闸门（H1，2026-11-16 审计 High）：本函数
            写 order + inventory_log，抵扣分支还经 process_order_deduction 写
            stock_out —— 此前该链路全程无工厂校验，厂绑定用户可确认他厂产品的
            暂存行来跨厂建单/扣库存。非空时他厂行按行拒绝，其余行照常确认；
            None = 超管/未绑定厂，行为不变。
    """
    # 2026-12-02 审计 H-1：确认必须先锁住待确认的暂存行，再读进内存。
    # 旧实现是普通 SELECT，两个并发/双击请求都能读到同一批行，随后各自建单；
    # READ COMMITTED 下 FOR UPDATE 等锁后会重新求值 WHERE，已被前一事务删掉的行
    # 不再返回，第二个请求自然落到「没有可确认」。按 id 升序加锁，避免交叉死锁。
    result = await db.execute(
        select(StagingOrder).where(
            StagingOrder.session_id == session_id,
            StagingOrder.status == StagingStatus.PENDING,
            # P2-A2 类型收窄：nullable Boolean，WHERE col 与 IS TRUE 结果集完全相同
            StagingOrder.is_validated.is_(True),
        ).order_by(StagingOrder.id).with_for_update()
    )
    staging_orders = result.scalars().all()

    if not staging_orders:
        return 0, ["没有可确认的订单"]

    confirmed = 0
    errors: list[str] = []

    try:
        for staging in staging_orders:
            try:
                async with db.begin_nested():
                    await _write_confirmed_order(
                        db, staging, scoped_factory=scoped_factory)
                    staging.status = staging_machine.transition(staging.status, StagingAction.APPROVE)
                    confirmed += 1

            except (ValueError, TypeError, OSError, SQLAlchemyError) as e:
                errors.append(f'订单{staging.customer}-{staging.product_name}确认失败: {_row_failure_message(e)}')
                staging.status = staging_machine.transition(staging.status, StagingAction.REJECT)

        await _purge_rejected_rows(db, session_id)

    except (SQLAlchemyError, RuntimeError, OSError, ValueError) as e:
        logger.error(f'确认暂存订单时发生错误: {e!s}', exc_info=True)
        raise

    if confirmed > 0:
        # 本路径写的是**真实** order + inventory_log + product.current_stock（抵扣分支
        # 还会经 process_order_deduction 写 stock_out）—— 全是 /stock 缓存
        # （inventory:paginated，ttl=120s）的输入表。不失效则确认后页面最长 120s
        # 仍显示旧数（2026-10-13 评审发现的漏点；同族写路径 order/commands.py 等
        # 都有这两行）。
        await cache_mgr.invalidate_stock_and_order()
        schedule_post_commit_invalidation(db, cache_mgr.invalidate_stock_and_order)

    return confirmed, errors

async def import_staging_orders_from_excel(
    db: AsyncSession, file_content: bytes, session_id: str
) -> tuple[int, str, list[str]]:
    return await _generic_import_staging_from_excel(
        db, file_content, session_id,
        staging_model=StagingOrder,
        clear_func=clear_staging_orders_by_session,
        sheet_keyword='订单管理',
        entity_label='订单',
        build_entity=_build_order_entity,
        column_names={
            'customer': '客户名称',
            'product_name': '产品名称',
            'quantity': '订单数量',
            'deduct_stock': '抵扣备货',
            'note': '备注',
        },
        required_fields=['customer', 'product_name', 'quantity'],
    )


# ==================== 暂存备货服务 ====================
