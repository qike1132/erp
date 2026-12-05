"""
产品管理业务逻辑服务

核心业务逻辑，异步 SQLAlchemy 实现。
"""
import logging
from decimal import Decimal

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.cache import CacheDomain, cache_result
from fastapi_app.core.cache_invalidation import InvalidationStrategy, cache_mgr
from fastapi_app.core.cache_keys import PRODUCT_LIST_CACHE_PATTERN

# N-3（2026-11-21 审计）：_schedule_post_commit 副本收编——canonical 是
# core.domain_events.schedule_post_commit_callback（post-commit 调度唯一实现）。
# 以原别名导入，既有调用点与测试 patch 点（product_service._schedule_post_commit）不变。
from fastapi_app.core.domain_events import schedule_post_commit_callback as _schedule_post_commit
from fastapi_app.core.redis_wrapper import safe_delete_pattern
from fastapi_app.core.sanitizer import escape_like
from fastapi_app.core.validators import validate_not_empty
from fastapi_app.services.bom_service import has_bom as product_has_bom  # noqa: F401
from fastapi_app.services.product_visibility import unassigned_product, visible_to_customer
from fastapi_app.services.signed_urls import strip_upload_signature
from fastapi_app.shared.stock_concurrency import (
    apply_stock_delta_locked,
    assert_stock_available,
    get_product_for_update,
)
from fastapi_app.shared_models import (
    Customer,
    DailyProductionRecord,
    InventoryLog,
    Order,
    OrderItem,
    Product,
    ProductCustomer,
    StockIn,
    StockOut,
)

logger = logging.getLogger(__name__)


async def _invalidate_product_list_cache() -> None:
    """失效商品列表分页缓存（product:list:*）。

    商品写操作会改变列表首屏内容，必须失效；与域级失效是「广覆盖 + 竞态兜底」的分工，
    不是重复：
      · 域级失效（cache_mgr.invalidate 的 PRODUCT/INVENTORY 域，映射见 core/cache.py 的
        _DOMAIN_PATTERN_MAP）可能在**提交前**触发，用于广覆盖各类改库存/产品/BOM 的写入口；
      · 本回调在**提交后**执行，保证提交完成后必定再清一次，从而清除并发读在提交前
        读到旧数据并回写缓存所产生的脏数据，消除竞态窗口。

    作为 post-commit 回调执行；自带异常兜底，缓存侧故障不得影响业务返回
    （db_transaction 对回调亦有一层兜底）。
    """
    try:
        await safe_delete_pattern(PRODUCT_LIST_CACHE_PATTERN, context="商品列表缓存")
    except Exception:  # broad-except: 缓存失效失败不得影响业务主流程
        logger.warning("商品列表缓存失效失败", exc_info=True)


async def _invalidate_product_search_cache() -> None:
    """失效产品搜索缓存（product:search:*）。

    客户归属变化会改变「哪些客户能搜到这个 SKU」，产品改名/改条码会改变关键词命中，
    两者都必须清搜索缓存，否则最长 5 分钟内下单页仍按旧归属返回结果。

    PRODUCT 域现已映射 product:search:*（见 core/cache.py），域级失效会在提交前
    广覆盖一次；本回调仍在提交后清一次，用于消除并发读回写脏数据的竞态窗口。
    """
    try:
        from fastapi_app.services.product_search_service import product_search_service
        await product_search_service.invalidate_cache()
    except Exception:  # broad-except: 缓存失效失败不得影响业务主流程
        logger.warning("产品搜索缓存失效失败", exc_info=True)


async def _sync_product_customers(db: AsyncSession, product_id: int, customer_ids: list[int]) -> None:
    """整体替换某产品的客户归属（先删后插）。

    传空列表 = 清空归属，产品回到「所有客户可见」。

    Raises:
        ValueError: 含不存在的客户 ID（转 400，而不是让外键违例变成 500）。
    """
    unique_ids = list(dict.fromkeys(customer_ids))
    if unique_ids:
        found = set((await db.execute(
            select(Customer.id).where(Customer.id.in_(unique_ids))
        )).scalars().all())
        missing = [cid for cid in unique_ids if cid not in found]
        if missing:
            raise ValueError(f'客户不存在（ID: {", ".join(str(m) for m in missing)}）')

    await db.execute(delete(ProductCustomer).where(ProductCustomer.product_id == product_id))
    for customer_id in unique_ids:
        db.add(ProductCustomer(product_id=product_id, customer_id=customer_id))
    await db.flush()


