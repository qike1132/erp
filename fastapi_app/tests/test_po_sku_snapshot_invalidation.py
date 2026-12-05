"""M-02 回归：删/改订单明细后必须失效 pending 采购单的逐 SKU 快照（2026-12-05 审计）。

背景
----
删订单明细（非末项）或改其数量后，**没有任何路径**重算 `purchase_order_sku` 快照：
- `write_po_sku_rows` 只在 `purchase_order_generate` 生成采购单时调用
- `resync_po_sku_spare` 只重算 `spare_qty`，不动 `order_qty`
- `order/commands.py` 原本**零** `PurchaseOrderSku` 引用

后果：`order_qty` 停在旧值 →
1. `bom_sync._load_sku_lines`（优先读快照）按旧量重建明细，
   **下次保存 BOM 会把已删 SKU 的物料按旧数量重新写回采购单**；
2. `beile` 展示旧量；
3. `purchase_order.product_quantity` 与 `Σ order_qty` 的恒等式被破坏。

实测（2026-12-05 只读取证）：限定 `po.status='pending'` 后生产存量不一致为 **0**
（此前 T-14 报的 7 条是误判——指向的订单全部 `is_deleted=t`、采购单全部 `completed`），
所以这是**潜在**缺陷而非存量数据问题。

修法：失效而非重建 —— 删掉快照行后 `bom_sync._load_sku_lines_map` 的三层回退链
（po_sku 快照 → `fetch_po_sku_lines_map` 从 OrderItem 现算 → 订单级单行）
自动落到第二层，按当前 OrderItem 重算。

本测试锁什么
------------
1. `invalidate_po_sku_for_order` 只删 pending 单、只删该 order 的行、只删 `source_record_type='order'`；
2. `delete_order_item`（非末项）与 `update_order_item` 都调用了失效；
3. 失效失败不阻断主流程（包装函数吞异常）。

变异锚点
--------
把 `commands.py` 里任一处 `await _invalidate_po_sku_snapshot(db, order.id)` 删掉，
本测试必须变红。
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
COMMANDS = REPO / 'fastapi_app' / 'services' / 'order' / 'commands.py'
COMMON = REPO / 'fastapi_app' / 'services' / 'order' / '_common.py'
PO_SKU = REPO / 'fastapi_app' / 'services' / 'purchase_order_sku.py'


@pytest.fixture(scope='module')
def commands_src() -> str:
    return COMMANDS.read_text(encoding='utf-8')


@pytest.fixture(scope='module')
def po_sku_src() -> str:
    return PO_SKU.read_text(encoding='utf-8')


def _func_body(src: str, name: str) -> str:
    """取某函数的源码片段（到下一个顶层 def/async def 为止）。"""
    start = src.index(f'async def {name}(')
    rest = src[start + 1:]
    nxt = rest.find('\nasync def ')
    if nxt < 0:
        nxt = rest.find('\ndef ')
    return rest[:nxt] if nxt > 0 else rest


# --------------------------------------------------------------------------
# 接线：两个写路径都必须调用失效
# --------------------------------------------------------------------------

@pytest.mark.parametrize('func_name', ['delete_order_item', 'update_order_item'])
def test_write_paths_call_invalidation(commands_src: str, func_name: str) -> None:
    """`delete_order_item` 与 `update_order_item` 都必须失效快照。"""
    body = _func_body(commands_src, func_name)
    assert '_invalidate_po_sku_snapshot(db, order.id)' in body, (
        f'{func_name}() 必须调用 _invalidate_po_sku_snapshot(db, order.id)；'
        '否则 order_qty 停在旧值，bom_sync 会把已删 SKU 按旧数量写回采购单'
    )


def test_invalidation_imported(commands_src: str) -> None:
    """失效函数必须从 `_common` 导入（不是就地实现，避免第二真相源）。"""
    assert '_invalidate_po_sku_snapshot,' in commands_src


def test_invalidation_is_after_flush(commands_src: str) -> None:
    """失效必须在 `db.flush()` 之后（否则删除/更新还没落库，回退查询读到旧行）。"""
    for func_name in ('delete_order_item', 'update_order_item'):
        body = _func_body(commands_src, func_name)
        flush_pos = body.find('await db.flush()')
        call_pos = body.find('_invalidate_po_sku_snapshot(db, order.id)')
        assert 0 < flush_pos < call_pos, (
            f'{func_name}(): 失效调用（@{call_pos}）必须在 db.flush()（@{flush_pos}）之后'
        )


def test_wrapper_swallows_failure() -> None:
    """包装函数必须吞异常（快照失效失败不该让删单/改单整体失败）。"""
    src = COMMON.read_text(encoding='utf-8')
    body = _func_body(src, '_invalidate_po_sku_snapshot')
    assert 'try:' in body and 'except Exception' in body, (
        '失效失败必须只记 warning，不阻断主流程'
    )
    assert 'return 0' in body


def test_wrapper_uses_lazy_import() -> None:
    """必须延迟 import（order ↔ purchase 之间有循环依赖边界）。"""
    src = COMMON.read_text(encoding='utf-8')
    body = _func_body(src, '_invalidate_po_sku_snapshot')
    assert 'from fastapi_app.services.purchase_order_sku import invalidate_po_sku_for_order' in body
    # 顶层不得 import
    top = src[:src.index('async def _safe_invalidate_purchase_cache')]
    assert 'purchase_order_sku' not in top, (
        '顶层 import purchase_order_sku 会引入循环依赖风险'
    )


# --------------------------------------------------------------------------
# 实现：失效的边界条件
# --------------------------------------------------------------------------

def test_only_pending_orders_are_invalidated(po_sku_src: str) -> None:
    """只删 pending 单 —— completed 快照是刻意冻结的（PO-2611 事故的修法）。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert "PurchaseOrder.status == 'pending'" in body, (
        '必须限定 pending；删 completed 快照会破坏已完成采购单的可追溯性'
    )


