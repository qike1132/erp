"""暂存备货实体业务

从 staging_service.py 按实体拆出,行为与原实现完全一致。
"""
import logging
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import CursorResult, delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.cache_invalidation import cache_mgr, schedule_post_commit_invalidation
from fastapi_app.core.exceptions import NotFoundError
from fastapi_app.core.state_machine import StagingAction, StagingStatus, staging_machine
from fastapi_app.services.batch_import_core import (
    _import_idem_key,
    _row_factory_rejected,
    _row_failure_message,
)
from fastapi_app.services.numbering import generate_stockin_number
from fastapi_app.services.staging._generic import (
    _generic_import_staging_from_excel,
    _generic_update_staging_entity,
)
from fastapi_app.shared_models import InventoryLog, StagingStockIn, StockIn
from fastapi_app.utils import parse_date_value, validate_customer_name

logger = logging.getLogger(__name__)


def _build_stockin_entity(
    fields: dict, session_id: str, product_id: int | None, qty: int,
    is_validated: bool, validation_error: str, product_name: str,
    product=None,
) -> StagingStockIn:
    stockin_date = parse_date_value(fields.get('stockin_date')) or datetime.now(UTC)  # aware UTC：staging_stock_in.stockin_date 列为 timestamptz
    return StagingStockIn(
        session_id=session_id,
        customer=str(fields.get('customer') or '').strip(),
        stockin_date=stockin_date,
        product_name=product_name,
        product_barcode='',
        product_id=product_id,
        quantity=qty,
        note=str(fields.get('note', '') or '').strip(),
        is_validated=is_validated,
        validation_error=validation_error,
        status=StagingStatus.PENDING,
    )

async def _validate_stockin_customer(row_data: dict, idx: int) -> list[str]:
    customer = row_data.get('客户名称') or row_data.get('客户')
    if not customer:
        return []
    is_valid, error_msg = validate_customer_name(str(customer).strip())
    if not is_valid:
        return [f'第{idx}行：{error_msg}']
    return []

def _stockin_extra_updates(entity, data: dict, _db: AsyncSession) -> None:
    if 'stockin_date' in data:
        entity.stockin_date = parse_date_value(data['stockin_date']) or datetime.now(UTC)  # aware UTC：列已迁移为 timestamptz
    if 'note' in data:
        entity.note = data['note']

async def get_staging_stockins(db: AsyncSession, session_id: str) -> list[dict]:
    result = await db.execute(
        select(StagingStockIn)
        .where(StagingStockIn.session_id == session_id, StagingStockIn.status == StagingStatus.PENDING)
        .order_by(StagingStockIn.created_at.desc())
    )
    stockins = result.scalars().all()
    return [stockin.to_dict() for stockin in stockins]

async def clear_staging_stockins_by_session(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        delete(StagingStockIn).where(StagingStockIn.session_id == session_id)
    )
    await db.flush()
    # DELETE 的 execute 结果为 CursorResult（与 staging/stockout.py 同写法）
    return cast(CursorResult, result).rowcount

async def clear_staging_stockins(db: AsyncSession, session_id: str):
    await clear_staging_stockins_by_session(db, session_id)

async def delete_staging_stockin(db: AsyncSession, stockin_id: int, session_scope: str | None = None):
    conditions = [StagingStockIn.id == stockin_id]
    if session_scope:
        conditions.append(StagingStockIn.session_id.like(f'{session_scope}%'))
    result = await db.execute(select(StagingStockIn).where(*conditions))
    stockin = result.scalar_one_or_none()
    if not stockin:
        raise NotFoundError(f"暂存备货 {stockin_id} 不存在")
    await db.delete(stockin)
    await db.flush()

async def update_staging_stockin(db: AsyncSession, stockin_id: int, data: dict,
                                 session_scope: str | None = None) -> dict:
    return await _generic_update_staging_entity(
        db, stockin_id, data, StagingStockIn, '暂存备货',
        extra_updates=_stockin_extra_updates,
        session_scope=session_scope,
    )

