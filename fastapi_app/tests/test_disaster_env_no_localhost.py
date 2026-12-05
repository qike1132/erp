"""M-20 回归：灾备件 `config/.env.production` 不得用 `localhost` 或空 DB URL（2026-12-05 审计）。

背景
----
`config/.env.production` 是随加密备份包分发的**灾备件**（被 `.gitignore:256` 忽略，
不入库 → **没有门禁能拦它**）。它有两处会让灾备恢复失败：

1. **Redis 用 `localhost`**：Windows 上 `localhost` 优先解析 `::1`，而 Redis 只 bind
   IPv4 → 连 `::1` 超时。这正是历史上「备份通道 fail-closed 永久被拒」的真凶
   （`.env.example:6-9` 与 `core/config.py:373-377` 已为此把默认值改成 `127.0.0.1`，
   但这份灾备件没跟上）。
2. **`ASYNC_DATABASE_URL=` / `DATABASE_URL=` 是空值**：pydantic-settings 会把空值读成
   `''` **覆盖** `DB_*` 兜底拼接 → `Could not parse SQLAlchemy URL`（启动即崩）。
   Z7 已在隔离目录实测复现。

修法与 `deploy/install_package.ps1:303-304` 的做法一致：Redis 改 `127.0.0.1`、
删掉两个空 DB URL 整行。

本测试锁什么
------------
该文件不入库，所以只能靠测试守住：扫它的 `localhost` 与空 DB URL。

变异锚点
--------
把任一 `127.0.0.1` 改回 `localhost`，或加回 `DATABASE_URL=` 空行，本测试必须变红。
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DISASTER_ENV = REPO / 'config' / '.env.production'

REDIS_KEYS = ('REDIS_URL', 'REDIS_CACHE_URL', 'REDIS_BROKER_URL', 'REDIS_RESULT_URL')
DB_URL_KEYS = ('ASYNC_DATABASE_URL', 'DATABASE_URL')


@pytest.fixture(scope='module')
def lines() -> list[str]:
    if not DISASTER_ENV.exists():
        pytest.skip('config/.env.production 不存在（灾备件不入库，CI 上通常没有）')
    return DISASTER_ENV.read_text(encoding='utf-8').splitlines()


def _value_of(lines: list[str], key: str) -> str | None:
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith(f'{key}='):
            return stripped.split('=', 1)[1]
    return None


@pytest.mark.parametrize('key', REDIS_KEYS)
def test_redis_uses_loopback_ip_not_localhost(lines: list[str], key: str) -> None:
    """Redis URL 必须是 `127.0.0.1`，不能是 `localhost`。

    `localhost` 在 Windows 优先解析 `::1`，Redis 只 bind IPv4 → 连 `::1` 超时，
    备份通道 fail-closed 永久被拒（历史事故）。
    """
    value = _value_of(lines, key)
    assert value is not None, f'{key} 缺失'
    assert 'localhost' not in value, (
        f'{key}={value!r} 用了 localhost —— Windows 上会解析成 ::1，'
        'Redis 只 bind IPv4 → 连接超时、备份通道 fail-closed 永久被拒。'
        '必须用 127.0.0.1。'
    )
    assert '127.0.0.1' in value, f'{key}={value!r} 应指向 127.0.0.1'


@pytest.mark.parametrize('key', DB_URL_KEYS)
def test_no_empty_db_url(lines: list[str], key: str) -> None:
    """`ASYNC_DATABASE_URL` / `DATABASE_URL` 不得是空值。

    空值会被 pydantic-settings 读成 `''` **覆盖** `DB_*` 兜底拼接 →
    `Could not parse SQLAlchemy URL`，启动即崩。要么给完整 URL，要么整行删掉。
    """
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith(f'{key}='):
            value = stripped.split('=', 1)[1]
            assert value.strip(), (
                f'{key}= 是空值 —— pydantic-settings 会读成 "" 覆盖 DB_* 兜底拼接，'
                '启动即崩（Could not parse SQLAlchemy URL）。'
                '要么给完整 URL，要么整行删掉让 DB_* 兜底生效。'
            )


#: **连接类**键 —— `localhost` 会解析成 `::1`，而 PG/Redis 只 bind IPv4 → 超时。
#: 只管这些；`CORS_ORIGINS` / `ALLOWED_HOSTS` 含 `localhost` 是**正确的**
#: （浏览器来源/Host 头就该认 localhost），`BACKUP_TEST_DB_HOST` 是演练专用。
CONNECTION_KEYS = (
    'DB_HOST',
    'REDIS_HOST',
    'REDIS_URL', 'REDIS_CACHE_URL', 'REDIS_BROKER_URL', 'REDIS_RESULT_URL',
    'LIMITER_STORAGE_URI',
    'ASYNC_DATABASE_REPLICA_URL',
    'BACKUP_TEST_DB_HOST',
)


def test_no_localhost_in_connection_keys(lines: list[str]) -> None:
    """连接类键不得用 `localhost`。

    Windows 上 `localhost` 优先解析 `::1`，而 PG/Redis 只 bind IPv4 → 连 `::1`
    超时。历史事故：备份通道 fail-closed 永久被拒。

    **不**检查 `CORS_ORIGINS` / `ALLOWED_HOSTS` —— 那两个含 `localhost` 是对的
    （浏览器来源与 Host 头本就该认 localhost）。
    """
    offenders = []
    for key in CONNECTION_KEYS:
        value = _value_of(lines, key)
        if value is None:
            continue
        if 'localhost' in value:
            offenders.append(f'{key}={value!r}')
    assert not offenders, (
        '以下连接类键用了 localhost（Windows 上解析成 ::1，PG/Redis 只 bind IPv4 → 超时）：\n'
        + '\n'.join(f'  {o}' for o in offenders)
    )


def test_cors_and_allowed_hosts_may_keep_localhost(lines: list[str]) -> None:
    """护栏：`CORS_ORIGINS` / `ALLOWED_HOSTS` 允许含 localhost（别误收窄）。

    浏览器来源与 Host 头本就该认 localhost；把它们改成 127.0.0.1 会让本机
    浏览器访问被 CORS/Host 校验拒绝。
    """
    for key in ('CORS_ORIGINS', 'ALLOWED_HOSTS'):
        value = _value_of(lines, key)
        if value is None:
            continue
        assert 'localhost' in value or '127.0.0.1' in value, (
            f'{key}={value!r} 既不含 localhost 也不含 127.0.0.1 —— 本机浏览器访问会被拒'
        )