async def _load_customers_for_products(db: AsyncSession, product_ids: list[int]) -> dict[int, list[dict]]:
    """一次查询取回 {product_id: [{id, name}, ...]}，避免列表页逐行 N+1。"""
    if not product_ids:
        return {}
    rows = (await db.execute(
        select(ProductCustomer.product_id, Customer.id, Customer.name)
        .join(Customer, Customer.id == ProductCustomer.customer_id)
        .where(ProductCustomer.product_id.in_(product_ids))
        .order_by(Customer.name)
    )).all()
    grouped: dict[int, list[dict]] = {}
    for product_id, customer_id, name in rows:
        grouped.setdefault(product_id, []).append({'id': customer_id, 'name': name})
    return grouped


class ProductDeleteError(Exception):
    """产品删除错误基类"""
    def __init__(self, message: str, error_code: str):
        self.message = message
        self.error_code = error_code
        super().__init__(self.message)


class ProductNotFoundError(ProductDeleteError):
    """产品不存在错误"""
    def __init__(self, product_id: int):
        super().__init__(
            message=f"产品不存在（ID: {product_id}）",
            error_code="PRODUCT_NOT_FOUND"
        )


class ProductHasRelatedOrdersError(ProductDeleteError):
    """产品有关联订单错误"""
    def __init__(self, product_name: str, order_count: int):
        super().__init__(
            message=f"产品「{product_name}」已关联 {order_count} 个订单，无法删除",
            error_code="HAS_RELATED_ORDERS"
        )


class ProductHasRelatedStockInsError(ProductDeleteError):
    """产品有关联入库单错误"""
    def __init__(self, product_name: str, stockin_count: int):
        super().__init__(
            message=f"产品「{product_name}」已关联 {stockin_count} 条备货记录，无法删除",
            error_code="HAS_RELATED_STOCK_INS"
        )


class ProductHasRelatedStockOutsError(ProductDeleteError):
    """产品有关联出库单错误"""
    def __init__(self, product_name: str, stockout_count: int):
        super().__init__(
            message=f"产品「{product_name}」已关联 {stockout_count} 条出货记录，无法删除",
            error_code="HAS_RELATED_STOCK_OUTS"
        )


class ProductHasRelatedRecordsError(ProductDeleteError):
    """产品仍被计数未覆盖的表引用（采购计划明细、外发工序预设等）。

    只能由删除时的外键违例暴露，用于把 IntegrityError 转成可读的业务拒绝。
    """
    def __init__(self, product_name: str):
        super().__init__(
            message=f"产品「{product_name}」仍被历史单据引用，无法删除",
            error_code="HAS_RELATED_RECORDS"
        )


@cache_result(key_prefix="products:all", ttl=60, local_ttl=15,
              key_builder=lambda **kwargs: f"limit{kwargs.get('limit', 5000)}")
async def get_products(db: AsyncSession, limit: int = 5000) -> list[dict]:
    """获取所有产品列表（内部使用，如搜索、映射构建等场景）

    Args:
        limit: 最大返回条数，防止全表扫描导致内存溢出
    """
    result = await db.execute(
        select(Product).order_by(Product.create_time.desc()).limit(limit)
    )
    products = result.scalars().all()
    return [p.to_dict() for p in products]


async def get_product_barcode_map(db: AsyncSession, limit: int | None = None, batch_size: int = 1000) -> dict[str, str]:
    """构建 {barcode: name} 映射，使用分页迭代避免全量加载到内存。

    替代 validate_staging 场景下的 get_products(db) 全量调用，
    仅 SELECT barcode 和 name 两列，跳过空条码。

    Args:
        db: 异步数据库会话。
        limit: 可选，限制总返回条数（None 表示不限制）。
        batch_size: 单批查询大小，默认 1000。

    Returns:
        dict[str, str]: {barcode: product_name} 映射，空条码被跳过。
    """
    result_map: dict[str, str] = {}
    offset = 0
    while True:
        batch_limit = batch_size
        if limit is not None:
            remaining = limit - len(result_map)
            if remaining <= 0:
                break
            batch_limit = min(batch_size, remaining)
        result = await db.execute(  # batch-loop: 分页批量拉取(offset/limit 游标),非 N+1
            select(Product.barcode, Product.name)
            .where(Product.barcode.isnot(None), Product.barcode != '')
            .limit(batch_limit)
            .offset(offset)
        )
        rows = result.all()
        if not rows:
            break
        for barcode, name in rows:
            result_map[barcode] = name
        if len(rows) < batch_limit:
            break
        offset += batch_limit
    return result_map


