"""生产即入库 - 库存联动测试（2026-10-06 用户裁决）

覆盖 daily_production_service._apply_production_stock 在三条写路径上的行为：
- 创建：product 匹配 → current_stock 增加 + InventoryLog('生产入库')
- 创建：product_id 为空 → 不产生任何库存变化（与 /stock 口径一致）
- 更新：同产品差额调整；换产品旧退新进
- 删除：current_stock 回退；库存不足按全仓负库存政策拦截
"""
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fastapi_app.core.exceptions import run_post_commit_callbacks
from fastapi_app.services.daily_production_service import (
    _resolve_customer_name,
    create_record,
    delete_record,
    update_record,
)


@pytest.fixture(autouse=True)
def _stub_product_existence_check():
    """本文件测的是「生产记录 ↔ 库存联动」，不是 product_id 存在性校验。

    D5（2026-12-04 审核）给 create_record / update_record 加了
    `assert_product_exists`，它会额外发一次 `SELECT product.id`；而本文件用
    AsyncMock 固定了 `db.execute` 的返回值（用于模拟 get_record/取产品等），
    多出来的这次查询会拿到同一个假结果 → 被误判为「产品不存在」。

    该校验自身的行为由 `test_dpr_product_fk_guard.py` 覆盖（含 DB 级外键），
    这里显式 stub 掉，避免用「改假数据迁就实现」的方式掩盖真实行为。
    """
    with patch(
        'fastapi_app.services.daily_production_service.assert_product_exists',
        new_callable=AsyncMock,
    ):
        yield


def _record(rid=7, department='filling', product_id=11, quantity=100):
    record = MagicMock()
    record.id = rid
    record.department = department
    record.product_id = product_id
    record.product_name = '网易 鲨鱼'
    record.barcode = 'BC11'
    record.quantity = quantity
    record.unit_price = 7
    record.production_date = date(2026, 10, 6)
    record.created_by = '张三'
    record.remark = None
    return record


def _product(pid=11, current_stock=0):
    product = MagicMock()
    product.id = pid
    product.name = '网易 鲨鱼'
    product.current_stock = current_stock
    return product


def _db_with_record(record):
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = record
    db.execute = AsyncMock(return_value=result)
    # 库存联动会登记 post-commit 缓存失效（schedule_post_commit_invalidation 走
    # session.info.setdefault）——裸 AsyncMock 的 .info 不是 dict，会拿到协程。
    db.info = {}
    return db


@pytest.mark.asyncio
async def test_create_increases_stock_and_writes_log():
    db = _db_with_record(None)
    product = _product(current_stock=0)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product):
        await create_record(
            db, department='filling', product_id=11, product_name='网易 鲨鱼',
            barcode='BC11', unit_price=7, quantity=8888,
            production_date_str='2026-10-06', created_by='张三',
        )
    assert product.current_stock == 8888
    log = db.add.call_args_list[-1].args[0]
    assert log.change_type == '生产入库'
    assert log.change_quantity == 8888
    assert log.related_id is not None


@pytest.mark.asyncio
async def test_create_without_product_id_skips_stock():
    db = _db_with_record(None)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock) as mock_get:
        record = await create_record(
            db, department='filling', product_id=None, product_name='未匹配产品',
            barcode='', unit_price=7, quantity=100,
            production_date_str='2026-10-06', created_by='张三',
        )
    mock_get.assert_not_awaited()
    stock_adds = [c for c in db.add.call_args_list if isinstance(c.args[0], MagicMock) and hasattr(c.args[0], 'current_stock')]
    assert not stock_adds  # 无产品可加
    assert record.quantity == 100


@pytest.mark.asyncio
async def test_create_record_with_customer_sets_snapshot():
    db = _db_with_record(None)
    with patch(
        'fastapi_app.services.daily_production_service._resolve_customer_name',
        new_callable=AsyncMock,
        return_value='客户A',
    ):
        record = await create_record(
            db, department='filling', product_id=None, product_name='带客户产品',
            customer_id=5, barcode='', unit_price=7, quantity=100,
            production_date_str='2026-10-06', created_by='张三',
        )

    assert record.customer_id == 5
    assert record.customer_name == '客户A'


