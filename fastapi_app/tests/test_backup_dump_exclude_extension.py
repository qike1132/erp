"""B-01 回归：pg_dump 必须排除非 trusted 扩展，否则还原会被超级用户权限挡住（2026-12-05 审计）。

背景
----
`pg_dump` 默认把 `CREATE EXTENSION` 写进 dump。而还原路径（生产 `restore_database`
与演练 `recovery_test_service._psql_import`）都用 `DB_USER`（最小权限、非超级用户）
+ `--single-transaction -v ON_ERROR_STOP=1`——`pg_stat_statements` 等**非 trusted** 扩展
只有超级用户能建，该语句失败即**整个导入中止**。

实测（2026-12-05 只读取证）：三次恢复演练全部 `overall_success: false`，错误
`psql rc=3: 创建扩展 "pg_stat_statements" 权限不够（只有超级用户能创建扩展）`；
生产库 `pg_extension` 确有 `pg_stat_statements 1.12`；`erp_app` 的 `rolsuper=f`
（`rolcreatedb=t`）→ 无法建该扩展。生产还原与演练用同一账号同一参数，故**生产还原
会在同一处失败**——备份从未被证明可还原。

修法：dump 参数加 `--exclude-extension=pg_stat_statements`（PG 18.3 已确认支持）。

本测试锁什么
------------
`run_pg_dump` 构造的 `pg_dump_args` 必须含 `--exclude-extension=pg_stat_statements`。
不依赖真实 pg_dump（不连库、不落盘），只断言参数构造。

变异锚点
--------
把 `dump.py` 里那一条 `--exclude-extension=pg_stat_statements` 删掉，本测试必须变红。
"""
from __future__ import annotations

import inspect

from fastapi_app.services.backup import dump


def _pg_dump_args_source() -> str:
    """取 `run_pg_dump` 的源码（去注释），用于断言参数构造。"""
    src = inspect.getsource(dump.run_pg_dump)
    # 去掉注释行，避免「注释里写了就算」这种假绿
    lines = [
        ln for ln in src.splitlines()
        if not ln.strip().startswith('#')
    ]
    return '\n'.join(lines)


def test_pg_dump_excludes_pg_stat_statements() -> None:
    """`pg_dump_args` 必须排除 pg_stat_statements。"""
    src = _pg_dump_args_source()
    assert '--exclude-extension=pg_stat_statements' in src, (
        'pg_dump 必须排除 pg_stat_statements：还原用非超级用户账号，'
        '该扩展的 CREATE EXTENSION 会让整个导入中止（ON_ERROR_STOP=1）'
    )


def test_pg_dump_keeps_no_owner_and_no_privileges() -> None:
    """排除扩展不得挤掉既有的 `--no-owner` / `--no-privileges`（回归护栏）。"""
    src = _pg_dump_args_source()
    assert "'--no-owner'" in src or '"--no-owner"' in src
    assert "'--no-privileges'" in src or '"--no-privileges"' in src


def test_pg_dump_args_are_a_list_literal_in_order() -> None:
    """排除项必须与 `--no-owner`/`--no-privileges` 同在 `pg_dump_args` 列表里。

    防止有人把排除项写到 `if snapshot_id:` 分支或别处，导致无快照路径漏掉。
    """
    src = _pg_dump_args_source()
    # 定位 pg_dump_args 列表字面量的范围
    start = src.index('pg_dump_args = [')
    end = src.index(']', start)
    block = src[start:end]
    assert '--exclude-extension=pg_stat_statements' in block, (
        '排除项必须在 pg_dump_args 列表字面量内（与 --no-owner 同级），'
        '不能放进条件分支——否则某些调用路径会漏掉它'
    )


def test_exclude_option_is_supported_by_installed_pg_dump() -> None:
    """本机 pg_dump 必须支持 `--exclude-extension`（PG 17+）。

    这是「修法可行」的前提：本仓 pg_dump 由 `resolve_pg_tool` 解析，
    若装的是 PG 16 及更早（无该选项），加了参数会让每次备份直接失败。
    """
    import subprocess  # nosec B404 — 仅用于跑 `pg_dump --help`（只读、无外部输入）

    from fastapi_app.services.backup.dump import resolve_pg_tool

    tool = resolve_pg_tool('pg_dump')
    try:
        out = subprocess.run(  # nosec B603 — 参数是本仓 resolve_pg_tool 解析出的固定可执行文件 + 固定 `--help`，无用户输入
            [tool, '--help'], capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover - 环境缺 pg_dump
        import pytest
        pytest.skip(f'pg_dump 不可用，跳过：{exc}')

    assert '--exclude-extension' in out.stdout, (
        f'本机 pg_dump（{tool}）不支持 --exclude-extension；'
        '需 PG 17+，否则排除项会让每次备份失败'
    )