async def get_products_page(db: AsyncSession, page: int = 1, per_page: int = 20, search: str = '',
                            customer_id: int | None = None,
                            only_unassigned: bool = False) -> dict:
    """获取产品列表（分页+搜索+客户归属筛选），避免产品数过大时全量加载

    Args:
        customer_id: 只看该客户可见的 SKU（属于该客户，或未挂客户）；None = 不过滤。
        only_unassigned: 只看未挂客户的 SKU（补齐存量归属用），优先于 customer_id。
    """
    per_page = min(max(1, per_page), 200)
    conditions = []
    if search:
        escaped = escape_like(search)
        conditions.append(or_(
            Product.name.ilike(f'%{escaped}%', escape='\\'),
            Product.barcode.ilike(f'%{escaped}%', escape='\\'),
        ))
    if only_unassigned:
        conditions.append(unassigned_product())
    elif customer_id is not None:
        conditions.append(visible_to_customer(customer_id))

    query = select(Product)
    count_query = select(func.count(Product.id))
    if conditions:
        query = query.where(*conditions)
        count_query = count_query.where(*conditions)

    total = (await db.execute(count_query)).scalar() or 0
    result = await db.execute(
        query.order_by(Product.create_time.desc())
        .offset((page - 1) * per_page).limit(per_page)
    )
    products = result.scalars().all()
    items = [p.to_dict() for p in products]
    customers_by_product = await _load_customers_for_products(db, [p.id for p in products])
    for item in items:
        item['customers'] = customers_by_product.get(item['id'], [])
    return {
        'items': items,
        'total': total,
        'page': page,
        'per_page': per_page,
    }


async def create_product(db: AsyncSession, name: str, barcode: str | None,
                         image: str | None, initial_stock: int,
                         price: float | None = None,
                         factory: str | None = None,
                         hidden_carton_ratio: int | None = None,
                         is_blind_box: bool = False,
                         has_hidden_role: bool = False,
                         customer_ids: list[int] | None = None) -> dict:
    """
    创建产品

    业务规则：
    - 产品名称不能为空
    - 产品名称唯一（不区分大小写）
    - 初始库存 >= 0
    - 初始库存 > 0 时记录 InventoryLog
    - customer_ids 非空时挂上客户归属；留空 = 所有客户可见
    - hidden_carton_ratio 正整数（schema 已 gt=0），None = 不启用陈列样规则
    """
    validate_not_empty(name, "产品名称")
    if initial_stock < 0:
        raise ValueError('初始库存不能为负数')

    # 检查名称唯一性
    result = await db.execute(
        select(Product).where(func.lower(Product.name) == func.lower(name))
    )
    existing = result.scalar_one_or_none()
    if existing:
        raise ValueError(f'产品名称"{name}"已存在，每个产品名称必须是唯一的！')

    product = Product(
        name=name,
        barcode=barcode or '',
        price=price or 0,
        image=strip_upload_signature(image or ''),
        factory=factory or '',
        initial_stock=initial_stock,
        current_stock=initial_stock,
        # 配比只在「盲盒 + 有隐藏款」时才有意义（OCR M4）：否则入库即为永不生效
        # 的休眠值，将来一旦打开开关会突然生效，属于隐蔽脏数据。
        hidden_carton_ratio=hidden_carton_ratio if (is_blind_box and has_hidden_role) else None,
        is_blind_box=is_blind_box,
        # 非盲盒 SKU 不应带隐藏款标记：入库前归一，避免「有隐藏款但未启用盲盒」的脏状态
        has_hidden_role=bool(has_hidden_role) if is_blind_box else False,
    )
    db.add(product)
    try:
        await db.flush()
    except IntegrityError as e:
        # 并发场景下 SELECT 检查与 INSERT 之间可能存在竞态，
        # 由 DB 唯一约束兜底，转为友好的业务错误（db_transaction 会将 ValueError 转 400）
        if 'product_name_key' in str(e.orig).lower() or 'uq_product_name' in str(e.orig).lower():
            raise ValueError(f'产品名称"{name}"已存在，每个产品名称必须是唯一的！') from e
        raise

    if initial_stock > 0:
        log = InventoryLog(
            product_id=product.id,
            change_type='初始库存',
            change_quantity=initial_stock,
            related_id=str(product.id),
            note='初始库存设置'
        )
        db.add(log)

    if customer_ids:
        await _sync_product_customers(db, product.id, customer_ids)

    await db.flush()
    await db.refresh(product)
    await cache_mgr.invalidate(InvalidationStrategy.DOMAIN, CacheDomain.ORDER_AND_INVENTORY | CacheDomain.PRODUCT | CacheDomain.STOCKIN
        # M-14（2026-12-05 审计）：补 REPORT —— 产品改名后报表五个 tab 的「产品名称」
        # 列陈旧最多 30s（reports:* ttl=30；报表用 COALESCE(p.name, oi.product_name)
        # 显示产品名）。纯展示、TTL 短，但 PRODUCT 域的 pattern 里没有 reports:*。
        | CacheDomain.REPORT)
    _schedule_post_commit(db, _invalidate_product_list_cache)
    _schedule_post_commit(db, _invalidate_product_search_cache)
    logger.info(f'产品添加成功：{name}，初始库存：{initial_stock}')
    return product.to_dict()


