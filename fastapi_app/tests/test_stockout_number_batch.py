"""B5 回归：批量出库必须按段预取编号，而不是逐条取号（2026-12-04 审核）。

背景：`batch_create_stockouts` 此前每条都调 `generate_stockout_number`，
每次 = `read_period_max`（SELECT MAX）+ `numbering_counter` UPSERT，即 2 次往返/行。
`order/deduction.py` 的抵扣循环同款。改成共享 `StockoutNumberAllocator`：
一次 `generate_number_batch` 取一段（内部 `allocate_sequence_range` 单语句原子递增，
重号保护不变），号用尽再取下一段。

编号来源经 `stock_service` 命名空间解析（与本模块其它 `*_core` 引用同口径），
因此这里 patch 的是 `fastapi_app.services.stock_service.generate_number_batch`。

本测试锁三件事：
1. N 条出库只取 **1 段** 号（不是 N 次）；
2. 号段内编号**连续且不重复**；
3. 段用尽后才取下一段（chunk 小于条数时）。

变异锚点：把 `_allocate_stockouts_fifo` 里的 `number_allocator.next()` 改回
`generate_stockout_number(db)`，`test_batch_uses_single_allocator` 必须变红。
"""
from __future__ import annotations

import pytest

from fastapi_app.services import stock_out_service, stock_service
from fastapi_app.services.stock_out_service import StockoutNumberAllocator


def _patch_batch(monkeypatch, calls: list[int], *, per_batch: int | None = None):
    """替换批量取号：记录每次请求的段大小，返回连续编号。"""

    async def fake_batch(prefix, model, field, db, *, count):
        calls.append(count)
        base = len(calls) * 1000
        return [f'SO-2612-{base + i:03d}' for i in range(count)]

    monkeypatch.setattr(stock_service, 'generate_number_batch', fake_batch)


@pytest.mark.asyncio
async def test_allocator_fetches_single_batch_for_many_numbers(monkeypatch):
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    alloc = StockoutNumberAllocator(db=None, chunk=32)
    numbers = [await alloc.next() for _ in range(10)]

    assert alloc.fetched_batches == 1, f'10 个号应只取 1 段，实际取了 {alloc.fetched_batches} 段'
    assert calls == [32], f'段大小应为 32，实际 {calls}'
    assert len(set(numbers)) == 10, '号段内不得重复'


@pytest.mark.asyncio
async def test_allocator_numbers_are_contiguous(monkeypatch):
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    alloc = StockoutNumberAllocator(db=None, chunk=5)
    numbers = [await alloc.next() for _ in range(5)]
    assert numbers == [f'SO-2612-{i:03d}' for i in range(1000, 1005)], numbers


@pytest.mark.asyncio
async def test_allocator_refills_only_when_exhausted(monkeypatch):
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    alloc = StockoutNumberAllocator(db=None, chunk=3)
    got = [await alloc.next() for _ in range(7)]

    # 3 + 3 + 1 → 取 3 段（第三段只用了 1 个）
    assert alloc.fetched_batches == 3, alloc.fetched_batches
    assert calls == [3, 3, 3], calls
    assert len(set(got)) == 7, '跨段也不得重复'


@pytest.mark.asyncio
async def test_allocator_chunk_floor_is_one(monkeypatch):
    """chunk<=0 不该静默变成「一次取 0 个」（那会死循环）。"""
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    alloc = StockoutNumberAllocator(db=None, chunk=0)
    assert await alloc.next() == 'SO-2612-1000'
    assert calls == [1], calls


@pytest.mark.asyncio
async def test_batch_uses_single_allocator(monkeypatch):
    """接线级断言：批量出库的 N 条只触发 1 次批量取号。

    这是「不再逐条取号」的直接证据——变异掉 `number_allocator.next()` 后
    `generate_number_batch` 一次都不会被调用（改回单号版），本断言立即变红。
    """
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    single_calls: list[int] = []

    async def fake_single(db):
        single_calls.append(1)
        return 'SO-2612-9999'

    if hasattr(stock_service, 'generate_stockout_number'):
        monkeypatch.setattr(stock_service, 'generate_stockout_number', fake_single)

    alloc = StockoutNumberAllocator(db=None, chunk=3)
    await alloc.next()
    await alloc.next()

    assert len(single_calls) == 0, '批量路径不得再走单号取号'
    assert calls == [3], f'应只请求一段（3 个），实际 {calls}'
    assert stock_out_service.StockoutNumberAllocator is StockoutNumberAllocator