async def _write_confirmed_stockin(
    db: AsyncSession, staging: StagingStockIn, *, scoped_factory: str | None,
) -> None:
    """把一条暂存备货写成正式 stock_in（含库存与流水）；失败抛 ValueError。

    从 :func:`confirm_staging_stockins` 抽出的单行写入体（只为满足函数长度门禁）。
    锁序为 Product → StockIn（2026-12-02 复审 Low）。工厂闸门（2026-11-17 上线前
    审计 P0-1）放在产品解析之后、apply_stock_delta_locked 之前：他厂行抛 ValueError，
    由调用方的行级 except 兜成「该行错误 + 状态 REJECT」，其余行照常确认（与导入
    路径同语义）。
    """
    from fastapi_app.shared.stock_concurrency import apply_stock_delta_locked, get_product_for_update

    stockin_no = await generate_stockin_number(db)

    # 锁序（2026-12-02 复审 Low）：必须先锁 Product，再 add/flush StockIn。
    # StockIn.product_id 是 FK，INSERT 会对 Product 行取 FOR KEY SHARE；旧实现依赖
    # autoflush=False 才没有先落库，换一个 autoflush=True 的会话就会复现 H-2 的 40P01。
    # 契约同 stock_in_service.create_stockin_core。
    product_id = staging.product_id
    if product_id is None:
        raise ValueError(f'备货{staging.customer}-{staging.product_name}产品不存在(ID:{product_id})')
    product = await get_product_for_update(db, product_id)
    if not product:
        raise ValueError(f'备货{staging.customer}-{staging.product_name}产品不存在(ID:{staging.product_id})')
    # 工厂闸门（2026-11-17 上线前审计 P0-1）：厂绑定用户不得确认他厂产品的暂存备
    # 货行 —— 否则 apply_stock_delta_locked 会直接改他厂 current_stock。
    if _row_factory_rejected(scoped_factory, product.factory):
        raise ValueError(f'备货{staging.customer}-{staging.product_name}的产品不在你的工厂范围，已拒绝')

    stockin = StockIn(
        stockin_no=stockin_no,
        stockin_date=staging.stockin_date or datetime.now(UTC),  # aware UTC：stockin_date 列为 timestamptz
        customer=staging.customer,
        product_id=staging.product_id,
        quantity=staging.quantity,
        note=staging.note,
    )
    db.add(stockin)
    # 统一写入口：持锁路径也要带 version 守卫并递增 version，
    # 否则与走乐观锁的写入口并发时会因 WHERE version=旧值 仍命中而丢失更新。
    updated = await apply_stock_delta_locked(db, product, staging.quantity)
    # M-14 回归修复：测试替身的 product 可能无 current_stock 属性——
    # 统一入口返回的对象缺字段时前后结存记 None（历史行允许 NULL），
    # 不让对账增强反过来打断确认主流程。
    before_stock: int | None
    after_stock: int | None
    try:
        before_stock = updated.current_stock - staging.quantity
        after_stock = updated.current_stock
    except AttributeError:
        # 测试替身缺 current_stock：结存记 None（历史行允许 NULL），不打断主流程
        before_stock = after_stock = None

    log = InventoryLog(
        product_id=staging.product_id,
        change_type='备货',
        change_quantity=staging.quantity,
        related_id=stockin_no,
        # M-14（2026-11-21 审计）：补前后结存，inventory_reconcile 对账可追溯
        quantity_before=before_stock,
        quantity_after=after_stock,
        idem_key=_import_idem_key(
            'stockin', staging.customer, product_id, staging.quantity,
            staging.stockin_date or datetime.now(UTC),
        ),
        note=f'批量导入备货：{stockin_no}',
    )
    db.add(log)