async def _apply_name_change(
    db: AsyncSession, product: Product, name: str | None, product_id: int,
) -> None:
    """改名（含产品内唯一性检查，排除自身）；未改名直接返回。"""
    if not (name and name.strip() != product.name):
        return
    result = await db.execute(
        select(Product).where(
            func.lower(Product.name) == func.lower(name),
            Product.id != product_id,
        )
    )
    if result.scalar_one_or_none():
        raise ValueError(f'产品名称"{name}"已存在，每个产品名称必须是唯一的！')
    product.name = name


def _blind_box_triple(product: Product) -> tuple[bool, bool, int | None]:
    """盲盒三件套的可比较快照（开关 / 隐藏款 / 配比）。"""
    return (
        bool(product.is_blind_box),
        bool(product.has_hidden_role),
        product.hidden_carton_ratio,
    )


def _schedule_blind_box_resync_if_changed(
    db: AsyncSession, product: Product, product_id: int, before: tuple,
) -> None:
    """盲盒三件套实际变化时，注册提交后的 pending 单强制重算。

    开关/隐藏款/配比决定「每个角色做多少个」，变更后旧数量全部作废；
    未变化不触发，避免每次编辑产品都重建采购明细。
    """
    if _blind_box_triple(product) == before:
        return
    from fastapi_app.services.purchase._auto_generate import (
        schedule_blind_box_changed_side_effects,
    )
    schedule_blind_box_changed_side_effects(db, product_id)


def _apply_blind_box_fields(
    product: Product, *,
    hidden_carton_ratio: int | None,
    hidden_carton_ratio_provided: bool,
    is_blind_box: bool | None,
    has_hidden_role: bool | None,
) -> None:
    """更新盲盒三件套并互相归一（关闭盲盒 / 无隐藏款时清空配比）。

    三态约定：``is_blind_box`` / ``has_hidden_role`` 为 None 表示「未提交不改动」；
    ``hidden_carton_ratio_provided`` 区分「未提交」与「显式 null 清空」。
    """
    if hidden_carton_ratio_provided:
        product.hidden_carton_ratio = hidden_carton_ratio
    if is_blind_box is not None:
        product.is_blind_box = is_blind_box
        if not is_blind_box:
            # 关闭盲盒时同步清掉隐藏款标记与配比：两者只对盲盒 SKU 有意义
            product.has_hidden_role = False
            product.hidden_carton_ratio = None
    if has_hidden_role is not None:
        product.has_hidden_role = has_hidden_role and product.is_blind_box
        if not product.has_hidden_role:
            # 无隐藏款 → 配比不启用（保留配比会让 UI 与计算口径互相矛盾）
            product.hidden_carton_ratio = None
    # 最终归一（OCR M5）：只提交配比、两个开关都未提交时，配比可能落到
    # 「非盲盒 / 无隐藏款」的产品上——该状态下配比永远不生效，却会在以后
    # 有人打开开关时突然变成有效值，属于隐蔽脏数据，一律清掉。
    if not (product.is_blind_box and product.has_hidden_role):
        product.hidden_carton_ratio = None


