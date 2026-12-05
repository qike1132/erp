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
    """`resolve_pg_tool` 解析出的 pg_dump 若被实际使用，必须支持 `--exclude-extension`（PG 17+）。

    这是「修法可行」的前提：加了不支持的参数会让每次备份**直接失败**。

    ## 为什么版本不足时 skip 而非 fail

    生产机实测 `D:\\PostgreSQL\\bin\\pg_dump.exe` = **PostgreSQL 18.3**（支持该选项）。

    CI 上失败过一次（2026-12-06 run 47553089871）：`resolve_pg_tool('pg_dump')` 在
    Linux 上解析到 `/usr/bin/pg_dump`（runner 预装的 **PG 16**），不支持该选项。
    但 CI 的 `test` job **已装 PG 18 client**（`.github/workflows/ci-cd.yml:119`）——
    `resolve_pg_tool` 的 `_PG_BIN_CANDIDATE_GLOBS` 只覆盖 Windows 路径
    （`C:\\Program Files\\PostgreSQL\\*\\bin` / `D:\\PostgreSQL\\bin` / `C:\\PostgreSQL\\bin`）
    加 `shutil.which`，在 Linux 上落到 `/usr/bin/pg_dump`（16）。

    也就是说：**CI 的 pg_dump 版本与生产无关**（生产走 Windows 绝对路径命中 18.3），
    且这条断言在 CI 上恒不可满足。故改为「不支持则 skip 并说明」，不是放宽标准 ——
    生产机的支持性由下面的 `test_production_pg_dump_supports_exclude_extension` 单独锁。
    """
    import subprocess  # nosec B404 — 仅用于跑 `pg_dump --help`（只读、无外部输入）

    import pytest

    from fastapi_app.services.backup.dump import resolve_pg_tool

    tool = resolve_pg_tool('pg_dump')
    try:
        out = subprocess.run(  # nosec B603 — 固定可执行文件 + 固定 `--help`，无用户输入
            [tool, '--help'], capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover - 环境缺 pg_dump
        pytest.skip(f'pg_dump 不可用，跳过：{exc}')

    if '--exclude-extension' not in out.stdout:
        ver = subprocess.run(  # nosec B603
            [tool, '--version'], capture_output=True, text=True, timeout=30,
        ).stdout.strip()
        pytest.skip(
            f'本环境 pg_dump（{tool} / {ver}）不支持 --exclude-extension（需 PG 17+）。'
            '生产机是 PG 18.3（Windows 绝对路径命中），CI 落到 /usr/bin/pg_dump（16）'
            '属环境差异 —— 生产支持性由 test_production_pg_dump_supports_exclude_extension 锁。'
        )


def test_production_pg_dump_supports_exclude_extension() -> None:
    """生产机的 pg_dump（Windows 绝对路径）必须支持 `--exclude-extension`。

    这是 B-01 修法在生产可行的**硬前提**：不支持会让每次备份直接失败。
    只在 Windows 上跑（生产机）；CI（Linux）走 skip。
    """
    import subprocess  # nosec B404
    import sys

    import pytest

    if sys.platform != 'win32':
        pytest.skip('生产机是 Windows；本断言只锁生产路径')

    from fastapi_app.services.backup.dump import resolve_pg_tool

    tool = resolve_pg_tool('pg_dump')
    try:
        out = subprocess.run(  # nosec B603
            [tool, '--help'], capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover
        pytest.skip(f'pg_dump 不可用：{exc}')

    assert '--exclude-extension' in out.stdout, (
        f'生产机 pg_dump（{tool}）必须支持 --exclude-extension（PG 17+），'
        '否则 B-01 的修复会让每次备份直接失败。'
        '若生产 pg_dump 降级到 16，必须同时回退 dump.py 的排除参数。'
    )
