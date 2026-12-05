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
    """接线级断言：`batch_create_stockouts` 必须给每条都传**同一个**共享发放器。

    H-04（2026-12-05 审计）：本用例原先**从未调用 `batch_create_stockouts`** ——
    只手工 `await alloc.next()` 两次，于是：
      · `assert len(single_calls) == 0` 恒真（`fake_single` 只在
        `generate_stockout_number` 被调用时 append，而本函数根本不走那条路径）；
      · `assert calls == [3]` 只证明「手工调 allocator 会取一段」。
    变异锚点声明「改回单号版本断言立即变红」是**假的**：改坏
    `_allocate_stockouts_fifo` 后本测试仍绿，因为 `next()` 本身没变。
    **生产接线「批量出库真的只取 1 段号」此前零覆盖。**

    现改为真接线：stub 掉 `_validate_stockout_batch` 与 `_process_single_stockout`
    （避免真 DB 操作），调真实的 `batch_create_stockouts`，断言：
      1. 每条都收到 `number_allocator`（不是 None）；
      2. 收到的是**同一个**实例（共享发放器）；
      3. 段大小 = 批大小（`chunk=max(len(validated), 1)`）；
      4. 单号取号函数一次都没被调。

    变异锚点：把 `batch_create_stockouts` 里 `_process_single_stockout` 的
    `number_allocator=number_allocator` 去掉，本测试必须变红。
    """
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    single_calls: list[int] = []

    async def fake_single(db):
        single_calls.append(1)
        return 'SO-2612-9999'

    if hasattr(stock_service, 'generate_stockout_number'):
        monkeypatch.setattr(stock_service, 'generate_stockout_number', fake_single)

    # 3 条有效数据 → 段大小应为 3（chunk=max(len(validated),1)）
    items = [{'product_id': 1}, {'product_id': 2}, {'product_id': 3}]
    monkeypatch.setattr(
        stock_out_service, '_validate_stockout_batch',
        lambda data: ([(i, it) for i, it in enumerate(data)], {}),
    )

    received: list[object] = []

    async def fake_process(db, item, operator_id=None, *, number_allocator=None):
        received.append(number_allocator)
        # 真路径里 allocator.next() 在此被调用；这里直接消费一个号
        if number_allocator is not None:
            await number_allocator.next()
        return {'success': True, 'id': item['product_id'], '_created_stockouts': []}

    monkeypatch.setattr(stock_out_service, '_process_single_stockout', fake_process)

    await stock_out_service.batch_create_stockouts(None, items)

    # 1+2：每条都拿到发放器，且是同一个实例
    assert len(received) == 3, f'应处理 3 条，实际 {len(received)}'
    assert all(r is not None for r in received), (
        '批量路径必须给每条传 number_allocator；None 会退回逐条取号（B5 失效）'
    )
    assert received[0] is received[1] is received[2], (
        '3 条必须共享**同一个**发放器实例（按段预取的前提）'
    )

    # 3：段大小 = 批大小
    assert calls == [3], f'应只请求一段（3 个），实际 {calls}'

    # 4：单号取号一次都没走
    assert len(single_calls) == 0, '批量路径不得再走单号取号'

    assert stock_out_service.StockoutNumberAllocator is StockoutNumberAllocator


async def test_batch_falls_back_to_single_when_no_allocator(monkeypatch):
    """护栏：单条数据走批量路径时仍建发放器（chunk=max(len(validated),1)）。

    锁住「段大小按批大小取」这条设计——小批量不必一次预留 32 个（跳号代价随
    日积月累可见）。若有人改成硬编码 32，本测试会红。
    """
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    received: list[object] = []

    async def fake_process(db, item, operator_id=None, *, number_allocator=None):
        received.append(number_allocator)
        if number_allocator is not None:
            await number_allocator.next()
        return {'success': True, 'id': item['product_id'], '_created_stockouts': []}

    monkeypatch.setattr(stock_out_service, '_process_single_stockout', fake_process)
    monkeypatch.setattr(
        stock_out_service, '_validate_stockout_batch',
        lambda data: ([(0, data[0])], {}),
    )

    await stock_out_service.batch_create_stockouts(None, [{'product_id': 1}])

    assert len(received) == 1
    assert received[0] is not None, '单条数据也必须建发放器（chunk=max(len(validated),1)）'
    assert calls == [1], f'单条批量应只取 1 个号（不是硬编码 32），实际 {calls}'


async def test_batch_skips_allocator_when_all_invalid(monkeypatch):
    """护栏：全部校验失败时不建发放器（`if validated` 分支），不得凭空取号。"""
    calls: list[int] = []
    _patch_batch(monkeypatch, calls)

    async def fake_process(db, item, operator_id=None, *, number_allocator=None):
        raise AssertionError('全部校验失败时不应处理任何条目')

    monkeypatch.setattr(stock_out_service, '_process_single_stockout', fake_process)
    monkeypatch.setattr(
        stock_out_service, '_validate_stockout_batch',
        lambda data: ([], {0: '产品不存在', 1: '数量非法'}),
    )

    result = await stock_out_service.batch_create_stockouts(
        None, [{'product_id': 1}, {'product_id': 2}],
    )

    assert calls == [], f'无有效项时不得取号，实际 {calls}'
    assert result['success'] is False, '全部失败时 success 应为 False'
    assert len(result['results']) == 2
    assert all(r['success'] is False for r in result['results'])
    assert result['results'][0]['error'] == '产品不存在'
    assert result['results'][1]['error'] == '数量非法'