def test_only_this_order_and_record_type(po_sku_src: str) -> None:
    """只删该 order 的行，且只删 `source_record_type='order'`。

    `order.id` 与 `stockin.id` 会撞号（见 `shared_models/purchase_order.py`
    `PurchaseOrderSku` docstring），不限定 record_type 会误删备货来源的快照。
    """
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'PurchaseOrderSku.source_order_id == order_id' in body
    assert "PurchaseOrderSku.source_record_type == 'order'" in body


def test_guards_against_missing_table(po_sku_src: str) -> None:
    """表不可用时返回 0（`po_sku_available` 优雅降级，与本模块既有约定一致）。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'await po_sku_available(db)' in body
    assert 'return 0' in body


def test_early_return_on_no_order_id(po_sku_src: str) -> None:
    """`order_id` 为空/0 时直接返回（不无谓发查询）。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'if not order_id' in body


def test_uses_delete_not_truncate(po_sku_src: str) -> None:
    """必须是 DELETE（带 where），不能是 TRUNCATE / 无条件 delete。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'sa_delete(PurchaseOrderSku)' in body
    assert '.where(' in body
    assert 'TRUNCATE' not in body.upper()


def test_docstring_records_the_incident(po_sku_src: str) -> None:
    """docstring 必须写明 M-02 与「失效而非重建」的取舍理由。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'M-02' in body
    assert '三层回退链' in body, '必须说明为什么「失效」比「重建」安全'
    assert 'PO-2611' in body, '必须说明为什么不动 completed'


# --------------------------------------------------------------------------
# B-4：失效必须让 PO 整体落空（否则 bom_sync 的按 PO 判空回退不触发）
# --------------------------------------------------------------------------

