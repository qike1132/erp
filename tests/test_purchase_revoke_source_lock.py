"""撤销链与自动生成侧共用 `PURCHASE_GENERATE_SOURCE` advisory lock 的回归守卫。

缺陷本体：「删空 BOM 撤销」与「并发保存 BOM 触发自动生成」可交错 —— 生成侧在
`purchase_order_generate` 里经 `acquire_source_locks` 取来源锁，撤销侧此前**一把不取**，
于是撤销「确认已删空」之后，生成侧仍可越过检查按旧 BOM 落一张引用空 BOM 的
pending 孤儿单。

本文件只钉两件事：
1. `revoke_pending_purchase_orders_for_product` 会为**裸 id 对应的两种来源类型**
   都取锁（`order:{id}` 与 `stockin:{id}`），且锁取在候选单查询**之前**；
2. `revoke_pending_purchase_orders_for_{order,stockin}` 经 `_revoke_by_source` 按
   typed id 取锁（`order:{id}` / `stockin:{id}`），不混用裸 id。

不需要真实数据库：db 用 `AsyncMock`，撤销主体（`_revoke_targets`）与外围查询全部打桩，
只留「取锁 + 编排」这段真实代码。
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fastapi_app.services.purchase_order_revoke import (
    revoke_pending_purchase_orders_for_order,
    revoke_pending_purchase_orders_for_product,
    revoke_pending_purchase_orders_for_stockin,
)

REVOKE_MOD = 'fastapi_app.services.purchase_order_revoke'
IDEMPOTENCY_MOD = 'fastapi_app.services.purchase_order_idempotency'
UNPROCESSED_MOD = 'fastapi_app.services.purchase._unprocessed'


def _empty_execute_result() -> MagicMock:
    """`db.execute(...)` 的返回值：`.all()` 为空 → 「没有命中快照行」。"""
    result = MagicMock()
    result.all.return_value = []
    return result


def _db_with_no_rows() -> AsyncMock:
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_empty_execute_result())
    return db


def _rows_result(rows: list) -> MagicMock:
    """`db.execute(...)` 的返回值：`.all()` 给指定行。"""
    result = MagicMock()
    result.all.return_value = rows
    return result


def _db_with_candidate_pos_and_sources(*, po_ids: set[int], sources: list[tuple]) -> AsyncMock:
    """按 `_revoke_by_source` 的**查询顺序**编排 `db.execute` 返回值。

    M-03 改动后该函数的查询序列是：
      1. sku_rows（三列：po_id / source_record_type / source_order_id）—— 一次取全
      2. `targets`（`select(PurchaseOrder)...`）→ 空（让函数在取锁后早退）

    **刻意压成一次查询**：`test_purchase_auto_generate.py:40` 写明「按调用顺序编排的
    `db.execute` 序列：多一次查询会把整段编排错位」，实测加两轮查询让 4 条用例炸在
    `StopAsyncIteration`。

    行用索引取值（`row[i]`）而非元组解包 —— 与实现一致，避免 mock 对所有查询返回
    同一形状时炸在解包上。
    """
    sku_rows = [
        (pid, rtype, rid)
        for pid in sorted(po_ids)
        for rtype, rid in sources
    ]
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[
        _rows_result(sku_rows),        # 1 sku_rows
        _empty_execute_result(),       # 2 targets
        _empty_execute_result(),       # 兜底
    ])
    return db


def _lock_recorder(events: list) -> AsyncMock:
    async def _lock(_db, composite_ids):
        events.append(('lock', list(composite_ids)))

    return AsyncMock(side_effect=_lock)


# ============================================================================
# 删空 BOM 撤销：两种来源类型都锁
# ============================================================================
async def test_product_revoke_locks_both_source_types_before_candidate_query() -> None:
    """`_product_source_ids` 给的是裸 id（order/stockin 会撞号）→ 两类锁都要取。"""
    events: list[tuple] = []

    async def _candidates(_db, source_ids):
        events.append(('candidates', list(source_ids)))
        return set()  # 无候选单 → 取锁后即返回，不触碰真实 SQL

    db = _db_with_no_rows()
    with patch(f'{UNPROCESSED_MOD}._fetch_bom_product_ids', new=AsyncMock(return_value=set())), \
         patch(f'{REVOKE_MOD}._product_source_ids', new=AsyncMock(return_value=[1])), \
         patch(f'{REVOKE_MOD}._candidate_pending_po_ids', new=AsyncMock(side_effect=_candidates)), \
         patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=_lock_recorder(events)):
        result = await revoke_pending_purchase_orders_for_product(db, 42)

    assert result == {'revoked': 0, 'orders_reset': 0}
    lock_calls = [payload for kind, payload in events if kind == 'lock']
    assert len(lock_calls) == 1, f'应当只取一批来源锁，实际 {lock_calls}'
    assert 'order:1' in lock_calls[0]
    assert 'stockin:1' in lock_calls[0]
    # 锁序：advisory 锁必须在任何查询/行锁/删除之前取（否则窗口仍在，锁等于没取）
    assert [kind for kind, _payload in events] == ['lock', 'candidates']


async def test_product_revoke_locks_every_source_id_for_both_types() -> None:
    """每个裸 id 都要落两类锁（多锁一类只降并发，不误伤；漏锁才留孤儿单）。"""
    events: list[tuple] = []
    db = _db_with_no_rows()
    with patch(f'{UNPROCESSED_MOD}._fetch_bom_product_ids', new=AsyncMock(return_value=set())), \
         patch(f'{REVOKE_MOD}._product_source_ids', new=AsyncMock(return_value=[7, 9])), \
         patch(f'{REVOKE_MOD}._candidate_pending_po_ids', new=AsyncMock(return_value=set())), \
         patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=_lock_recorder(events)):
        await revoke_pending_purchase_orders_for_product(db, 42)

    assert len(events) == 1 and events[0][0] == 'lock'
    # 锁键集合（顺序无关：`acquire_source_locks` 内部自己排序，两侧锁序一致即无 AB-BA）
    assert set(events[0][1]) == {'order:7', 'stockin:7', 'order:9', 'stockin:9'}


async def test_product_revoke_skips_locks_when_no_sources() -> None:
    """没有来源记录时不取锁（不加无意义的全局串行点）。"""
    db = _db_with_no_rows()
    locks = AsyncMock()
    with patch(f'{UNPROCESSED_MOD}._fetch_bom_product_ids', new=AsyncMock(return_value=set())), \
         patch(f'{REVOKE_MOD}._product_source_ids', new=AsyncMock(return_value=[])), \
         patch(f'{REVOKE_MOD}._candidate_pending_po_ids', new=AsyncMock(return_value=set())), \
         patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=locks):
        result = await revoke_pending_purchase_orders_for_product(db, 42)

    assert result == {'revoked': 0, 'orders_reset': 0}
    locks.assert_not_awaited()


async def test_product_revoke_with_bom_left_takes_no_lock() -> None:
    """BOM 未删空时本函数直接返回，不取锁（避免给正常保存 BOM 加锁开销）。"""
    db = _db_with_no_rows()
    locks = AsyncMock()
    with patch(f'{UNPROCESSED_MOD}._fetch_bom_product_ids', new=AsyncMock(return_value={99})), \
         patch(f'{REVOKE_MOD}._product_source_ids', new=AsyncMock(return_value=[1])), \
         patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=locks):
        result = await revoke_pending_purchase_orders_for_product(db, 42)

    assert result == {'revoked': 0, 'orders_reset': 0}
    locks.assert_not_awaited()


# ============================================================================
# 按来源记录撤销：typed id 取锁
# ============================================================================
@pytest.mark.parametrize(
    ('func', 'expected_lock'),
    [
        (revoke_pending_purchase_orders_for_order, 'order:123'),
        (revoke_pending_purchase_orders_for_stockin, 'stockin:123'),
    ],
    ids=['order', 'stockin'],
)
async def test_revoke_by_source_takes_typed_lock(func, expected_lock: str) -> None:
    """撤销必须按 typed id 取锁，与生成侧锁键逐字一致（裸 id 对不上就白锁）。

    M-03（2026-12-05 审计）后锁集从「单个被删来源」扩大到「候选 PO 的全部来源 +
    被删来源」。本用例的 db 查不到任何 po_sku 行，故锁集只剩被删来源本身 ——
    断言从「等于单个锁」改为「包含该 typed 锁」，语义不变（typed id 必须在锁集里）。
    """
    events: list[tuple] = []
    db = _db_with_no_rows()  # 快照里查不到行 → po_ids 为空，取锁后提前返回

    with patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=_lock_recorder(events)):
        result = await func(db, 123)

    assert result == {'revoked': 0, 'orders_reset': 0}
    # M-03 后是**一次**取锁（`sorted(all_source_ids)`）—— 分两步会 AB-BA 死锁，
    # 见 purchase_order_revoke.py 该处注释。本用例 sku_rows 为空 → 锁集只剩被删来源。
    assert len(events) == 1, f'应只取一次锁，实际 {events}'
    locked_ids = events[0][1]
    assert expected_lock in locked_ids, (
        f'typed 锁键 {expected_lock!r} 必须在锁集里（裸 id 对不上就白锁）；'
        f'实际锁集 {locked_ids}'
    )


@pytest.mark.parametrize(
    ('func', 'expected_lock'),
    [
        (revoke_pending_purchase_orders_for_order, 'order:123'),
        (revoke_pending_purchase_orders_for_stockin, 'stockin:123'),
    ],
    ids=['order', 'stockin'],
)
async def test_revoke_by_source_locks_all_sources_of_candidate_pos(func, expected_lock: str) -> None:
    """M-03：候选 PO 的**全部**来源都必须在锁集里，不能只锁被删的那一个。

    回归场景：订单 100/101 合并成一张 pending PO，删订单 100 时若只锁 100，
    101 仍可被并发生成侧插入 → `_revoke_targets` 按删除前的 order_ids 快照重算，
    并发插入的新来源落在已删 PO 的 sku 快照上变成孤儿。
    """
    events: list[tuple] = []
    # 同一张 PO 的全部来源；必须含**被删来源本身**（typed 与被测函数一致），
    # 否则 po_ids 匹配不上 → 不触发第 2 步补锁（本用例就测不到 M-03 了）。
    deleted_type = expected_lock.split(':', 1)[0]
    db = _db_with_candidate_pos_and_sources(
        po_ids={900},
        sources=[(deleted_type, 123), ('order', 101), ('stockin', 555)],
    )

    with patch(f'{IDEMPOTENCY_MOD}.acquire_source_locks', new=_lock_recorder(events)):
        await func(db, 123)

    # **一次**取锁：候选 PO 的全部来源 + 被删来源，按 sorted 传入。
    # 分两步（「先锁被删来源，再补锁其余」）会在被删来源排序靠后时 AB-BA 死锁：
    # 生成侧按 sorted 要 A→B→C，撤销侧若先锁 B ⇒ T1 持 A 等 B、T2 持 B 等 A。
    assert len(events) == 1, f'必须一次取锁（分两步会 AB-BA），实际 {events}'
    locked_ids = set(events[0][1])
    assert expected_lock in locked_ids, (
        f'被删来源 {expected_lock!r} 必须在锁集里；实际 {sorted(locked_ids)}'
    )
    assert 'order:101' in locked_ids, (
        f'同 PO 的其余来源必须在锁集里（否则并发生成侧仍可插入）；实际 {sorted(locked_ids)}'
    )
    assert 'stockin:555' in locked_ids, (
        f'跨类型的来源也必须在锁集里（order.id 与 stockin.id 会撞号，必须带 typed 前缀）；'
        f'实际 {sorted(locked_ids)}'
    )
    # 必须按 sorted 传入（与生成侧 acquire_source_locks 同序，避免 AB-BA）
    assert events[0][1] == sorted(events[0][1]), (
        f'锁集必须按 sorted() 传入，实际 {events[0][1]}'
    )
