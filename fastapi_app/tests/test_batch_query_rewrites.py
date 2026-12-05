"""B13 回归：两处「伪批处理」改为真批量（2026-12-04 审核）。

背景：以下两处注释自称 batch-loop，实际是**循环内逐条**发 SQL：

1. `purchase_order_crud._apply_item_edit_entries` —— 每个编辑条目各发一条
   `SELECT ... WHERE id IN (...)`，保存 50 组编辑 = 50 次往返；
2. `notification_service.dispatch_factory_notifications` —— 每个工厂各发一条
   `SELECT User.id WHERE factory = ?`，工厂数决定往返数。

改法：循环外**一次** IN 查询，再按 id / factory 分桶。本测试用计数替身断言
「执行次数与条目数/工厂数无关」。

变异锚点：把预取移回循环内，`test_item_edit_entries_issue_single_query` 变红。
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from fastapi_app.services import notification_service, purchase_order_crud


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _CountingSession:
    """记录 execute 次数；按调用顺序返回预置结果。"""

    def __init__(self, results):
        self._results = list(results)
        self.execute_count = 0
        self.added: list = []

    async def execute(self, _stmt):
        self.execute_count += 1
        rows = self._results.pop(0) if self._results else []
        return _Result(rows)

    def add(self, obj):
        self.added.append(obj)

    def add_all(self, objs):
        self.added.extend(objs)

    async def flush(self):
        return None


def _item(item_id: int, order_id: int, quantity) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        id=item_id, order_id=order_id, quantity=quantity,
        loss_rate=None, total_price=Decimal('0'),
    )


@pytest.mark.asyncio
async def test_item_edit_entries_issue_single_query(monkeypatch):
    """3 个编辑条目 → 只允许 1 次 SELECT（条目数不再放大往返）。"""
    items = [_item(1, 10, Decimal('5')), _item(2, 20, Decimal('7')), _item(3, 30, Decimal('9'))]
    db = _CountingSession(results=[items])

    # 数量编辑的实现细节不是本测试目标，替换为「什么都不改」，
    # 只留「预取了几次」这一被测量。
    monkeypatch.setattr(purchase_order_crud, '_apply_quantity_edit', lambda *a, **k: 0)
    monkeypatch.setattr(purchase_order_crud, '_apply_loss_rate_edit', lambda *a, **k: None)

    data = [
        {'item_ids': [1], 'quantity': 6},
        {'item_ids': [2], 'quantity': 8},
        {'item_ids': [3], 'quantity': 10},
    ]
    await purchase_order_crud._apply_item_edit_entries(db, data, [10, 20, 30], set(), 'tester')

    assert db.execute_count == 1, (
        f'3 个编辑条目应只预取 1 次，实际 {db.execute_count} 次（伪批处理回退）'
    )


@pytest.mark.asyncio
async def test_factory_notification_issues_single_user_query(monkeypatch):
    """3 个工厂 → 只允许 2 次查询（1 次产品 + 1 次用户），与工厂数无关。"""
    from types import SimpleNamespace

    products = [
        SimpleNamespace(id=1, name='SKU-1', factory='厂A'),
        SimpleNamespace(id=2, name='SKU-2', factory='厂B'),
        SimpleNamespace(id=3, name='SKU-3', factory='厂C'),
    ]
    # 第 1 次 execute = 产品查询；第 2 次 = 用户查询（返回空 = 无人收通知）
    db = _CountingSession(results=[products, []])

    order = SimpleNamespace(id=99, order_no='SO-1', customer='客户A')
    changed_items = [
        SimpleNamespace(product_id=1, quantity=10),
        SimpleNamespace(product_id=2, quantity=20),
        SimpleNamespace(product_id=3, quantity=30),
    ]

    total = await notification_service.dispatch_factory_notifications(
        db, order, 'new_order', changed_items=changed_items,
    )

    assert total == 0, '没有启用用户时不应派发'
    assert db.execute_count == 2, (
        f'3 个工厂应只查 2 次（产品 + 用户），实际 {db.execute_count} 次（伪批处理回退）'
    )
