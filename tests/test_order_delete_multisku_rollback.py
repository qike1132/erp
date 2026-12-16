"""多 SKU 订单删除的库存回滚必须逐 SKU 归位（P0-1 回归，2026-10-18 审计）。

背景：旧直删实现把「整张订单全部 SKU 的净扣减量」一次性加回
``order.product_id``（首 SKU 兼容值）锁定的单行 Product 上，InventoryLog
也全记首 SKU——每删一张多 SKU 订单必然导致：首 SKU 库存虚增、其余 SKU
漏回滚、流水无法还原真实变动。本文件锁定**逐 SKU 回滚**语义：
按 ``stockout.product_id`` 分组，各自加回净扣减量并记各自流水。

五件套：
- 文件:行号：shared/order_stock_rollback.py::rollback_order_stock_by_sku
  （order/commands._delete_order_directly 调用）
- 根因：回滚目标取 order.product_id（首 SKU 兼容值），与多 SKU 出库行的
  真实 product 归属（StockOut.product_id 非空 FK）不一致
- 触发：删除任一含 OrderItem 明细 + 多 SKU 抵扣出库的订单
- 复现：2 SKU 各抵扣 10 → 删除订单 → 旧实现首 SKU +20、次 SKU +0
- 修法：按 stockout.product_id 分组逐行回滚，InventoryLog 逐产品记录
"""
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from fastapi_app.services.order.commands import delete_order, delete_order_item
from fastapi_app.shared.order_stock_rollback import rollback_order_stock_by_sku
from fastapi_app.shared_models import (
    InventoryLog,
    Order,
    OrderItem,
    Product,
    StockIn,
    StockOut,
)

pytestmark = pytest.mark.integration

_ORDER_PREFIX = 'MSRB-O-'
_BARCODE_A = 'MSRB-PA'
_BARCODE_B = 'MSRB-PB'
_QUANTITY = 10


def _make_products(session):
    """两个产品（多 SKU 订单的 SKU-A / SKU-B），库存各 100。"""
    pa = Product(name='MSRB 产品A', barcode=_BARCODE_A, current_stock=100, initial_stock=100)
    pb = Product(name='MSRB 产品B', barcode=_BARCODE_B, current_stock=100, initial_stock=100)
    session.add_all([pa, pb])
    return pa, pb


async def _make_multi_sku_order(session, pa, pb, order_no, customer):
    """一张双 SKU 订单：order.product_id 兼容值取首 SKU；出库行各挂各的产品。

    H-03（2026-12-15 审计）：只有 `stockin_id` 非空的出库行才是「备货抵扣」，
    删单才按「抵扣回滚」把净量加回库存；独立出货（stockin_id IS NULL）既不计回滚，
    且整单删除会被拒。本夹具测的是抵扣回滚路径，故必须挂上 StockIn。
    """
    order = Order(
        order_no=order_no, customer=customer, order_date=datetime.now(UTC),
        product_id=pa.id, quantity=_QUANTITY * 2, status='部分备货',
    )
    si_a = StockIn(stockin_no=f'{order_no}-SI-A', customer=customer,
                   product_id=pa.id, quantity=_QUANTITY)
    si_b = StockIn(stockin_no=f'{order_no}-SI-B', customer=customer,
                   product_id=pb.id, quantity=_QUANTITY)
    session.add(order)
    await session.flush()
    session.add_all([si_a, si_b])
    await session.flush()
    session.add_all([
        OrderItem(order_id=order.id, product_id=pa.id, quantity=_QUANTITY),
        OrderItem(order_id=order.id, product_id=pb.id, quantity=_QUANTITY),
        StockOut(stockout_no=f'{order_no}-A', product_id=pa.id, order_id=order.id,
                 customer=customer, quantity=_QUANTITY, stockout_date=datetime.now(UTC),
                 stockin_id=si_a.id),
        StockOut(stockout_no=f'{order_no}-B', product_id=pb.id, order_id=order.id,
                 customer=customer, quantity=_QUANTITY, stockout_date=datetime.now(UTC),
                 stockin_id=si_b.id),
    ])
    return order


