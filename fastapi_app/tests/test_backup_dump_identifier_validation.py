"""B3 回归：重建数据库的标识符校验必须在使用点生效（2026-12-04 审核）。

背景：`_rebuild_database_with_admin` 用 f-string 拼 `DROP/CREATE DATABASE "..."`，
经 **psql 以超级用户** 执行。白名单校验原先只在 `_resolve_db_env` 里——安全属性
依赖「调用方记得先调那个函数」，任何新增调用方绕过它即等于超级用户 SQL 注入。

本测试锁两件事：
1. `assert_safe_pg_identifier` 本身挡住引号/分号/空串/数字开头等注入载荷；
2. `_rebuild_database_with_admin` **自己**会拒（不是靠调用方先校验）。

变异锚点：把 `_rebuild_database_with_admin` 里的两行 assert 删掉，本测试必须变红。
"""
from __future__ import annotations

import inspect

import pytest

from fastapi_app.services.backup.dump import (
    _rebuild_database_with_admin,
    assert_safe_pg_identifier,
)

#: 典型注入载荷 + 边界值，全部必须被拒。
UNSAFE_IDENTIFIERS = [
    'erp_system"; DROP DATABASE erp_system; --',
    "erp_system'",
    'erp;system',
    'erp system',
    'erp-system',
    'erp\\system',
    '1erp_system',       # 数字开头
    '',                  # 空串
    'erp\nsystem',
    'erp$(whoami)',
]

SAFE_IDENTIFIERS = ['erp_system', 'erp_app', '_private', 'a', 'erp123']


@pytest.mark.parametrize('value', UNSAFE_IDENTIFIERS)
def test_unsafe_identifiers_are_rejected(value):
    with pytest.raises(ValueError):
        assert_safe_pg_identifier(value, kind='数据库名')


@pytest.mark.parametrize('value', SAFE_IDENTIFIERS)
def test_safe_identifiers_pass_through(value):
    assert assert_safe_pg_identifier(value, kind='数据库名') == value


@pytest.mark.asyncio
async def test_rebuild_database_validates_at_the_point_of_use():
    """核心断言：校验在 `_rebuild_database_with_admin` 入口，不依赖调用方。

    校验失败抛 ValueError —— 调用方 `restore_database_via_psql` 的
    `except (TimeoutError, OSError, ValueError)` 会把它收敛成 error dict，
    因此**绝不会**走到 psql（这正是要守的行为）。
    """
    with pytest.raises(ValueError):
        await _rebuild_database_with_admin(
            db_host='127.0.0.1',
            db_port='5432',
            admin_user='postgres',
            admin_env={},
            db_user='erp_app',
            db_name='erp"; DROP DATABASE erp_system; --',
        )


@pytest.mark.asyncio
async def test_rebuild_database_rejects_unsafe_role_too():
    """db_user 会内插进 CREATE DATABASE ... OWNER "..."，同样必须拒。"""
    with pytest.raises(ValueError):
        await _rebuild_database_with_admin(
            db_host='127.0.0.1',
            db_port='5432',
            admin_user='postgres',
            admin_env={},
            db_user='erp"app',
            db_name='erp_system',
        )


def test_validation_precedes_any_psql_call():
    """结构断言：校验语句必须出现在函数体最前部（早于 _admin_can_create_database）。"""
    src = inspect.getsource(_rebuild_database_with_admin)
    assert 'assert_safe_pg_identifier' in src, '校验调用被删掉了'
    pos_check = src.index('assert_safe_pg_identifier')
    pos_cap = src.index('_admin_can_create_database')
    assert pos_check < pos_cap, (
        '标识符校验必须早于任何连库/执行动作；当前顺序反了'
    )
