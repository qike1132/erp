"""暂存三表确认的真实并发竞争（2026-12-02 审计 H-1 的行为级回归）。

背景：`confirm_staging_orders` / `confirm_staging_stockins` / `confirm_staging_stockouts`
旧实现用普通 SELECT 读 PENDING 行，同一 session 的双击/重试/两路并发都能读到同一批行，
随后各自建正式记录 —— 订单重复、库存重复增减，且是**数据错误**（需人工对账）。

`fastapi_app/tests/services/test_staging_confirm_row_locks.py` 只钉 SQL 形状
（SELECT 是否带 FOR UPDATE/ORDER BY）；本文件用两条独立连接、独立事务做真实竞争：
把锁删掉这两条用例会读到同一批行、各自成功（confirmed 合计 2、正式记录 2 条）。

与 `tests/test_stock_real_concurrency.py` 同款手法：独立 sessionmaker +
`asyncio.gather`，最后在第三条连接上对账。
"""
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fastapi_app.core.exceptions import ConflictError, db_transaction
from fastapi_app.core.state_machine import StagingStatus
from fastapi_app.services import staging_service
from fastapi_app.shared_models import (
    DailyProductionRecord,
    Order,
    Product,
    StagingOrder,
    StagingStockIn,
    StagingStockOut,
    StockIn,
    StockOut,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture(autouse=True)
async def _numbering_factory_on_test_db():
    """单号分配走全局 session factory；独立并发连接前显式指向测试库。"""
    from fastapi_app.core.database import ensure_engine_for_current_loop

    await ensure_engine_for_current_loop()


async def _seed_product(db: AsyncSession, *, stock: int = 0) -> Product:
    tag = uuid4().hex[:10]
    product = Product(
        name=f'并发暂存产品-{tag}',
        barcode=f'STGRACE-{tag}',
        current_stock=stock,
        initial_stock=stock,
    )
    db.add(product)
    await db.flush()
    if stock:
        db.add(DailyProductionRecord(
            department='packaging',
            product_id=product.id,
            product_name=product.name,
            barcode=product.barcode or '',
            quantity=stock,
            production_date=date.today(),
        ))
        await db.flush()
    return product


async def _confirm_twice(factory, session_id: str, confirm) -> list[tuple[int, list[str]]]:
    """两条独立连接同时确认同一 session_id；异常按「确认失败」记 0。"""
    async def _run():
        async with factory() as session:
            try:
                async with db_transaction(session):
                    return await confirm(session, session_id)
            except (ValueError, ConflictError, SQLAlchemyError, OSError):
                await session.rollback()
                return 0, ['并发确认失败']

    return list(await asyncio.gather(_run(), _run()))


async def test_concurrent_confirm_staging_orders_creates_one_order(
    async_db_session, test_engine,
):
    """两路并发确认同一批暂存订单：只能建出一张正式订单。"""
    product = await _seed_product(async_db_session)
    customer = f'并发客户-{uuid4().hex[:8]}'
    session_id = f'race-order-{uuid4().hex[:8]}'
    async_db_session.add(StagingOrder(
        session_id=session_id,
        customer=customer,
        product_name=product.name,
        product_id=product.id,
        quantity=7,
        status=StagingStatus.PENDING,
        is_validated=True,
    ))
    await async_db_session.commit()

    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    results = await _confirm_twice(factory, session_id, staging_service.confirm_staging_orders)

    assert sum(confirmed for confirmed, _ in results) == 1, (
        f'两路并发只能确认一次，实际 {results}'
    )
    async with factory() as check:
        order_count = await check.scalar(
            select(func.count()).select_from(Order).where(Order.customer == customer)
        )
    assert order_count == 1, f'并发确认产生了 {order_count} 张订单（重复建单）'


async def test_concurrent_confirm_staging_stockins_increments_stock_once(
    async_db_session, test_engine,
):
    """两路并发确认同一批备货：库存只能加一次。"""
    product = await _seed_product(async_db_session)
    customer = f'并发客户-{uuid4().hex[:8]}'
    session_id = f'race-in-{uuid4().hex[:8]}'
    async_db_session.add(StagingStockIn(
        session_id=session_id,
        customer=customer,
        product_name=product.name,
        product_id=product.id,
        quantity=5,
        status=StagingStatus.PENDING,
        is_validated=True,
    ))
    await async_db_session.commit()

    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    results = await _confirm_twice(factory, session_id, staging_service.confirm_staging_stockins)

    assert sum(confirmed for confirmed, _ in results) == 1, (
        f'两路并发只能入库一次，实际 {results}'
    )
    async with factory() as check:
        stock_in_count = await check.scalar(
            select(func.count()).select_from(StockIn).where(StockIn.product_id == product.id)
        )
        current_stock = await check.scalar(
            select(Product.current_stock).where(Product.id == product.id)
        )
    assert stock_in_count == 1, f'并发确认产生了 {stock_in_count} 条入库记录（重复入库）'
    assert current_stock == 5, f'库存被重复累加：current_stock={current_stock}'


async def test_concurrent_confirm_staging_stockouts_writes_one_stockout(
    async_db_session, test_engine,
):
    """两路并发确认同一批出货：只能出一条出库记录，库存只减一次。"""
    product = await _seed_product(async_db_session, stock=100)
    customer = f'并发客户-{uuid4().hex[:8]}'
    async_db_session.add(Order(
        order_no=f'STGRACE-{uuid4().hex[:8]}'[:20],
        customer=customer,
        product_id=product.id,
        quantity=50,
        status='待备货',
        order_date=datetime.now(UTC),
    ))
    session_id = f'race-out-{uuid4().hex[:8]}'
    async_db_session.add(StagingStockOut(
        session_id=session_id,
        customer=customer,
        product_name=product.name,
        product_id=product.id,
        quantity=5,
        status=StagingStatus.PENDING,
        is_validated=True,
        stock_check_passed=True,
    ))
    await async_db_session.commit()

    factory = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    results = await _confirm_twice(factory, session_id, staging_service.confirm_staging_stockouts)

    assert sum(confirmed for confirmed, _ in results) == 1, (
        f'两路并发只能出货一次，实际 {results}'
    )
    async with factory() as check:
        stock_out_count = await check.scalar(
            select(func.count()).select_from(StockOut).where(StockOut.product_id == product.id)
        )
        current_stock = await check.scalar(
            select(Product.current_stock).where(Product.id == product.id)
        )
    assert stock_out_count == 1, f'并发确认产生了 {stock_out_count} 条出库记录（重复出库）'
    assert current_stock == 95, f'库存被重复扣减：current_stock={current_stock}'