async def update_product(db: AsyncSession, product_id: int, name: str | None,
                         barcode: str | None, image: str | None,
                         initial_stock: int | None,
                         price: float | None = None,
                         factory: str | None = None,
                         hidden_carton_ratio: int | None = None,
                         hidden_carton_ratio_provided: bool = False,
                         is_blind_box: bool | None = None,
                         has_hidden_role: bool | None = None,
                         customer_ids: list[int] | None = None) -> dict:
    """
    更新产品

    业务规则：
    - 名称唯一性检查（排除自身）
    - 初始库存变更时调整 current_stock 并记录 InventoryLog；负库存判定收口到统一入口
      assert_stock_available（策略开关见 ALLOW_NEGATIVE_STOCK），不再内联比较
    - customer_ids 为 None 时不动归属；传列表则整体替换（空列表 = 清空，回到所有客户可见）
    - hidden_carton_ratio 三态：hidden_carton_ratio_provided=False 不改动（旧客户端
      只改价格时绝不能把已配的配比静默清掉）；True 时按值写入（None = 清空停用）。
      端点用 ProductUpdate.model_fields_set 计算 provided。
    """
    product = await get_product_for_update(db, product_id)
    if not product:
        raise ValueError('产品不存在')

    await _apply_name_change(db, product, name, product_id)

    if barcode is not None:
        product.barcode = barcode
    if price is not None:
        # 列为 Numeric：用 Decimal 赋值，避免 float 二进制误差进价格
        product.price = Decimal(str(price))
    if image is not None:
        # 剥掉上传接口回传的限时签名 query：原样入库会让出站的 sign_upload_url
        # 走"已含 ?"的幂等分支不再重签 → 过期后图片 410 且无法自愈。
        product.image = strip_upload_signature(image)
    if factory is not None:
        product.factory = factory
    blind_box_before = _blind_box_triple(product)
    _apply_blind_box_fields(
        product,
        hidden_carton_ratio=hidden_carton_ratio,
        hidden_carton_ratio_provided=hidden_carton_ratio_provided,
        is_blind_box=is_blind_box,
        has_hidden_role=has_hidden_role,
    )

    if initial_stock is not None and initial_stock != product.initial_stock:
        stock_change = initial_stock - product.initial_stock
        # P1-2b（t26-F-02 修复）：负库存判定收口到统一入口，不再内联比较。
        # 缺省（策略关闭）时仍抛 ValueError 且文案逐字不变；ALLOW_NEGATIVE_STOCK 为真值时
        # 与统一入口同样放行，管理员路径不再被无条件硬拒。
        assert_stock_available(product.current_stock, stock_change,
                               message=f'初始库存调整将导致当前库存为负数（当前库存：{product.current_stock}，调整量：{stock_change:+d}）')
        product.initial_stock = initial_stock
        # 统一写入口（P1-20）：持锁 + version 递增 + 原子负库存守卫。
        # 原实现只改 current_stock 不 bump version，并发乐观锁写方会用旧基数
        # 覆盖本次调整（丢失更新），且 current_stock 与流水累计分叉。
        # 注意：ORM-enabled UPDATE 会先 autoflush 本事务已改的 name/barcode 等字段，
        # 名字唯一冲突可能在此提前抛出——与下方 flush 同样映射为 400 友好文案。
        try:
            updated = await apply_stock_delta_locked(db, product, stock_change)
        except IntegrityError as e:
            if 'product_name_key' in str(e.orig).lower() or 'uq_product_name' in str(e.orig).lower():
                raise ValueError(f'产品名称"{name or product.name}"已存在，每个产品名称必须是唯一的！') from e
            raise

        log = InventoryLog(
            product_id=product.id,
            change_type='初始库存调整',
            change_quantity=stock_change,
            related_id=str(product.id),
            note='初始库存调整',
            quantity_before=updated.current_stock - stock_change,
            quantity_after=updated.current_stock,
        )
        db.add(log)

    if customer_ids is not None:
        await _sync_product_customers(db, product_id, customer_ids)

    try:
        await db.flush()
    except IntegrityError as e:
        if 'product_name_key' in str(e.orig).lower() or 'uq_product_name' in str(e.orig).lower():
            raise ValueError(f'产品名称"{name or product.name}"已存在，每个产品名称必须是唯一的！') from e
        raise
    await db.refresh(product)
    await cache_mgr.invalidate(InvalidationStrategy.DOMAIN, CacheDomain.ORDER_AND_INVENTORY | CacheDomain.PRODUCT | CacheDomain.STOCKIN
        # M-14（2026-12-05 审计）：补 REPORT —— 产品改名后报表五个 tab 的「产品名称」
        # 列陈旧最多 30s（reports:* ttl=30；报表用 COALESCE(p.name, oi.product_name)
        # 显示产品名）。纯展示、TTL 短，但 PRODUCT 域的 pattern 里没有 reports:*。
        | CacheDomain.REPORT)
    _schedule_post_commit(db, _invalidate_product_list_cache)
    _schedule_post_commit(db, _invalidate_product_search_cache)
    _schedule_blind_box_resync_if_changed(db, product, product_id, blind_box_before)
    logger.info(f'产品编辑成功：{product.name}')
    return product.to_dict()


