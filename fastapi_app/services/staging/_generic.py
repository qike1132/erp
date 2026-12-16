"""暂存区通用导入/更新骨架与辅助

从 staging_service.py 按实体拆出,行为与原实现完全一致。
"""
import asyncio
import contextlib
import inspect
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.cache import cache_result
from fastapi_app.core.exceptions import NotFoundError
from fastapi_app.services.batch_import_parser import (  # noqa: F401
    _parse_deduct_flag,
)
from fastapi_app.services.batch_service import (
    parse_excel_file_async,
    read_excel_sheets_async,
)
from fastapi_app.shared.dict_field_guard import optional_int, optional_text
from fastapi_app.shared_models import Product

logger = logging.getLogger(__name__)


async def _find_product_by_name_or_barcode(db: AsyncSession, name_or_barcode: str):
    result = await db.execute(
        select(Product).where(
            (Product.name == name_or_barcode) | (Product.barcode == name_or_barcode)
        )
    )
    return result.scalar_one_or_none()

@cache_result(key_prefix='products:staging_map', ttl=300, local_ttl=60, key_builder=lambda **kwargs: 'v1')
async def _cached_product_id_map(db: AsyncSession) -> dict:
    """产品名称/条码 → id 映射（纯数据，可序列化）。

    产品变更低频（变更时经 CacheDomain.PRODUCT 的 products:* 模式失效），
    避免每次 Excel 导入全表加载 Product。缓存返回 dict[str, int]。
    """
    result = await db.execute(select(Product.id, Product.name, Product.barcode))
    id_map: dict[str, int] = {}
    for pid, name, barcode in result.all():
        if name:
            id_map.setdefault(name.lower().strip(), pid)
        if barcode:
            id_map.setdefault(barcode, pid)
    return id_map

async def _build_product_map(db: AsyncSession) -> dict[str, Product]:
    """构建 name/barcode → Product 对象映射（数据来自缓存的产品 id 映射）。

    仅当 Excel 中存在缓存中未命中的产品时回退全表查询，避免常见场景的全表加载。
    """
    id_map = await _cached_product_id_map(db)
    ids = set(id_map.values())
    products = {}
    if ids:
        result = await db.execute(select(Product).where(Product.id.in_(ids)))
        products = {p.id: p for p in result.scalars().all()}
    product_map: dict[str, Product] = {name: products[pid] for name, pid in id_map.items() if pid in products}
    return product_map

async def _validate_and_map_product(
    product_map: dict[str, Product], product_name: str
) -> tuple[bool, str, int | None, Product | None]:
    product = product_map.get(product_name.lower().strip())
    product = product or product_map.get(product_name)
    if product:
        return True, '', product.id, product
    return False, f'产品"{product_name}"不存在', None, None

def _format_import_result(imported: int, entity_label: str, errors: list[str]) -> str:
    result_msg = f'成功导入 {imported} 个{entity_label}到暂存区'
    if errors:
        total_err = len(errors)
        result_msg += f'。共{total_err}个错误: {"; ".join(errors[:5])}'
        if total_err > 5:
            result_msg += f'...（仅显示前5条，共{total_err}条）'
    return result_msg