@pytest.mark.asyncio
async def test_resolve_customer_name_rejects_missing_or_disabled():
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=result)

    with pytest.raises(ValueError, match='客户不存在或已停用'):
        await _resolve_customer_name(db, 999)


@pytest.mark.asyncio
async def test_update_record_customer_change_sets_snapshot():
    record = _record(quantity=100)
    db = _db_with_record(record)
    with patch(
        'fastapi_app.services.daily_production_service._resolve_customer_name',
        new_callable=AsyncMock,
        return_value='客户B',
    ):
        await update_record(db, 7, customer_id=6, created_by='张三')

    assert record.customer_id == 6
    assert record.customer_name == '客户B'


@pytest.mark.asyncio
async def test_update_same_product_applies_delta():
    record = _record(quantity=100)
    product = _product(current_stock=100)
    db = _db_with_record(record)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product):
        await update_record(db, 7, quantity=80, created_by='张三')
    assert product.current_stock == 80  # 100 - 20
    log = db.add.call_args_list[-1].args[0]
    assert log.change_quantity == -20
    assert log.change_type == '生产入库冲销'


@pytest.mark.asyncio
async def test_update_product_change_rolls_back_old_applies_new():
    record = _record(product_id=11, quantity=100)
    old_product = _product(pid=11, current_stock=100)
    new_product = _product(pid=12, current_stock=0)
    db = _db_with_record(record)

    async def _get_product(db_, pid):
        return old_product if pid == 11 else new_product

    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               side_effect=_get_product):
        await update_record(db, 7, product_id=12, quantity=60, created_by='张三')
    assert old_product.current_stock == 0    # 回退 100
    assert new_product.current_stock == 60   # 全额入账


@pytest.mark.asyncio
async def test_delete_decreases_stock():
    record = _record(quantity=100)
    product = _product(current_stock=100)
    db = _db_with_record(record)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product):
        await delete_record(db, 7, operator='李四')
    assert product.current_stock == 0
    db.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_blocked_when_stock_already_shipped():
    """已出库消耗掉的数量不允许通过删生产记录洗成负库存（全仓负库存政策）"""
    record = _record(quantity=100)
    product = _product(current_stock=30)  # 已出货 70
    db = _db_with_record(record)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product):
        with pytest.raises(Exception, match='库存为负数'):
            await delete_record(db, 7, operator='李四')
    db.delete.assert_not_awaited()
    assert product.current_stock == 30  # 未被扣减


@pytest.mark.asyncio
async def test_create_publishes_stock_changed_event():
    """生产即入库必须发库存变更事件——/stock 库存列（结余）靠 WS 推送实时刷新。"""
    db = _db_with_record(None)
    product = _product(current_stock=0)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product), \
         patch('fastapi_app.services.stock_service.publish_stock_event',
               new_callable=AsyncMock) as mock_pub:
        await create_record(
            db, department='packaging', product_id=11, product_name='网易 鲨鱼',
            barcode='BC11', unit_price=7, quantity=8888,
            production_date_str='2026-10-06', created_by='张三',
        )
    # 事件必须等提交后才发：服务体内不得发布
    mock_pub.assert_not_awaited()
    await run_post_commit_callbacks(db)
    mock_pub.assert_awaited()
    event_type, payload = mock_pub.call_args.args
    assert event_type == 'stock_changed'
    assert payload['product_id'] == 11
    assert payload['quantity'] == 8888
    assert payload['current_stock'] == 8888


@pytest.mark.asyncio
async def test_delete_publishes_stock_changed_event():
    """删除生产记录（回退库存）同样要发事件，否则前端看到的是陈旧结余。"""
    record = _record(quantity=100)
    product = _product(current_stock=100)
    db = _db_with_record(record)
    with patch('fastapi_app.services.daily_production_service.get_product_for_update',
               new_callable=AsyncMock, return_value=product), \
         patch('fastapi_app.services.stock_service.publish_stock_event',
               new_callable=AsyncMock) as mock_pub:
        await delete_record(db, 7, operator='李四')
    # 事件必须等提交后才发：服务体内不得发布
    mock_pub.assert_not_awaited()
    await run_post_commit_callbacks(db)
    mock_pub.assert_awaited()
    event_type, payload = mock_pub.call_args.args
    assert event_type == 'stock_changed'
    assert payload['quantity'] == -100