async def confirm_staging_stockins(
    db: AsyncSession, session_id: str, *, scoped_factory: str | None = None,
) -> tuple[int, list[str]]:
    """把暂存备货确认为正式 stock_in，返回 ``(确认条数, 错误消息)``。

    Args:
        scoped_factory: 厂绑定用户的工厂闸门（2026-11-17 上线前审计 P0-1）。本函数
            写 stock_in + inventory_log + product.current_stock，此前**全程无工厂校验**，
            而暂存行的 product_id 来自按名字的**全表**映射 —— 厂绑定用户可给他厂产品
            建库存、改库存数，单据看起来完全合法。非空时他厂行按行拒绝（与导入路径
            同语义，不整批失败），其余行照常确认；None = 超管/未绑定厂，行为不变。
    """

    # 2026-12-02 审计 H-1：确认必须先锁住待确认的暂存行，再读进内存。
    # 旧实现是普通 SELECT，两个并发/双击请求都能读到同一批行，随后各自入库；
    # READ COMMITTED 下 FOR UPDATE 等锁后会重新求值 WHERE，已被前一事务删掉的行
    # 不再返回，第二个请求自然落到「没有可确认」。按 id 升序加锁，避免交叉死锁。
    result = await db.execute(
        select(StagingStockIn).where(
            StagingStockIn.session_id == session_id,
            StagingStockIn.status == StagingStatus.PENDING,
            StagingStockIn.is_validated.is_(True),
        ).order_by(StagingStockIn.id).with_for_update()
    )
    staging_stockins = result.scalars().all()

    if not staging_stockins:
        return 0, ["没有可确认的备货"]

    confirmed = 0
    errors: list[str] = []

    for staging in staging_stockins:
        try:
            async with db.begin_nested():
                if staging.quantity <= 0:
                    errors.append(f'备货{staging.customer}-{staging.product_name}数量无效: {staging.quantity}')
                    staging.status = staging_machine.transition(staging.status, StagingAction.REJECT)
                    continue

                await _write_confirmed_stockin(db, staging, scoped_factory=scoped_factory)

                staging.status = staging_machine.transition(staging.status, StagingAction.APPROVE)
                confirmed += 1

        except (ValueError, TypeError, OSError, SQLAlchemyError) as e:
            errors.append(f'备货{staging.customer}-{staging.product_name}确认失败: {_row_failure_message(e)}')
            staging.status = staging_machine.transition(staging.status, StagingAction.REJECT)

    # P2（2026-10-24）：DELETE 前必须 flush（session 为 autoflush=False，
    # 上面改的 status 尚未落库，Core DELETE 不会触发 autoflush → 匹配 0 行）。
    # M-13（2026-11-21 审计）：APPROVED 行确认后同样清理，防 staging 表无界增长。
    await db.flush()
    await db.execute(
        delete(StagingStockIn).where(
            StagingStockIn.session_id == session_id,
            StagingStockIn.status.in_([StagingStatus.REJECTED, StagingStatus.APPROVED]),
        )
    )
    await db.flush()

    if confirmed:
        # 采购订单自动生成：提交后投递扫描任务（替代采购中心人工「一键审核」）
        from fastapi_app.services.purchase._auto_generate import schedule_auto_generate_purchase_orders
        schedule_auto_generate_purchase_orders(db)
        # 本路径写的是**真实** stock_in + inventory_log + product.current_stock ——
        # 全是 /stock 缓存（inventory:paginated，ttl=120s）的输入表。不失效则确认后
        # 页面最长 120s 仍显示旧数（2026-10-13 评审发现的漏点；同族写路径
        # stock_in_service.py 等处都有这两行）。
        await cache_mgr.invalidate_stock_and_order()
        schedule_post_commit_invalidation(db, cache_mgr.invalidate_stock_and_order)
    return confirmed, errors

async def import_staging_stockins_from_excel(
    db: AsyncSession, file_content: bytes, session_id: str
) -> tuple[int, str, list[str]]:
    return await _generic_import_staging_from_excel(
        db, file_content, session_id,
        staging_model=StagingStockIn,
        clear_func=clear_staging_stockins_by_session,
        sheet_keyword='备货管理',
        entity_label='备货',
        build_entity=_build_stockin_entity,
        column_names={
            'customer': '客户名称',
            'product_name': '产品名称',
            'quantity': '备货数量',
            'stockin_date': '时间',
            'note': '备注',
        },
        required_fields=['customer', 'product_name', 'quantity'],
        extra_row_validations=_validate_stockin_customer,
    )


# ==================== 暂存出货服务 ====================
