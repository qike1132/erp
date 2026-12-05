"""B-02 回归：破坏性 DDL 扫描器不得被下划线前缀绕过（2026-12-05 审计）。

背景
----
`_DDL_WRAPPER_CALLS` 只收**无下划线**的 `run_concurrently`，而迁移 127/128 实际用的全是
`_run_concurrently` —— 白名单不命中，走 `elif name in _RAW_SQL_CALLS` 落空 → **0 命中**，
破坏性 DDL 棘轮门禁（`test_no_new_destructive_migration_statements`）对这两个迁移恒绿。

实测（修复前）：`scan_source(128)` → `[]`、`scan_source(127)` → `[]`；最小复现同一模板
只改函数名 —— `_run_concurrently` → 0 条 / `run_concurrently` → 1 条。

修复后额外扫出 **6 个文件**（不止 127/128）：106/107/108 三个 2026-11-01 的存量迁移
也用了 `_run_concurrently`，此前**全部逃过门禁**；已按棘轮语义补登记进
`destructive_ddl_baseline.json`（121 → 127 个文件，110 条签名）。

本测试锁什么
------------
1. 私有 helper（`_` 前缀）与公开名等价 —— 下划线不得让门禁失效；
2. `lstrip('_')` 不得造成误配（`run_concurrently_v2` 不能配 `run_concurrently`）；
3. 真实迁移 127/128 必须被扫出（防止有人把基线当「已登记就安全」而删掉扫描）。

变异锚点
--------
把 `_norm_call_name` 改回 `return name`（即退回修复前），本测试必须变红。
"""
from __future__ import annotations

import pytest

from migrations._destructive_scan import (
    _DDL_WRAPPER_CALLS,
    _norm_call_name,
    scan_source,
)

#: 下划线前缀的包装函数必须与白名单里的公开名等价。
_PRIVATE_WRAPPER_TEMPLATE = """
STATEMENTS = ["DROP INDEX CONCURRENTLY IF EXISTS ix_brand_new"]
def {fn}(statements): pass
def upgrade():
    {fn}(STATEMENTS)
"""


@pytest.mark.parametrize('fn', ['run_concurrently', '_run_concurrently', '__run_concurrently'])
def test_underscore_prefix_does_not_bypass_whitelist(fn: str) -> None:
    """`_` 前缀不得让包装函数逃过白名单。"""
    found = scan_source(_PRIVATE_WRAPPER_TEMPLATE.format(fn=fn))
    assert found == ['execute:DROP INDEX CONCURRENTLY IF EXISTS ix_brand_new'], (
        f'{fn} 必须被扫出：下划线前缀是实现细节，不该让破坏性 DDL 门禁失效'
    )


def test_norm_call_name_strips_only_leading_underscores() -> None:
    """只剥前导下划线，其余部分原样保留（防误配）。"""
    assert _norm_call_name('_run_concurrently') == 'run_concurrently'
    assert _norm_call_name('__run_concurrently') == 'run_concurrently'
    assert _norm_call_name('run_concurrently') == 'run_concurrently'
    # 后缀不同不得被归一化到一起
    assert _norm_call_name('run_concurrently_v2') == 'run_concurrently_v2'
    assert _norm_call_name('_run_concurrently_v2') == 'run_concurrently_v2'
    # None 与全下划线
    assert _norm_call_name(None) is None
    assert _norm_call_name('_') == '_'
    assert _norm_call_name('___') == '___'


def test_suffix_variant_is_not_matched_as_whitelist_entry() -> None:
    """`run_concurrently_v2` 不在白名单，必须不被展开（防误扫）。"""
    src = """
STATEMENTS = ["DROP INDEX CONCURRENTLY IF EXISTS ix_should_not_be_scanned"]
def run_concurrently_v2(statements): pass
def upgrade():
    run_concurrently_v2(STATEMENTS)
"""
    assert scan_source(src) == [], (
        '白名单外的函数名不得被展开——否则会把异常文案误判成可执行 SQL'
    )


@pytest.mark.parametrize('migration', [
    'pg_standalone_127_review_20261204_missing_indexes.py',
    'pg_standalone_128_inventory_log_index_review.py',
])
def test_real_migrations_127_128_are_scanned(migration: str) -> None:
    """真实迁移 127/128 必须被扫出（回归护栏：防止基线登记后有人关掉扫描）。"""
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    path = repo / 'migrations' / 'versions' / migration
    found = scan_source(path.read_text(encoding='utf-8'))
    assert found, f'{migration} 必须扫出破坏性 DDL；实际 0 条说明白名单又漏了'
    assert all('DROP INDEX' in s for s in found), found


def test_baseline_covers_the_six_previously_escaped_files() -> None:
    """106/107/108/127/128 + perf_covering_indexes 必须在基线里（补记账的护栏）。

    这 6 个文件此前因 `_run_concurrently` 逃过门禁；补登记后若有人误删基线条目，
    `test_no_new_destructive_migration_statements` 会红——本测试是第二道。
    """
    import json
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    baseline = json.loads(
        (repo / 'migrations' / 'destructive_ddl_baseline.json').read_text(encoding='utf-8')
    )['files']

    expected = {
        'migrations/versions/perf_covering_indexes.py',
        'migrations/versions/pg_standalone_106_align_indexes_with_orm.py',
        'migrations/versions/pg_standalone_107_drop_redundant_and_numbering_idx.py',
        'migrations/versions/pg_standalone_108_drop_legacy_orphan_indexes.py',
        'migrations/versions/pg_standalone_127_review_20261204_missing_indexes.py',
        'migrations/versions/pg_standalone_128_inventory_log_index_review.py',
    }
    missing = expected - set(baseline)
    assert not missing, f'基线缺少这些曾逃过门禁的文件：{sorted(missing)}'


def test_whitelist_entries_are_all_reachable_via_normalisation() -> None:
    """白名单里每个名字经 `_norm_call_name` 后仍是它自己（防归一化把白名单弄坏）。"""
    for name in _DDL_WRAPPER_CALLS:
        assert _norm_call_name(name) == name, f'{name} 归一化后变了：{_norm_call_name(name)}'