async def _generic_import_staging_from_excel(
    db: AsyncSession,
    file_content: bytes,
    session_id: str,
    staging_model: type,
    clear_func: Callable,
    sheet_keyword: str,
    entity_label: str,
    build_entity: Callable[[dict[str, Any], str, int | None, int, bool, str, str, Product | None], object],
    column_names: dict[str, str],
    required_fields: list[str],
    extra_row_validations: Callable[[dict[str, Any], int], Awaitable[list[str]]] | None = None,
) -> tuple[int, str, list[str]]:
    # P1（2026-10-24）：清空必须放在「目标 Sheet 解析成功之后」。
    # 原先一进函数就 clear_func + flush，而读取/解析失败只 return 不抛异常，
    # 调用方的 db_transaction 照常提交 → 用户误传一个缺 Sheet 的文件就把上一次
    # 已导入（含手工修正）的暂存行全部删掉并提交，属用户数据丢失。
    temp_path = None
    try:
        temp_fd, temp_path = tempfile.mkstemp(suffix='.xlsx')
        await asyncio.to_thread(os.write, temp_fd, file_content)
        os.close(temp_fd)

        success, sheets, err = await read_excel_sheets_async(temp_path)
        if not success:
            return 0, f'Excel读取失败: {err}', []

        target_sheet = next((s for s in sheets if sheet_keyword in s), None)
        if not target_sheet:
            return 0, f'没有找到"{sheet_keyword}"Sheet', []

        success, data_list, err = await parse_excel_file_async(temp_path, target_sheet)
        if not success:
            return 0, f'数据解析失败: {err}', []

        # 解析成功后才清空旧暂存：失败路径不再破坏上一次导入结果。
        await clear_func(db, session_id)

        product_map = await _build_product_map(db)
        imported = 0
        errors: list[str] = []

        for idx, row_data in enumerate(data_list, start=2):
            try:
                if extra_row_validations:
                    # 校验器是 async 的（见 staging/stockin.py 的 _validate_stockin_customer），未 await 会把协程当列表 extend
                    extra_errs = await extra_row_validations(row_data, idx)
                    if extra_errs:
                        errors.extend(extra_errs)
                        continue

                # H-02（2026-12-15 审计）：必须把 `column_names` 声明的**全部列**
                # 都映射进 field_values，而不只是 required_fields。各实体 builder
                # 还要读非必填列（订单：抵扣备货/备注；备货：时间/备注；出货：客户
                # 名称/时间/备注）——只拷必填列会让它们被静默丢弃（出货导入
                # customer 恒空，确认时整批报「必须选择客户」）。
                field_values: dict[str, Any] = {
                    field_name: row_data.get(header)
                    for field_name, header in column_names.items()
                }
                missing = []
                for req_field in required_fields:
                    if req_field not in field_values:
                        field_values[req_field] = row_data.get(
                            column_names.get(req_field, req_field),
                        )
                    if not field_values.get(req_field):
                        missing.append(req_field)

                if missing:
                    errors.append(f'第{idx}行缺少必填字段（{"/".join(missing)}）')
                    continue

                product_name = str(field_values.get('product_name', '')).strip()
                is_validated, validation_error, product_id, product = await _validate_and_map_product(
                    product_map, product_name
                )

                qty = 0
                with contextlib.suppress(ValueError, TypeError):
                    qty = int(field_values.get('quantity', 0))

                entity = build_entity(
                    field_values, session_id, product_id, qty,
                    is_validated, validation_error, product_name, product,
                )
                db.add(entity)
                imported += 1

            except (ValueError, TypeError, OSError) as e:
                errors.append(f'第{idx}行处理失败: {e!s}')
                continue

        await db.flush()
        return imported, _format_import_result(imported, entity_label, errors), errors

    except (ValueError, TypeError, OSError) as e:
        logger.error('%s导入失败: %s', entity_label, str(e), exc_info=True)
        return 0, '导入失败，请稍后重试', []
    finally:
        if temp_path and os.path.exists(temp_path):
            with contextlib.suppress(OSError):
                os.unlink(temp_path)