def test_delete_whole_po_not_just_this_source(po_sku_src: str) -> None:
    """B-4（OCR 评审，2026-12-06）：DELETE 不得带 `source_order_id` 收窄条件。

    `bom_sync._load_sku_lines_map`（bom_sync.py:204-207）的回退判据是**按 PO 整体判空**：
        sku_map = await fetch_po_sku_map(db, [order.id for order in orders])
        missing = [order for order in orders if not sku_map.get(order.id)]
    只删本来源的行时，一张覆盖同客户**多张订单**的 pending PO 仍剩其他来源的行 →
    `sku_map[po.id]` 非空 → 不进 `missing` → 不触发第二层 OrderItem 现算 →
    被删订单那个 SKU 的旧 `order_qty` 仍在结果里（M-02 声称修掉的病在多来源单上原样存在）。
    """
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    # 取 `sa_delete(...)` 那一整个语句（到缩进回到 4 空格的下一行）
    lines = body.splitlines()
    start = next(i for i, ln in enumerate(lines) if 'sa_delete(PurchaseOrderSku)' in ln)
    stmt_lines = [lines[start]]
    for ln in lines[start + 1:]:
        if ln.strip() and not ln.startswith(' ' * 16):
            break
        stmt_lines.append(ln)
    delete_stmt = '\n'.join(stmt_lines)

    assert 'PurchaseOrderSku.po_id.in_(po_ids)' in delete_stmt, (
        f'DELETE 必须按 po_id 删整个 PO 的快照；实际语句：\n{delete_stmt}'
    )
    assert 'source_order_id' not in delete_stmt, (
        'DELETE 不得按 source_order_id 收窄 —— 那会让多来源 PO 残留其他来源的行，'
        'bom_sync 的按 PO 判空回退不触发，B-4 复发'
    )
    assert 'source_record_type' not in delete_stmt, (
        'DELETE 不得按 source_record_type 收窄（同上）'
    )


def test_b4_rationale_documented(po_sku_src: str) -> None:
    """注释必须写明 B-4 与「按 PO 整体判空」的机制。"""
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'B-4' in body
    assert '按 PO 整体判空' in body or '按 PO 整体**判空**' in body


# --------------------------------------------------------------------------
# B-2：两条 execute 必须包 savepoint（失败不污染调用方事务）
# --------------------------------------------------------------------------

def test_both_executes_wrapped_in_savepoint(po_sku_src: str) -> None:
    """B-2（OCR 评审，2026-12-06）：SELECT 与 DELETE 都必须包 `begin_nested()`。

    本函数在**调用方事务内**发 DELETE；asyncpg 上语句失败后事务进入 aborted 状态，
    后续 `db.commit()` 必抛 `InFailedSqlTransaction` → `db_transaction` 的 except 只
    rollback，commit 抛错会让**整个删明细/改明细 500**，与包装函数 docstring 承诺的
    「失败不阻断主流程」相反。`po_sku_available` 已用 `begin_nested` 包探测正是为此。
    """
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    n_nested = body.count('async with db.begin_nested():')
    assert n_nested >= 2, (
        f'SELECT 与 DELETE 都必须包 begin_nested()（savepoint），实际 {n_nested} 处'
    )
    # 每个 begin_nested 后必须有 except 兜底
    assert body.count('except Exception as exc:') >= 2, (
        '两处 savepoint 都要有 except 兜底（失败只记 warning、返回 0）'
    )
    assert '外层事务不受影响' in body, '日志必须说明外层事务不受影响'


# --------------------------------------------------------------------------
# B-3：order_id=0 的判据
# --------------------------------------------------------------------------

def test_order_id_zero_is_explicit(po_sku_src: str) -> None:
    """B-3（OCR 评审，2026-12-06）：`if not order_id` 会把 0 判为「无 id」。

    0 在本仓不是合法主键（`normalize_composite_ids` 显式 `if source_id <= 0: raise`），
    当前不可达 —— 但判据把「非法 id 静默当无操作」固化成了契约。写明意图。
    """
    body = _func_body(po_sku_src, 'invalidate_po_sku_for_order')
    assert 'order_id is None or order_id <= 0' in body, (
        '必须显式判 `order_id is None or order_id <= 0`，不能只写 `if not order_id`'
    )
    assert 'B-3' in body
