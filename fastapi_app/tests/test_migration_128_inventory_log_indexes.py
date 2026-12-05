"""D11 回归：inventory_log 复合索引的声明与迁移必须一致（2026-12-04 审核）。

背景：该表原有三个单列索引（change_type / product_id / change_date），
前两个是低效的——读路径全部是「product_id 等值/IN + change_type IN」再聚合。
改为复合 `(product_id, change_type)` 后必须保证三件事：

1. ORM 声明了该复合索引（否则下次「索引与 ORM 对齐」迁移会把它误删，
   D3 的 source_order_ids GIN 就是这么丢的）；
2. 迁移 128 的 upgrade 真会建它、downgrade 能恢复原状；
3. 被删的两个单列索引**确实没有独占查询路径**——这条用源码扫描守住：
   若将来出现「只按 change_type 过滤」的查询，本测试失败，提醒重建索引。
"""
from __future__ import annotations

import ast
from pathlib import Path

from fastapi_app.shared_models.inventory_log import InventoryLog

_APP_ROOT = Path(__file__).resolve().parents[1]
_MIGRATION = (
    _APP_ROOT.parent
    / 'migrations'
    / 'versions'
    / 'pg_standalone_128_inventory_log_index_review.py'
)


def test_model_declares_composite_index():
    names = {idx.name for idx in InventoryLog.__table__.indexes}
    assert 'idx_inventory_log_product_type' in names, (
        f'模型缺少复合索引 idx_inventory_log_product_type，现有：{sorted(names)}'
    )
    idx = next(i for i in InventoryLog.__table__.indexes if i.name == 'idx_inventory_log_product_type')
    cols = [c.name for c in idx.columns]
    assert cols == ['product_id', 'change_type'], f'列序必须为 (product_id, change_type)，实际 {cols}'
    assert not idx.unique, '复合索引不应是唯一索引（同产品同类型有多行）'


def test_single_column_indexes_removed_from_model():
    """被复合索引覆盖的两个单列索引不应再由模型声明（否则 autogenerate 会反复来回建删）。"""
    index_col_sets = {tuple(c.name for c in i.columns) for i in InventoryLog.__table__.indexes}
    assert ('change_type',) not in index_col_sets, 'change_type 单列索引应已移交给复合索引'
    assert ('product_id',) not in index_col_sets, 'product_id 单列索引应已移交���复合索引'

    # 列级 index=True 也要清掉（它生成的是 ix_inventory_log_<col>，与上同一件事）
    for col_name in ('change_type', 'product_id'):
        assert not InventoryLog.__table__.c[col_name].index, (
            f'{col_name} 仍带 index=True —— 会再生成一个与复合索引冗余的单列索引'
        )


def test_kept_indexes_still_declared():
    """正向守卫：不该顺手删掉的索引必须还在。"""
    index_col_sets = {tuple(c.name for c in i.columns) for i in InventoryLog.__table__.indexes}
    assert ('change_date',) in index_col_sets, 'change_date 索引被删了：流水列表按时间倒序分页要用'
    assert ('customer',) in index_col_sets, 'customer 索引被删了：客户维度筛选要用'


def test_migration_creates_and_drops_expected_indexes():
    text = _MIGRATION.read_text(encoding='utf-8')
    assert 'idx_inventory_log_product_type' in text, '迁移里找不到复合索引创建语句'
    assert 'ix_inventory_log_change_type' in text, '迁移里找不到 change_type 单列索引删除语句'
    assert 'ix_inventory_log_product_id' in text, '迁移里找不到 product_id 单列索引删除语句'
    # CONCURRENTLY：生产环境下建/删索引不得锁表（AGENTS §6.1）
    assert text.count('CONCURRENTLY') >= 4, '建/删索引必须全部 CONCURRENTLY'


def test_no_query_filters_by_change_type_alone():
    """结构守卫：不存在「只按 change_type 过滤」的查询，否则复合索引前缀用不上。

    判定口径（刻意窄，避免假阳性）：只看 `where(...)` 调用。若某个 where 的源码里
    出现 `InventoryLog.change_type`，则同一段源码里必须**也**出现
    `InventoryLog.product_id`（= 能用上复合索引前缀）。

    不覆盖的形态（已知且可接受）：
    - 过滤条件被提取成变量后传入（如 inventory_reconcile 的 counts_toward_stock）：
      那条 join 自带 `InventoryLog.product_id == Product.id`，前缀可用；
    - 在 Python 里对已取回的 ORM 对象做 `log.change_type == 'x'` 比较（不是 SQL）。
    """
    offenders: list[str] = []
    for path in _APP_ROOT.rglob('*.py'):
        if 'tests' in path.parts or '__pycache__' in path.parts:
            continue
        source = path.read_text(encoding='utf-8', errors='replace')
        if 'InventoryLog' not in source:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_where = (isinstance(func, ast.Attribute) and func.attr == 'where') or (
                isinstance(func, ast.Name) and func.id == 'where'
            )
            if not is_where:
                continue
            segment = ast.get_source_segment(source, node) or ''
            if 'InventoryLog.change_type' not in segment:
                continue
            if 'InventoryLog.product_id' in segment:
                continue  # 有产品前缀，复合索引可服务
            offenders.append(f'{path.relative_to(_APP_ROOT.parent)}:{node.lineno}')
    assert offenders == [], (
        '以下 where(...) 只按 change_type 过滤（复合索引前缀 product_id 用不上）：\n  '
        + '\n  '.join(sorted(set(offenders)))
    )