async def _generic_update_staging_entity(
    db: AsyncSession,
    entity_id: int,
    data: dict,
    model_class: type[Any],
    entity_label: str,
    extra_updates: Callable[[Any, dict, AsyncSession], Any | Awaitable[Any]] | None = None,
    session_scope: str | None = None,
) -> dict:
    """通用暂存实体更新。

    ``session_scope`` 非空时（形如 ``u<user_id>:``）要求该行的 ``session_id`` 属于它，
    否则视同不存在。暂存表的 list/clear/confirm 一直用 ``u<user_id>:<session_id>`` 做隔离，
    唯独按 ID 的更新/删除没有 —— 而主键是自增整数、可枚举，于是能改删**他人**未确认的暂存行
    （横向越权）。这里补齐同一口径；用 like 前缀而非等值，因为更新/删除不接收 session_id 参数。
    """
    conditions = [model_class.id == entity_id]
    if session_scope:
        conditions.append(model_class.session_id.like(f'{session_scope}%'))
    result = await db.execute(select(model_class).where(*conditions))
    entity = result.scalar_one_or_none()
    if not entity:
        raise NotFoundError(f'{entity_label} {entity_id} 不存在')

    # B7（2026-12-04 审核）：服务层不信调用方 —— 逐字段做类型/长度校验。
    # 此前是 `entity.x = data['x']` 直赋：超长 → 落库时 500（而非 400），
    # `int(data['quantity'])` 会把 12.9 静默截成 12。校验失败抛 ValueError，
    # 端点的 db_transaction 统一转 400。
    # M-23（2026-12-05 审计）：`customer` / `product_name` 在**订单/备货**暂存上是
    # nullable=False 列，本就**不能**清空 —— 原来把「键存在但值为空」当「不修改」，
    # 用户删空后提交会静默 200、字段还是旧值（以为改成功了）。改用 reject_blank：
    # 键缺省仍「不修改」，键存在但为空则 400。
    #
    # C-1（OCR 评审，2026-12-06）：**`StagingStockOut.customer` 是 `nullable=True`**
    # （`shared_models/staging_stock_out.py:31`），与另两个实体不同。对它用
    # reject_blank 会把「合法的清空意图」硬拒成 400 —— 而该列的清空在业务上**已被
    # 下游明确允许**：`staging/stockout.py:214` 的
    # `if not staging.customer: raise ValueError('...必须选择客户，需要有订单支持')`
    # 是在 **confirm 环节**报可行动的业务错误，不是「不允许存在」的状态。
    # 故 reject_blank 按 `model_class` 的实际可空性决定，不写死 True。
    #
    # 读可空性用 `__table__.columns`（SQLAlchemy 模型都有）；测试桩（裸类）没有
    # `__table__` 时**按可空处理**（不硬拒）—— 保守方向是「不改变既有行为」，
    # 且 `test_dict_field_guard.py` 的 `_EntityModel` 桩不关心这条。
    _customer_col = None
    _table = getattr(model_class, '__table__', None)
    if _table is not None:
        _customer_col = _table.columns.get('customer')
    _customer_not_nullable = bool(_customer_col is not None and not _customer_col.nullable)
    customer = optional_text(data, 'customer', max_length=100,
                             reject_blank=_customer_not_nullable, field_label='客户')
    if customer is not None:
        entity.customer = customer
    # product_name 三个实体都是 nullable=False，无条件 reject_blank
    product_name = optional_text(data, 'product_name', max_length=200,
                                reject_blank=True, field_label='产品名称')
    if product_name is not None:
        entity.product_name = product_name
        product = await _find_product_by_name_or_barcode(db, product_name)
        if product:
            entity.is_validated = True
            entity.product_id = product.id
            entity.validation_error = ''
        else:
            entity.is_validated = False
            entity.product_id = None
            entity.validation_error = f'产品"{product_name}"不存在'
    # C-4（OCR 评审，2026-12-06）：`reject_none=True` —— 键存在但值为 None 时报错。
    # 原来 `optional_int` 返 None（不修改）而 `_order_extra_updates` 的守卫抛 400，
    # 同一输入两个相反结论，靠调用顺序侥幸正确。统一到这一处。
    quantity = optional_int(data, 'quantity', minimum=1, maximum=9_999_999,
                            reject_none=True, field_label='数量')
    if quantity is not None:
        entity.quantity = quantity
    if extra_updates:
        # 允许同步/异步两种实现：出货暂存的库存预检需要查产品当前库存
        updates_result = extra_updates(entity, data, db)
        if inspect.isawaitable(updates_result):
            await updates_result

    await db.flush()
    await db.refresh(entity)
    return entity.to_dict()
