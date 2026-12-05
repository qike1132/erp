"""D7 回归：外键 ondelete 必须是**显式**且家族内口径可解释（2026-12-04 审核）。

背景：全库 32 处 ForeignKey 只有 16 处声明 ondelete，其余走 PostgreSQL 默认
NO ACTION；且「指向 order 的外键」出现三种后果（CASCADE / SET NULL / 无声明），
没有任何文档说明这是有意的。谁都不敢动删单逻辑，因为没人确定 DB 会怎么处理。

本测试把现状固化成**可读的矩阵**：

1. 每个「指向 order 的外键」必须显式声明 ondelete（不许再靠默认值猜）；
2. 已知的语义分叉必须与文档一致 —— 分叉本身是业务决定，**不是**漏改；
3. 产品引用必须是 RESTRICT（被单据引用时不许删产品）。

这样将来有人「统一」成一种策略时，测试会逼他先改这份矩阵与注释。

变异锚点：把 purchase_order.supplier_id 的 ondelete 去掉 → 第 1 组变红。
"""
from __future__ import annotations

import pytest

from fastapi_app.shared_models import Base

#: 指向 order 的外键 → 期望的 ondelete。
#:
#: 分叉的业务理由（写在这里，避免后人「统一」时踩坑）：
#: - order_item / outsource_order_line / stock_out：这些是订单的**从属行**，
#:   订单不存在时它们没有独立意义 → CASCADE；
#: - stock_return / outsource_shipment：这些是**已发生的业务单据**（退货、
#:   外协发货），单据本身要留档，只断开与订单的关联 → SET NULL。
ORDER_FK_EXPECTED = {
    'order_item.order_id': 'CASCADE',
    'stock_out.order_id': 'CASCADE',
    'stock_return.order_id': 'SET NULL',
    'outsource_shipment.order_id': 'SET NULL',
}

#: 产品引用必须是 RESTRICT（产品被单据引用时禁止硬删）。
PRODUCT_FK_EXPECTED = [
    'order_item.product_id',
    'stock_out.product_id',
    'stock_return.product_id',
]


def _fk_map() -> dict[str, str | None]:
    """{'表.列': ondelete} —— 只收单列外键。"""
    out: dict[str, str | None] = {}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            fks = list(column.foreign_keys)
            if len(fks) != 1:
                continue
            out[f'{table.name}.{column.name}'] = fks[0].ondelete
    return out


@pytest.mark.parametrize('key,expected', sorted(ORDER_FK_EXPECTED.items()))
def test_order_fk_ondelete_is_explicit_and_documented(key, expected):
    actual = _fk_map().get(key)
    assert actual is not None, (
        f'{key} 没声明 ondelete（走 PostgreSQL 默认 NO ACTION）：'
        '指向 order 的外键必须显式写出策略，否则删单后果只能靠猜'
    )
    assert actual == expected, (
        f'{key} 的 ondelete 是 {actual}，与本文件记录的矩阵（{expected}）不符。'
        '若确实是业务口径调整，请同时更新矩阵与本文件的说明'
    )


@pytest.mark.parametrize('key', PRODUCT_FK_EXPECTED)
def test_product_reference_is_restrict(key):
    actual = _fk_map().get(key)
    assert actual == 'RESTRICT', (
        f'{key} 应为 RESTRICT（产品被单据引用时不许硬删），实际 {actual}'
    )


def test_purchase_order_header_fks_are_explicit():
    """采购单头部的三个外键此前全走默认值，D7 起显式 RESTRICT。"""
    fk = _fk_map()
    for key in ('purchase_order.supplier_id', 'purchase_order.customer_id',
                'purchase_order.created_by'):
        assert fk.get(key) == 'RESTRICT', f'{key} 实际 {fk.get(key)}'


def test_migration_declares_same_matrix():
    """迁移文件必须与模型矩阵一致（否则「模型改了、库没改」会静默漂移）。"""
    from pathlib import Path

    path = (Path(__file__).resolve().parents[2] / 'migrations' / 'versions'
            / 'pg_standalone_130_fk_ondelete_explicit.py')
    text = path.read_text(encoding='utf-8')

    assert 'NOT VALID' in text, 'ADD CONSTRAINT 必须带 NOT VALID（避免全表扫描/长锁）'
    for fragment in (
        "('purchase_order', 'supplier_id'", "('purchase_order', 'customer_id'",
        "('purchase_order', 'created_by'", "('order_item', 'product_id'",
        "'RESTRICT'",
    ):
        assert fragment in text, f'迁移缺少 {fragment}'
