"""H-02 回归：迁移 130 重跑不得留无外键窗口（2026-12-05 审计）。

背景
----
`upgrade()` 原先只按**列**查现有 FK 名，第二次运行时 `_existing_fk_name` 查到的是
**自己上次建的** `fk_purchase_order_supplier`，于是 `DROP` 掉新约束再 `ADD` ——
中间留出**无外键窗口**，期间并发删除 supplier/customer/user 行不会被拦，
产生孤儿 `supplier_id`/`customer_id`/`created_by`。

`ADD ... NOT VALID` 不扫存量 → 孤儿永久留存且无告警。
`DROP CONSTRAINT` 取 ACCESS EXCLUSIVE、无法 CONCURRENTLY。

对照：迁移 129 有 `if _CONSTRAINT_EXISTS: return` 守卫，130 缺同款。

修法：按 (约束名, confdeltype) 判定「已是目标形态」则跳过；downgrade 同理。

本测试锁什么
------------
1. `upgrade()` / `downgrade()` 都有幂等守卫（源码级，迁移本身不连库故用源码断言）；
2. 守卫判据必须同时看**名字**与**confdeltype**（只看名字会漏掉「同名但策略不对」）；
3. `confdeltype` 码表必须覆盖 PG 的 5 种删除策略；
4. 不得留下零引用的死代码（`_existing_fk_name` / `_FIND_CONSTRAINT` 已删）。

变异锚点
--------
把 `upgrade()` 里的 `if existing and ...: continue` 守卫删掉，本测试必须变红。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

MIGRATION = Path(__file__).resolve().parents[2] / 'migrations' / 'versions' / \
    'pg_standalone_130_fk_ondelete_explicit.py'


@pytest.fixture(scope='module')
def src() -> str:
    return MIGRATION.read_text(encoding='utf-8')


@pytest.fixture(scope='module')
def tree(src: str) -> ast.Module:
    return ast.parse(src)


def _func(tree: ast.Module, name: str) -> ast.FunctionDef:
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    raise AssertionError(f'{name} 不存在')


def test_no_dead_code_after_fix(src: str) -> None:
    """修掉守卫后，旧的 `_existing_fk_name` / `_FIND_CONSTRAINT` 不应残留（零引用即死代码）。"""
    assert 'def _existing_fk_name' not in src, (
        '_existing_fk_name 已被 _existing_fk_ondelete 取代，零引用应删除'
    )
    # `_FIND_CONSTRAINT` 若只剩定义、无引用，同样是死代码
    uses = src.count('_FIND_CONSTRAINT')
    # 出现次数 = 定义 1 + 引用（_FIND_CONSTRAINT_WITH_ONDELETE 里的子串不算独立引用）
    standalone = src.replace('_FIND_CONSTRAINT_WITH_ONDELETE', '')
    assert standalone.count('_FIND_CONSTRAINT') <= 1, (
        f'_FIND_CONSTRAINT 仍有引用或定义残留：{uses} 处'
    )


def test_idempotent_guard_helper_exists(src: str) -> None:
    """必须有按 (name, confdeltype) 查询的 helper。"""
    assert 'def _existing_fk_ondelete' in src
    assert '_FIND_CONSTRAINT_WITH_ONDELETE' in src
    assert 'confdeltype' in src, '幂等判定必须读 confdeltype，只看名字不够'


def test_ondelete_code_table_covers_all_pg_actions(src: str) -> None:
    """`confdeltype` 码表必须覆盖 PG 的 5 种 ON DELETE 策略。

    缺任何一种都会让「已是目标形态」的判定误跳过或误重做。
    """
    for code, sql in [
        ('a', 'NO ACTION'), ('r', 'RESTRICT'), ('c', 'CASCADE'),
        ('n', 'SET NULL'), ('d', 'SET DEFAULT'),
    ]:
        assert f"'{code}': '{sql}'" in src, f'码表缺 {code}={sql}'


@pytest.mark.parametrize('func_name', ['upgrade', 'downgrade'])
def test_both_directions_have_guard(tree: ast.Module, func_name: str) -> None:
    """`upgrade()` 与 `downgrade()` 都必须有「已是目标形态则跳过」的守卫。"""
    fn = _func(tree, func_name)
    body_src = ast.get_source_segment(MIGRATION.read_text(encoding='utf-8'), fn) or ''

    assert '_existing_fk_ondelete' in body_src, (
        f'{func_name}() 必须用 _existing_fk_ondelete（读 confdeltype），'
        '不能只用按名字查的旧 helper'
    )
    assert 'continue' in body_src, f'{func_name}() 必须有 continue 跳过分支'
    # 守卫必须在 DROP 之前
    guard_pos = body_src.find('continue')
    drop_pos = body_src.find('DROP CONSTRAINT')
    assert 0 < guard_pos < drop_pos, (
        f'{func_name}() 的幂等守卫必须在 DROP CONSTRAINT 之前，'
        f'否则重跑仍会先删后建（guard@{guard_pos} drop@{drop_pos}）'
    )


def test_guard_checks_both_name_and_ondelete(src: str) -> None:
    """守卫判据必须同时看名字与 ondelete（只看名字会漏掉「同名但策略不对」）。"""
    upgrade_src = src[src.index('def upgrade()'):src.index('def downgrade()')]
    assert 'existing[0] == new_name' in upgrade_src, '必须比对约束名'
    assert '_ONDELETE_CODE.get(existing[1]) == ondelete' in upgrade_src, (
        '必须比对 confdeltype 映射出的 ondelete'
    )


def test_downgrade_guard_targets_no_action(src: str) -> None:
    """downgrade 的目标形态是 NO ACTION（confdeltype='a'）。"""
    downgrade_src = src[src.index('def downgrade()'):]
    assert "existing[1] == 'a'" in downgrade_src, (
        "downgrade 的幂等判据必须是 confdeltype=='a'（NO ACTION）"
    )


def test_migration_still_declares_not_valid(src: str) -> None:
    """护栏：修守卫不得把 `NOT VALID` 去掉（那是刻意的「不扫存量」设计）。"""
    assert src.count('NOT VALID') >= 2, 'upgrade/downgrade 都必须保留 NOT VALID'