@pytest_asyncio.fixture
async def msrb_cleanup(async_db_session):
    """清掉本文件造的行（共享测试库只在会话开始整库重置）。

    删产品前先清其 InventoryLog（裸删，不走 service）——否则外键
    ON DELETE SET NULL 会留下无主孤儿流水污染后续用例。
    """
    yield
    order_ids = select(Order.id).where(Order.order_no.like(f'{_ORDER_PREFIX}%'))
    await async_db_session.execute(
        delete(StockOut).where(StockOut.order_id.in_(order_ids)))
    await async_db_session.execute(
        delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
    await async_db_session.execute(
        delete(Order).where(Order.id.in_(order_ids)))
    await async_db_session.execute(
        delete(StockIn).where(StockIn.stockin_no.like(f'{_ORDER_PREFIX}%')))
    product_ids = select(Product.id).where(
        Product.barcode.in_([_BARCODE_A, _BARCODE_B]))
    await async_db_session.execute(
        delete(InventoryLog).where(InventoryLog.product_id.in_(product_ids)))
    await async_db_session.execute(
        delete(Product).where(Product.barcode.in_([_BARCODE_A, _BARCODE_B])))
    await async_db_session.commit()


async def _assert_per_sku_rollback(session, order_no, pa, pb):
    """断言逐 SKU 回滚：两个产品各 +10，流水各记自己的 product_id。"""
    await session.refresh(pa)
    await session.refresh(pb)
    assert pa.current_stock == 100 + _QUANTITY, (
        f'SKU-A 库存应 +{_QUANTITY}（原 100），实际 {pa.current_stock}——'
        '多 SKU 订单删除不得把全部净扣减量回滚到首 SKU')
    assert pb.current_stock == 100 + _QUANTITY, (
        f'SKU-B 库存应 +{_QUANTITY}（原 100），实际 {pb.current_stock}——'
        '次 SKU 的净扣减量不得在删除时丢失')

    for product, name in ((pa, 'SKU-A'), (pb, 'SKU-B')):
        log_rows = (await session.execute(
            select(InventoryLog.change_quantity).where(
                InventoryLog.product_id == product.id,
                InventoryLog.change_type == '抵扣回滚',
                InventoryLog.related_id == order_no,
            ))).scalars().all()
        assert sum(log_rows) == _QUANTITY, (
            f'{name} 的抵扣回滚流水应记净 {_QUANTITY} 件，实际 {log_rows}——'
            '流水 product_id 必须与被回滚的 SKU 一致，否则账实无法还原')


async def _order_summary_rows(session, order_no, change_type):
    """取本订单某 change_type 的汇总流水 change_quantity 列表。"""
    return (await session.execute(
        select(InventoryLog.change_quantity).where(
            InventoryLog.change_type == change_type,
            InventoryLog.related_id == order_no,
        ))).scalars().all()


async def _assert_single_summary(session, order_no, expected_total):
    """断言订单级汇总：恰好一条「订单删除」汇总且值=实际回滚量（直删路径）。"""
    rows = await _order_summary_rows(session, order_no, '订单删除')
    assert rows == [expected_total], (
        f'直删应恰写一条「订单删除」汇总（值 {expected_total}），实际 {rows}——'
        '多写或漏写都会让按 product 聚合 change_quantity 的对账口径失真')


class TestDirectDeleteMultiSkuRollback:
    """直删路径（超管 delete_order → _delete_order_directly）。"""

    async def test_direct_delete_rolls_back_each_sku(
        self, async_db_session, admin_user, test_customer, msrb_cleanup,
    ):
        pa, pb = _make_products(async_db_session)
        await async_db_session.flush()
        order = await _make_multi_sku_order(
            async_db_session, pa, pb, f'{_ORDER_PREFIX}001', test_customer.name)
        await async_db_session.flush()

        await delete_order(async_db_session, order.id, admin_user)
        await async_db_session.flush()

        assert order.is_deleted is True, '订单应被软删除'
        await _assert_per_sku_rollback(
            async_db_session, f'{_ORDER_PREFIX}001', pa, pb)
        # 直删汇总：恰一条「订单删除」，值=实际回滚量
        await _assert_single_summary(
            async_db_session, f'{_ORDER_PREFIX}001', _QUANTITY * 2)


class TestDeleteOrderWithIndependentShipment:
    """H-03（2026-12-15 审计）：独立出货（stockin_id IS NULL）不得被当「抵扣回滚」。"""

    async def test_independent_shipment_blocks_order_delete(
        self, async_db_session, admin_user, test_customer, msrb_cleanup,
    ):
        pa, _pb = _make_products(async_db_session)
        await async_db_session.flush()
        order_no = f'{_ORDER_PREFIX}002'
        order = Order(
            order_no=order_no, customer=test_customer.name, order_date=datetime.now(UTC),
            product_id=pa.id, quantity=_QUANTITY, status='已出货',
        )
        async_db_session.add(order)
        await async_db_session.flush()
        async_db_session.add_all([
            OrderItem(order_id=order.id, product_id=pa.id, quantity=_QUANTITY),
            StockOut(stockout_no=f'{order_no}-X', product_id=pa.id, order_id=order.id,
                     customer=test_customer.name, quantity=_QUANTITY,
                     stockout_date=datetime.now(UTC)),
        ])
        await async_db_session.flush()

        with pytest.raises(ValueError, match='出货记录'):
            await delete_order(async_db_session, order.id, admin_user)

        await async_db_session.refresh(pa)
        assert pa.current_stock == 100, '被拒的删除不得把独立出货量加回库存'
        is_deleted = (await async_db_session.execute(
            select(Order.is_deleted).where(Order.id == order.id))).scalar_one()
        assert not is_deleted, '被拒的删除不得软删订单'
        stockouts = (await async_db_session.execute(
            select(StockOut).where(StockOut.order_id == order.id))).scalars().all()
        assert len(stockouts) == 1, '被拒的删除不得物理删除出货流水'

    async def test_rollback_ignores_independent_shipment_rows(self):
        """即使绕过入口守卫，回滚函数也不得把独立出货行计为「抵扣回滚」。"""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        order = SimpleNamespace(order_no='ORDER-X', product_id=None)
        independent = SimpleNamespace(
            product_id=1, quantity=10, returned_quantity=0, stockin_id=None,
        )
        db = MagicMock()

        total = await rollback_order_stock_by_sku(db, order, [independent])

        assert total == 0
        db.add.assert_not_called()

    async def test_non_last_item_with_independent_shipment_is_rejected(
        self, async_db_session, admin_user, test_customer, msrb_cleanup,
    ):
        """H-03 复审：非末项删明细也必须拦已独立出货的 SKU（未走整单删除入口）。"""
        pa, pb = _make_products(async_db_session)
        await async_db_session.flush()
        order_no = f'{_ORDER_PREFIX}003'
        order = Order(
            order_no=order_no, customer=test_customer.name, order_date=datetime.now(UTC),
            product_id=pa.id, quantity=_QUANTITY * 2, status='部分出货',
        )
        async_db_session.add(order)
        await async_db_session.flush()
        item_a = OrderItem(order_id=order.id, product_id=pa.id, quantity=_QUANTITY)
        item_b = OrderItem(order_id=order.id, product_id=pb.id, quantity=_QUANTITY)
        async_db_session.add_all([
            item_a,
            item_b,
            StockOut(stockout_no=f'{order_no}-X', product_id=pa.id, order_id=order.id,
                     customer=test_customer.name, quantity=4,
                     stockout_date=datetime.now(UTC)),
        ])
        await async_db_session.flush()

        with pytest.raises(ValueError, match='出货记录'):
            await delete_order_item(async_db_session, item_a.id, admin_user)

        items = (await async_db_session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id))).scalars().all()
        assert len(items) == 2, '被拒的明细删除不得删掉 OrderItem'
        stockouts = (await async_db_session.execute(
            select(StockOut).where(StockOut.order_id == order.id))).scalars().all()
        assert len(stockouts) == 1, '被拒的明细删除不得动物流/出货流水'
        await async_db_session.refresh(pa)
        assert pa.current_stock == 100, '被拒的明细删除不得动库存'

    async def test_mixed_deduction_and_shipment_rolls_back_only_deduction(
        self, async_db_session, test_customer, msrb_cleanup,
    ):
        """回滚函数收到混合行：只按抵扣行（stockin_id 非空）加回库存与写流水。"""
        pa, pb = _make_products(async_db_session)
        await async_db_session.flush()
        order_no = f'{_ORDER_PREFIX}004'
        order = Order(
            order_no=order_no, customer=test_customer.name, order_date=datetime.now(UTC),
            product_id=pa.id, quantity=_QUANTITY * 2, status='部分备货',
        )
        si_a = StockIn(stockin_no=f'{order_no}-SI-A', customer=test_customer.name,
                       product_id=pa.id, quantity=_QUANTITY)
        async_db_session.add(order)
        await async_db_session.flush()
        async_db_session.add(si_a)
        await async_db_session.flush()
        async_db_session.add_all([
            StockOut(stockout_no=f'{order_no}-A', product_id=pa.id, order_id=order.id,
                     customer=test_customer.name, quantity=_QUANTITY,
                     stockout_date=datetime.now(UTC), stockin_id=si_a.id),
            StockOut(stockout_no=f'{order_no}-B', product_id=pb.id, order_id=order.id,
                     customer=test_customer.name, quantity=6,
                     stockout_date=datetime.now(UTC)),
        ])
        await async_db_session.flush()
        stockouts = (await async_db_session.execute(
            select(StockOut).where(StockOut.order_id == order.id))).scalars().all()

        total = await rollback_order_stock_by_sku(async_db_session, order, list(stockouts))
        await async_db_session.flush()

        assert total == _QUANTITY
        await async_db_session.refresh(pa)
        await async_db_session.refresh(pb)
        assert pa.current_stock == 100 + _QUANTITY, '抵扣行应回滚 +10'
        assert pb.current_stock == 100, '独立出货行不得被加回库存'
        pb_logs = (await async_db_session.execute(
            select(InventoryLog).where(InventoryLog.product_id == pb.id))).scalars().all()
        assert pb_logs == [], '独立出货行不得写抵扣回滚流水'
