"""
采购计划主单与明细 CRUD 操作

职责：采购计划主单的创建、更新、删除、明细增删改，以及相关的
    数据校验（_validate_plan_month / _validate_details_cross_month /
     _validate_products_exist / _validate_order_remaining）、
    主单持久化（含编号冲突重试 _persist_plan_with_retry）。

从 purchase_plan_crud.py 拆分而来，保持函数签名不变。
"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.exceptions import ConflictError, ServiceUnavailableError
from fastapi_app.services.notification_service import StockEvent, publish_stock_event
from fastapi_app.services.plan_utils import normalize_plan_date
from fastapi_app.services.purchase_plan_common import (
    _generate_plan_no,
    _invalidate_plan_caches,
    _log_action,
    _schedule_post_commit,
    logger,
)
from fastapi_app.services.purchase_plan_order_quota import (
    check_order_remaining,
    format_without_order_error,
)
from fastapi_app.services.purchase_plan_shipment import _get_shipped_fifo_map_safe
from fastapi_app.shared_models import (
    Customer,
    Product,
    PurchasePlan,
    PurchasePlanDetail,
)
from fastapi_app.shared_models.purchase_plan import PurchasePlanStatus


class PlanExistsError(ValueError):
    """该客户当月已存在采购计划（uq_ppl_month_customer 唯一约束冲突）"""


def _validate_plan_month(plan_month: str) -> tuple[int, int]:
    """验证并解析计划月份格式，返回(year, month)"""
    ym_parts = plan_month.split('-')
    if len(ym_parts) != 2:
        raise ValueError(f'月份格式不正确: {plan_month}，请使用 YYYY-MM 格式')
    return int(ym_parts[0]), int(ym_parts[1])


def _validate_details_cross_month(details: list[dict], target_year: int, target_month: int, plan_month: str) -> None:
    """验证明细日期不跨月"""
    for d in details:
        plan_date_val = normalize_plan_date(d['plan_date'])
        if plan_date_val.year != target_year or plan_date_val.month != target_month:
            raise ValueError(f"计划日期 {d['plan_date']} 与计划月份 {plan_month} 不一致，不允许跨月")


async def _validate_products_exist(db: AsyncSession, details: list[dict]) -> None:
    """验证明细中产品（barcode/product_name）均存在"""
    barcodes_to_check = list({d.get('barcode', '') for d in details if d.get('barcode')})
    if barcodes_to_check:
        result = await db.execute(select(Product.barcode).where(Product.barcode.in_(barcodes_to_check)))
        existing = {row[0] for row in result.all()}
        for d in details:
            barcode = d.get('barcode', '')
            if barcode and barcode not in existing:
                raise ValueError(f"69码 '{barcode}' 未找到对应产品")
    names_to_check = list({d.get('product_name', '') for d in details if not d.get('barcode') and d.get('product_name')})
    if names_to_check:
        result = await db.execute(select(Product.name).where(Product.name.in_(names_to_check)))
        existing = {row[0] for row in result.all()}
        for d in details:
            pname = d.get('product_name', '')
            if not d.get('barcode') and pname and pname not in existing:
                raise ValueError(f"产品 '{pname}' 未找到对应记录")


async def _validate_order_remaining(db: AsyncSession, customer_name: str, details: list[dict], action: str) -> None:
    """准入校验：明细必须对应「订单余量 > 0」的客户+产品

    取代原库存校验（2026-09 用户裁决）：库存是备货进度，不是「能不能排产」
    的准入条件；只要该客户该产品还有未发完的订单数量就允许添加计划。
    明细只带产品名，客户名由主单维度传入。

    Args:
        db: 异步数据库会话。
        customer_name: 计划所属客户名。
        details: 明细列表，需含 product_name 键。
        action: 错误文案中的动作词，如「无法创建出货计划」。

    Raises:
        ValueError: 存在无订单余量的明细时，文案列出全部客户/产品组合。
    """
    items = [{'customer_name': customer_name, 'product_name': d.get('product_name', '')} for d in details]
    missing = await check_order_remaining(db, items)
    if missing:
        raise ValueError(f'以下客户/产品没有订单余量，{action}：{format_without_order_error(missing)}')


async def _persist_plan_with_retry(db: AsyncSession, *, customer_id: int, customer_name: str, plan_month: str, remark: str, upload_batch: str, created_by: str) -> PurchasePlan:
    """创建主单记录，含编号冲突重试（最多3次）

    IntegrityError 区分两类冲突：
        - uq_ppl_month_customer：该客户当月已有计划，重试无意义 → 抛 PlanExistsError
        - plan_no 唯一冲突：编号生成竞态 → 重试生成新编号
    """
    for attempt in range(3):
        plan_no = await _generate_plan_no()
        try:
            async with db.begin_nested():
                plan = PurchasePlan(plan_no=plan_no, plan_month=plan_month, customer_id=customer_id, customer_name=customer_name, status='pending', remark=remark, upload_batch=upload_batch, created_by=created_by)
                db.add(plan)
                await db.flush()
            return plan
        except IntegrityError as e:
            err_msg = str(e.orig) if e.orig else str(e)
            # uq_ppl_month_customer 唯一约束：重试新 plan_no 仍会失败，直接终止
            if 'uq_ppl_month_customer' in err_msg or 'purchase_plans_customer_id_plan_month_key' in err_msg:
                raise PlanExistsError(f'该客户当月已存在采购计划：customer_id={customer_id} plan_month={plan_month}') from None
            # plan_no 唯一冲突 → 重试生成新编号
            if attempt == 2:
                raise ValueError('单号生成冲突，请勿重复提交') from None
            logger.warning(f'plan_no {plan_no} 冲突，重试({attempt + 1}/3)')

    # 防御性兜底：循环内每个分支要么 return 要么 raise，此处**不可达**。
    # 保留它的理由是把「第 3 次必 raise」这一隐式不变式显式化 ——
    # 否则若将来有人改动循环边界（如 range(3) → range(4)）或删掉 attempt==2 分支，
    # 函数会**静默返回 None**，调用方 `plan.id` 抛 AttributeError，极难定位。
    # （mypy 的 `return` 检查也依赖它才能确认返回契约成立。）
    raise ValueError('单号生成冲突，请勿重复提交')


async def create_plan(db: AsyncSession, *, customer_id: int, customer_name: str, plan_month: str, details: list[dict], remark: str='', created_by: str='', upload_batch: str='') -> dict:
    """
    创建采购计划主单 + 明细

    details 格式: [{'product_id': int, 'product_name': str, 'barcode': str,
                     'quantity': int, 'plan_date': str, 'remark': str}]
    """
    customer = await db.execute(select(Customer).where(Customer.id == customer_id))
    if not customer.scalar_one_or_none():
        raise ValueError(f'客户ID {customer_id} 不存在')
    target_year, target_month = _validate_plan_month(plan_month)
    _validate_details_cross_month(details, target_year, target_month, plan_month)
    await _validate_products_exist(db, details)
    await _validate_order_remaining(db, customer_name, details, '无法创建出货计划')
    plan = await _persist_plan_with_retry(db, customer_id=customer_id, customer_name=customer_name, plan_month=plan_month, remark=remark, upload_batch=upload_batch, created_by=created_by)
    for d in details:
        plan_date_val = normalize_plan_date(d['plan_date'])
        detail = PurchasePlanDetail(plan_id=plan.id, product_id=d['product_id'], product_name=d['product_name'], barcode=d['barcode'], plan_date=plan_date_val, quantity=d['quantity'], shipped_qty=0, remark=d.get('remark', ''))
        db.add(detail)
    await _log_action(db, plan.id, 'create', None, plan.to_dict(), created_by)
    await db.flush()

    async def _post_commit():
        await _invalidate_plan_caches(plan_month)
        await publish_stock_event(StockEvent.SHIPMENT_PLAN_UPLOADED, {'plan_id': plan.id, 'plan_no': plan.plan_no, 'customer_name': customer_name, 'detail_count': len(details)})
    _schedule_post_commit(db, _post_commit)

    logger.info(f'采购计划创建成功：{plan.plan_no} - {customer_name} - {len(details)}条明细')
    return {'plan_id': plan.id, 'plan_no': plan.plan_no}

async def update_plan(db: AsyncSession, plan_id: int, *, created_by: str='', **kwargs) -> dict:
    """更新采购计划主单信息（状态、备注等）"""
    # M-6（2026-11-21 审计）：schema 层 Literal 已校验，这里兜内部调用方——自由字符串
    # 曾让 completed 被改回 pending 绕过状态机（仿 PO 侧 P1-16）。守卫先于取数，
    # 非法值不产生任何 DB 访问。
    status_value = kwargs.get('status')
    if status_value is not None and status_value not in PurchasePlanStatus.ALL:
        raise ValueError(
            f'非法采购计划状态: {status_value!r}（允许: {", ".join(PurchasePlanStatus.ALL)}）')
    result = await db.execute(select(PurchasePlan).where(PurchasePlan.id == plan_id))
    plan = result.scalar_one_or_none()
    if not plan:
        raise ValueError('采购计划不存在')
    old_data = plan.to_dict()
    for field in ('status', 'remark'):
        if field in kwargs and kwargs[field] is not None:
            setattr(plan, field, kwargs[field])
    await db.flush()
    await _log_action(db, plan.id, 'update', old_data, plan.to_dict(), created_by)
    await db.flush()

    async def _post_commit():
        await _invalidate_plan_caches(plan.plan_month)
        await publish_stock_event(StockEvent.SHIPMENT_PLAN_UPLOADED, {'plan_id': plan.id, 'operation': 'update'})
    _schedule_post_commit(db, _post_commit)

    return plan.to_dict()

async def delete_plan(db: AsyncSession, plan_id: int, *, operator: str='') -> None:
    """删除采购计划主单及明细"""
    result = await db.execute(select(PurchasePlan).where(PurchasePlan.id == plan_id))
    plan = result.scalar_one_or_none()
    if not plan:
        raise ValueError('采购计划不存在')
    old_data = plan.to_dict()
    plan_month = plan.plan_month
    await db.delete(plan)
    await _log_action(db, plan.id, 'delete', old_data, None, operator)
    await db.flush()

    async def _post_commit():
        await _invalidate_plan_caches(plan_month)
        await publish_stock_event(StockEvent.STOCK_CHANGED, {'plan_id': plan_id, 'operation': 'delete', 'customer_name': old_data.get('customer_name', '')})
    _schedule_post_commit(db, _post_commit)

    logger.info(f'采购计划删除成功：ID={plan_id}')

async def _guard_detail_not_shipped_out(
    db: AsyncSession, detail: PurchasePlanDetail, customer_name: str | None, plan_month: str,
) -> int:
    """状态守卫：已出清的明细行禁止改/删。返回该行的实时出货量。

    判定口径（owner 2026-12-07 裁定按**出货量**）：FIFO 实时分配的出货量 >= 计划数量
    即「已出清」，抛 ConflictError（409）。部分出货允许改/删 —— 但数量不得低于已出货量
    （由调用方校验），否则 FIFO 会把多出的出货挤到别的行造成负「待出」。

    为什么不用主单 status：该字段是整单汇总（`_recalc_plan_status`），粒度太粗，
    同一主单里未出货的行会被误拦。
    为什么不用生产量：生产量（DailyProductionRecord，产品级、不分客户、回看 1 个月）
    与改/删时的 FIFO 重分配（StockOut，按客户+产品、回看 12 个月）不是同一套口径，
    按它守卫会放过真正的重分配风险、也会因「别的客户生产过同产品」而误拦。

    FIFO 降级时（查询超时/不可用）判据不可信 —— 此时**拒绝**改删（503），不能放行：
    放行等于把「查询挂了」当成「这行没出货」，已出清的行就能被改/删，重分配风险
    正是本次要防的。前端 `shipped_degraded` 只覆盖「列表查询时已降级」这一种，
    用户打开弹窗后才降级的情况只能靠这里兜住。
    """
    shipped_fifo_map, degraded = await _get_shipped_fifo_map_safe(
        db, [detail], {detail.plan_id: customer_name} if customer_name else None, plan_month,
    )
    if degraded:
        raise ServiceUnavailableError(
            '出货数据暂时获取失败，无法确认该行是否已出清，请稍后重试。'
        )
    shipped = shipped_fifo_map.get(detail.id, 0)
    if shipped >= detail.quantity:
        raise ConflictError(
            f'该行已出货 {shipped} 件，已出清，不能修改或删除。如需调整请先撤销对应出货单。'
        )
    return shipped


async def update_detail(db: AsyncSession, detail_id: int, *, created_by: str='', **kwargs) -> dict:
    """更新单条明细

    2026-09 修订：数量增加不再校验库存，改为校验「订单余量 > 0」
    （与 create_plan / add_details 同一准入口径）。
    2026-12-07：加状态守卫 —— 已出清的行禁止修改（见 _guard_detail_not_shipped_out）。
    """
    result = await db.execute(select(PurchasePlanDetail).where(PurchasePlanDetail.id == detail_id))
    detail = result.scalar_one_or_none()
    if not detail:
        raise ValueError('明细记录不存在')
    # 获取 plan_month（用于缓存清除）与 customer_name（用于订单余量校验）
    plan_result = await db.execute(select(PurchasePlan.plan_month, PurchasePlan.customer_name).where(PurchasePlan.id == detail.plan_id))
    plan_month_row = plan_result.first()

    # 状态守卫：已出清 → 409。必须先于任何写操作，且不依赖 kwargs 是否含数量/日期
    # —— 只改备注同样不许（守卫按行状态，不按字段）。
    shipped_qty = 0
    if plan_month_row:
        shipped_qty = await _guard_detail_not_shipped_out(
            db, detail, plan_month_row[1], plan_month_row[0],
        )

    # 数量增加时仍需准入校验：该客户+该产品必须有订单余量
    new_quantity = kwargs.get('quantity')
    if new_quantity is not None and new_quantity > detail.quantity and plan_month_row:
        await _validate_order_remaining(db, plan_month_row[1], [{'product_name': detail.product_name}], '无法增加数量')

    # 数量不得低于已出货量：放行会让 FIFO 把多出的出货挤到别的行，造成负「待出」
    if new_quantity is not None and shipped_qty > 0 and new_quantity < shipped_qty:
        raise ValueError(
            f'数量不能低于已出货的 {shipped_qty} 件（当前计划 {detail.quantity} 件）'
        )

    for field in ('quantity', 'plan_date', 'remark'):
        if field in kwargs and kwargs[field] is not None:
            if field == 'plan_date':
                detail.plan_date = normalize_plan_date(kwargs[field])
            else:
                setattr(detail, field, kwargs[field])
    # 第八轮审计：create/add_details 都有跨月校验，update_detail 漏了 —— 改期到别的月时
    # 日历按 plan_month 取数、按 plan_date 落格，数字静默丢失/不一致。
    if detail.plan_date is not None and plan_month_row:
        expected = plan_month_row[0]  # 'YYYY-MM'
        y, m = (int(x) for x in expected.split('-'))
        if detail.plan_date.year != y or detail.plan_date.month != m:
            raise ValueError(
                f'计划日期 {detail.plan_date.isoformat()} 与计划月份 {expected} 不一致，不允许跨月'
            )
    await db.flush()

    # F2-1：detail.shipped_qty 是 [DEPRECATED] 缓存列（只有出货 recalc 写它），而列表/详情/
    # 进度三条读路径用的是 FIFO 实时分配。改数量或改期恰恰会改变分配结果，响应若仍回缓存列，
    # 前端保存后这一行就跳回与列表不一致的数字。不传 plan_month → 不走月缓存，
    # 否则把未提交的分配结果写进 plan_fifo:* 会污染其它请求（与 get_plan_detail 同口径）。
    shipped_fifo_map, fifo_degraded = await _get_shipped_fifo_map_safe(
        db, [detail], {detail.plan_id: plan_month_row[1]} if plan_month_row else None,
    )
    result_dict = detail.to_dict()
    shp_qty = shipped_fifo_map.get(detail.id, 0)
    result_dict['shipped_qty'] = shp_qty
    result_dict['remaining_qty'] = detail.quantity - shp_qty
    result_dict['fifo_degraded'] = fifo_degraded

    async def _post_commit():
        if plan_month_row:
            await _invalidate_plan_caches(plan_month_row[0])
        await publish_stock_event(StockEvent.SHIPMENT_PLAN_UPLOADED, {'detail_id': detail_id, 'operation': 'update_detail'})
    _schedule_post_commit(db, _post_commit)

    return result_dict

async def delete_detail(db: AsyncSession, detail_id: int) -> None:
    """删除单条明细

    2026-12-07：加状态守卫 —— 已出清的行禁止删除。部分出货允许删（owner 裁定），
    删除后该行已分配的出货会由 FIFO 改分配到同客户同产品的其它计划行。
    """
    result = await db.execute(select(PurchasePlanDetail).where(PurchasePlanDetail.id == detail_id))
    detail = result.scalar_one_or_none()
    if not detail:
        raise ValueError('明细记录不存在')
    plan_result = await db.execute(select(PurchasePlan.plan_month, PurchasePlan.customer_name).where(PurchasePlan.id == detail.plan_id))
    plan_month_row = plan_result.first()

    # 状态守卫：已出清 → 409。必须先于 db.delete
    if plan_month_row:
        await _guard_detail_not_shipped_out(
            db, detail, plan_month_row[1], plan_month_row[0],
        )

    await db.delete(detail)
    await db.flush()

    async def _post_commit():
        if plan_month_row:
            await _invalidate_plan_caches(plan_month_row[0])
        await publish_stock_event(StockEvent.STOCK_CHANGED, {'detail_id': detail_id, 'operation': 'delete_detail'})
    _schedule_post_commit(db, _post_commit)

async def add_details(db: AsyncSession, plan_id: int, details: list[dict]) -> dict:
    """向主单追加明细

    2026-09 修订：不再校验库存，改为校验「订单余量 > 0」，
    与 create_plan 行为一致。
    """
    result = await db.execute(select(PurchasePlan).where(PurchasePlan.id == plan_id))
    plan = result.scalar_one_or_none()
    if not plan:
        raise ValueError('采购计划不存在')
    ym_parts = plan.plan_month.split('-')
    target_year, target_month = (int(ym_parts[0]), int(ym_parts[1]))
    await _validate_products_exist(db, details)
    await _validate_order_remaining(db, plan.customer_name, details, '无法追加明细')
    added = 0
    for d in details:
        plan_date_val = normalize_plan_date(d['plan_date'])
        if plan_date_val.year != target_year or plan_date_val.month != target_month:
            raise ValueError(f"计划日期 {d['plan_date']} 与主单月份 {plan.plan_month} 不一致")
        detail = PurchasePlanDetail(plan_id=plan_id, product_id=d['product_id'], product_name=d['product_name'], barcode=d['barcode'], plan_date=plan_date_val, quantity=d['quantity'], shipped_qty=0, remark=d.get('remark', ''))
        db.add(detail)
        added += 1
    await db.flush()

    async def _post_commit():
        await _invalidate_plan_caches(plan.plan_month)
    _schedule_post_commit(db, _post_commit)

    return {'added_count': added}
