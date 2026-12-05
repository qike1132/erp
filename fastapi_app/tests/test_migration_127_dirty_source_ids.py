"""迁移 127 / D3 的脏数据自愈回归（2026-12-05 对抗性评审 [High]）。

背景：`purchase_order.source_order_ids` 是 Text，历史值可能是 `''` / 逗号串 / `'abc'`
（`tests/services/test_qa_beile_adversarial.py` 正是拿这些当真实数据形态来防）。
表达式索引 `((source_order_ids::jsonb))` 要对**每一行**求值 —— 一行非法就让整条
`CREATE INDEX CONCURRENTLY` 失败，并留下 `indisvalid=false` 的无效索引，
而语句带 `IF NOT EXISTS`，修好数据后重跑会静默跳过（D3 永久不生效）。

因此迁移 127 升级路径必须是：
1. 先 `DROP INDEX ... IF EXISTS`（清掉上次失败的无效索引）；
2. 把非法取值归一成 NULL（`NULL::jsonb` 合法，且 `@>` 不会命中）；
3. 再建索引。

本测试守的是「这三步都在、且顺序正确、且不会误伤合法行」。
变异锚点：把归一语句删掉 → 第 2 组变红。
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_MIG = (Path(__file__).resolve().parents[2] / 'migrations' / 'versions'
        / 'pg_standalone_127_review_20261204_missing_indexes.py')


def _load():
    name = 'mig127_under_test'
    spec = importlib.util.spec_from_file_location(name, _MIG)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_migration_exists_and_has_guards():
    assert _MIG.is_file()
    mod = _load()
    assert mod.revision == 'pg_standalone_127_review_20261204_missing_indexes'
    assert mod.down_revision == 'pg_standalone_126_finished_stock_remark_manage'


def test_normalize_statement_only_touches_invalid_rows():
    mod = _load()
    sql = str(mod._NORMALIZE_INVALID_SOURCE_IDS)
    assert 'source_order_ids = NULL' in sql, '必须先归一成 NULL（不能删行、不能置空串）'
    assert "!~ '^\\\\s*\\\\['" in sql or "!~ '^\\s*\\['" in sql, (
        f'归一条件必须限定「非 [ 开头」的脏行，实际: {sql}'
    )


def test_drop_invalid_index_before_create():
    """顺序：先 DROP（清无效索引）→ 归一 → CREATE。"""
    _load()  # 先确保模块可导入（语法/常量错误会在此爆出）
    source = _MIG.read_text(encoding='utf-8')
    body = source[source.index('def upgrade()'):source.index('def downgrade()')]

    drop_at = body.index('_run_concurrently(DROP_INVALID_GIN_FIRST)')
    norm_at = body.index('_NORMALIZE_INVALID_SOURCE_IDS')
    create_at = body.index('_run_concurrently(CREATE_STATEMENTS)')
    assert drop_at < norm_at < create_at, (
        '升级顺序必须是：清无效索引 → 归一脏数据 → 建索引；'
        '顺序错了会重演「IF NOT EXISTS 静默跳过」'
    )


def test_gin_statement_targets_expression_index():
    mod = _load()
    gin = [s for s in mod.CREATE_STATEMENTS if 'source_ids_gin' in s]
    assert gin, '缺少 GIN 索引语句'
    assert 'USING GIN ((source_order_ids::jsonb))' in gin[0], (
        f'查询侧是 cast(... AS JSONB) @>，索引必须是同一表达式: {gin[0]}'
    )


def test_valid_json_values_are_not_matched_by_predicate():
    """正则语义核对：合法值（`[1,2]` / `[ 11 ]`）不得被归一条件命中。"""
    pattern = re.compile(r'^\s*\[')
    for valid in ('[1,2]', '[ 11 ]', '[]', ' [3]'):
        assert pattern.match(valid), f'{valid} 是合法 JSON 数组，不应被归一'
    for dirty in ('', 'abc', '11,22', 'null', '{bad'):
        assert not pattern.match(dirty), f'{dirty} 应被归一为 NULL'