async def delete_product(db: AsyncSession, product_id: int) -> None:
    """
    删除产品

    业务规则：
    - 有关联单据（订单/入库/出库）时拒绝删除
    - 库存流水**保留**：删除前先把产品标识快照进流水行，删除后 product_id 由
      DB 置空（外键 SET NULL，迁移 073），变动历史不随产品消失（R1）

    错误代码：
    - PRODUCT_NOT_FOUND: 产品不存在
    - HAS_RELATED_ORDERS: 有关联订单
    - HAS_RELATED_STOCK_INS: 有关联备货记录
    - HAS_RELATED_STOCK_OUTS: 有关联出货记录
    """
    product = await db.get(Product, product_id)
    if not product:
        raise ProductNotFoundError(product_id)

    # 单次往返完成 3 类关联计数（多 SKU 订单需同时检查 Order.product_id 与 OrderItem.product_id）。
    # 软删订单**不**因 Order.product_id 而计入：真实删除路径（order/commands.py 的
    # _purge_order_related_rows）已清掉该订单的 order_item，软删订单不再持有对 product
    # 的外键引用，故不阻塞删除（否则「订单已全删」的产品永远删不掉）。
    # 但 order_item 仍引用本产品的订单必须计入 —— 那是 FK NO ACTION 的真实阻塞源，
    # 也兜住历史遗留未清理明细的软删订单。
    order_subq = select(func.count(Order.id)).where(
        or_(
            and_(Order.is_deleted.isnot(True), Order.product_id == product_id),
            Order.id.in_(select(OrderItem.order_id).where(OrderItem.product_id == product_id))
        )
    ).scalar_subquery()
    stockin_subq = select(func.count(StockIn.id)).where(StockIn.product_id == product_id).scalar_subquery()
    stockout_subq = select(func.count(StockOut.id)).where(StockOut.product_id == product_id).scalar_subquery()

    order_count, stockin_count, stockout_count = (await db.execute(
        select(order_subq, stockin_subq, stockout_subq)
    )).one()
    order_count = order_count or 0
    stockin_count = stockin_count or 0
    stockout_count = stockout_count or 0

    if order_count > 0:
        raise ProductHasRelatedOrdersError(product.name, order_count)
    if stockin_count > 0:
        raise ProductHasRelatedStockInsError(product.name, stockin_count)
    if stockout_count > 0:
        raise ProductHasRelatedStockOutsError(product.name, stockout_count)

    # R1：不再删除库存流水。外键已改 ON DELETE SET NULL，但 SET NULL 只保住行、
    # 保不住「这是哪个产品」——故删除前把产品标识快照进该产品名下的存量流水，
    # 使历史（含未接快照的旧写点）在删除后仍可读。
    # 逐列 coalesce：已有快照（写入时带出的真实值）优先，缺哪列补哪列。
    # 条码**只在此处快照**：产品存在时 JOIN 就能取到，写路径无需冗余它，
    # 少一次热路径上的属性依赖（写路径只带 name）。
    # 口径分工（审计 Z08-R5，改任一处必须同步另一处）：新增行的快照以存储层触发器
    # `fill_inventory_log_product_name`（pg_standalone_087）为权威；这里只兜存量 NULL
    # 行 —— 触发器 BEFORE INSERT 看不见删除前就存在的行。
    await db.execute(
        update(InventoryLog)
        .where(InventoryLog.product_id == product_id)
        .values(
            product_name=func.coalesce(InventoryLog.product_name, product.name),
            product_barcode=func.coalesce(InventoryLog.product_barcode, product.barcode),
        )
    )
    # D5（2026-12-04 审核）+ 对抗性评审 [Medium]：daily_production_record.product_id
    # 现在有 ON DELETE SET NULL。若不做快照，删产品会把产量记录的**产品归属永久抹掉**
    # （改造前至少留下悬空 id，可人工追回）。这里按上面 inventory_log 的同一修法，
    # 先把产品名/条码兜进记录行（coalesce 保证不覆盖已有值），再让 FK 置空 id。
    await db.execute(
        update(DailyProductionRecord)
        .where(DailyProductionRecord.product_id == product_id)
        .values(
            product_name=func.coalesce(DailyProductionRecord.product_name, product.name),
            barcode=func.coalesce(DailyProductionRecord.barcode, product.barcode),
        )
    )

    product_name = product.name
    try:
        await db.delete(product)
        await db.flush()
    except IntegrityError as e:
        # 计数未覆盖的表（采购计划明细、外发工序预设等）在此以 FK 违例暴露，
        # 统一转成业务错误，避免端点返回 500。
        logger.warning('删除产品被外键阻塞：product_id=%s err=%s', product_id, e.orig)
        raise ProductHasRelatedRecordsError(product_name) from e
    await cache_mgr.invalidate(InvalidationStrategy.DOMAIN, CacheDomain.ORDER_AND_INVENTORY | CacheDomain.PRODUCT | CacheDomain.STOCKIN
        # M-14（2026-12-05 审计）：补 REPORT —— 产品改名后报表五个 tab 的「产品名称」
        # 列陈旧最多 30s（reports:* ttl=30；报表用 COALESCE(p.name, oi.product_name)
        # 显示产品名）。纯展示、TTL 短，但 PRODUCT 域的 pattern 里没有 reports:*。
        | CacheDomain.REPORT)
    _schedule_post_commit(db, _invalidate_product_list_cache)
    _schedule_post_commit(db, _invalidate_product_search_cache)
    logger.info(f'产品删除成功：{product.name}')


