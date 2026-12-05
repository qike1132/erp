"""M-03 回归：撤销路径的 advisory 锁范围必须覆盖目标采购单的全部来源（2026-12-05 审计）。

背景
----
`_revoke_by_source` 原先只锁**单个** `f'{record_type}:{source_id}'`，而生成侧
`acquire_source_locks` 按 `sorted(composite_ids)` 逐个取**全部**来源。

一张采购单覆盖同客户多张订单时（如订单 100/101 合并成一张 pending PO），撤销路径
只锁被删的那一张（100），**同单其余来源订单（101）仍可被并发生成侧插入** ——
`_revoke_targets` 依据删除前的 `order_ids` 快照重算，并发插入的 102 来源可能落在
已删 PO 的 sku 快照上变成孤儿。

修法：先**无锁**查候选 PO 的全部来源 → 按生成侧同款 `sorted()` 锁全部 →
**锁后重取**目标集（杜绝「查完 po_ids → 生成侧插单」的窗口）。

本测试锁什么
------------
1. 锁的范围必须包含目标 PO 的**全部**来源（不只是被删的那一个）；
2. 锁必须按 `sorted()` 传入（与生成侧同序，避免 AB-BA）；
3. 锁必须在**重取目标集之前**取（先锁后读）；
4. 被删的来源必须始终在锁集里（防 preliminary 查空的情况）。

变异锚点
--------
把 `acquire_source_locks(db, sorted(all_source_ids))` 改回
`acquire_source_locks(db, [f'{record_type}:{source_id}'])`，本测试必须变红。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
REVOKE = REPO / 'fastapi_app' / 'services' / 'purchase_order_revoke.py'


@pytest.fixture(scope='module')
def src() -> str:
    return REVOKE.read_text(encoding='utf-8')


@pytest.fixture(scope='module')
def func_body(src: str) -> str:
    """`_revoke_by_source` 的源码片段。"""
    start = src.index('async def _revoke_by_source(')
    rest = src[start + 1:]
    nxt = rest.find('\nasync def ')
    return rest[:nxt] if nxt > 0 else rest


def test_lock_covers_all_sources_not_just_deleted_one(func_body: str) -> None:
    """锁集必须来自「候选 PO 的全部来源」，不能只锁被删的那一个。"""
    assert 'all_source_ids' in func_body, (
        '必须先查候选 PO 的全部来源并据此构造锁集；'
        '只锁被删的那一个会让同单其余来源被并发生成侧插入'
    )
    assert 'sorted(all_source_ids)' in func_body, (
        '锁集必须按 sorted() 传入 —— 与生成侧 acquire_source_locks 同序，'
        '否则两侧锁序不一致会 AB-BA 死锁'
    )


def test_lock_is_not_single_source(func_body: str) -> None:
    """回归护栏：必须**补锁**候选 PO 的其余来源，不能只有「锁被删来源」一步。

    M-03 修法是两步取锁：
      (1) 先锁被删来源（保住原注释的「先锁后读」）；
      (2) 补锁候选 PO 的全部来源（`sorted(all_source_ids)`）。
    本断言锁第 (2) 步存在 —— 去掉它就退回「只锁被删来源」的 M-03 前状态。
    """
    assert 'sorted(all_source_ids)' in func_body, (
        '必须补锁候选 PO 的全部来源（sorted(all_source_ids)）；'
        '只有第 (1) 步等于退回 M-03 前状态'
    )


def test_single_lock_call_sorted(func_body: str) -> None:
    """必须**一次**取锁且按 `sorted()` —— 分两步会 AB-BA 死锁。

    死锁场景：候选来源 {A, B, C}，被删的是 B。
      生成侧按 sorted 要 A→B→C；
      撤销侧若「先锁被删来源 B，再补锁其余」⇒ T1 持 A 等 B、T2 持 B 等 A。
    所以两侧都必须在**同一轮**按 sorted 顺序取锁。
    """
    assert func_body.count('await acquire_source_locks(') == 1, (
        f'_revoke_by_source 必须只取一次锁（分两步会 AB-BA），'
        f'实际 {func_body.count("await acquire_source_locks(")} 次'
    )
    assert 'sorted(all_source_ids)' in func_body, (
        '锁集必须按 sorted() 传入（与生成侧 acquire_source_locks 同序）'
    )
    # 不得残留「先锁被删来源」的单元素取锁
    single = "acquire_source_locks(db, [f'{record_type}:{source_id}'])"
    assert single not in func_body, (
        f'不得先单独锁被删来源（{single}）—— 排序靠后时会与生成侧 AB-BA'
    )


def test_deleted_source_in_lock_set(func_body: str) -> None:
    """被删来源必须无条件在锁集里（po_ids 为空时也锁，保住防交错保护）。"""
    assert "all_source_ids.add(f'{record_type}:{source_id}')" in func_body, (
        '被删来源必须无条件加入锁集 —— 否则 po_ids 空时会退化成完全不锁'
    )


def test_lock_before_target_requery(func_body: str) -> None:
    """锁必须在查 `targets` 之前取（先锁后读）。"""
    lock_pos = func_body.find('acquire_source_locks(')
    targets_pos = func_body.find('select(PurchaseOrder)')
    assert lock_pos > 0 and targets_pos > 0, (
        '必须先取锁再查 targets —— 否则「查完 targets → 生成侧插单」的窗口仍在'
    )
    assert lock_pos < targets_pos, (
        f'取锁（@{lock_pos}）必须在查 targets（@{targets_pos}）之前'
    )


def test_single_query_not_three_rounds(func_body: str) -> None:
    """锁范围必须靠**一次**查询取全，不能「preliminary → 锁 → 重取」三轮。

    `test_purchase_auto_generate.py:40` 写明「按调用顺序编排的 `db.execute` 序列：
    多一次查询会把整段编排错位」—— 实测加两轮查询让 4 条用例炸在
    `StopAsyncIteration`。
    """
    assert 'preliminary_po_ids' not in func_body, (
        '不得引入 preliminary 查询（多一轮会让按序编排的 mock 全部错位）'
    )
    assert func_body.count('await db.execute(') <= 2, (
        f'_revoke_by_source 的查询数必须 ≤ 2（sku_rows + targets），'
        f'实际 {func_body.count("await db.execute(")} 次'
    )


def test_lock_set_filters_null_source_fields(func_body: str) -> None:
    """锁集构造必须过滤 `source_record_type` / `source_order_id` 为 NULL 的行。

    否则会构造出 `None:None` 这样的无效锁键，白占锁且语义错。
    """
    assert 'PurchaseOrderSku.source_record_type.is_not(None)' in func_body
    assert 'PurchaseOrderSku.source_order_id.is_not(None)' in func_body


def test_docstring_records_m03(func_body: str) -> None:
    """注释必须写明 M-03 与「锁范围覆盖全部来源」的理由。"""
    assert 'M-03' in func_body
    assert '全部来源' in func_body or '全部**来源' in func_body


def test_module_still_parses(src: str) -> None:
    """护栏：整个模块语法正确。"""
    ast.parse(src)


def test_revoke_entry_points_still_delegate(src: str) -> None:
    """护栏：公开入口仍走 `_revoke_by_source`（没有第二实现）。"""
    for fn in [
        'revoke_pending_purchase_orders_for_order',
        'revoke_pending_purchase_orders_for_stockin',
    ]:
        start = src.index(f'async def {fn}(')
        body = src[start:start + 800]
        assert '_revoke_by_source(' in body, f'{fn} 必须委派 _revoke_by_source'