async def get_product_by_id(db: AsyncSession, product_id: int) -> dict:
    """按 ID 获取单个产品详情。不存在时抛 ValueError（端点转 404）。"""
    product = await db.get(Product, product_id)
    if not product:
        raise ValueError('产品不存在')
    data = product.to_dict()
    data['customers'] = (await _load_customers_for_products(db, [product.id])).get(product.id, [])
    return data


async def search_products(db: AsyncSession, query: str, *, search_service=None) -> list[dict]:
    """搜索产品（按名称或条码模糊匹配，大小写不敏感）

    委托至 product_search_service 统一实现，保持原有返回格式。

    Args:
        search_service: 可注入的搜索服务实例（测试时可替换），
            默认 None 时使用模块级单例 product_search_service。
    """
    if search_service is None:
        from fastapi_app.services.product_search_service import product_search_service
        search_service = product_search_service
    return await search_service.search_async_with_cache(db, query, limit=20)


async def get_product_stock(db: AsyncSession, product_id: int) -> dict:
    """获取产品可用库存（当前 available_stock = current_stock，后续可扩展扣减已分配量）"""
    product = await db.get(Product, product_id)
    if not product:
        raise ValueError('产品不存在')

    return {
        'product_id': product.id,
        'name': product.name,
        'current_stock': product.current_stock,
        'available_stock': product.current_stock,
    }
