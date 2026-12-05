"""H-01 回归：备份加密总开关的三处解析口径必须一致（2026-12-05 审计）。

背景
----
启动校验（`core/config.py:258`）用 `.strip().lower() == "true"`，而运行时
（`services/backup/_constants.py:68`）与策略展示（`orchestration/policy_service.py:73`）
只用 `.lower() == 'true'`。

后果：`.env` 里 `BACKUP_ENCRYPTION_ENABLED=true `（**尾部空格**——手工编辑或 NSSM
`AppEnvironmentExtra` 常见）→ 启动校验判 true 并通过，运行时判 **false** →
所有备份（含 `encrypt=true` 请求与每日自动全量）**静默落明文**，仅一条 warning。
运维以为已加密。

本测试锁什么
------------
三处（启动校验 / 运行时 / 策略展示）对同一组带空白的取值必须给出**相同**判定。
不依赖真实 `.env`（用 `monkeypatch.setenv`）。

变异锚点
--------
把 `_constants.py:68` 或 `policy_service.py:73` 的 `.strip()` 删掉，本测试必须变红。
"""
from __future__ import annotations

import importlib
import os

import pytest

#: 同一语义的不同写法；启动校验与运行时必须判定一致。
_TRUTHY = ['true', 'True', 'TRUE', ' true', 'true ', '\ttrue', ' true ', 'true\n']
_FALSY = ['false', 'False', 'FALSE', ' false', 'false ', '0', '', 'yes', 'no', ' truex']


def _reload_constants():
    """重新加载 `_constants`（模块级读取 env，monkeypatch 后需 reload）。"""
    import fastapi_app.services.backup._constants as mod
    return importlib.reload(mod)


def _startup_verdict(raw: str | None) -> bool:
    """复刻 `core/config.py:258` 的启动校验口径。"""
    return (raw or 'false').strip().lower() == 'true'


@pytest.mark.parametrize('raw', _TRUTHY + _FALSY)
def test_runtime_matches_startup_verdict(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    """运行时口径必须与启动校验逐字一致（这是 H-01 的核心）。"""
    monkeypatch.setenv('BACKUP_ENCRYPTION_ENABLED', raw)
    mod = _reload_constants()
    try:
        runtime = mod.BACKUP_ENCRYPTION_ENABLED
        startup = _startup_verdict(raw)
        assert runtime == startup, (
            f'BACKUP_ENCRYPTION_ENABLED={raw!r}：启动校验判 {startup}、'
            f'运行时判 {runtime} —— 口径分叉会让备份静默落明文'
        )
    finally:
        monkeypatch.delenv('BACKUP_ENCRYPTION_ENABLED', raising=False)
        _reload_constants()


@pytest.mark.parametrize('raw', [' true', 'true ', ' true ', 'true\n'])
def test_whitespace_padded_true_is_enabled(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    """带空白的 `true` 必须判为启用（修复前会判 false → 静默明文备份）。"""
    monkeypatch.setenv('BACKUP_ENCRYPTION_ENABLED', raw)
    mod = _reload_constants()
    try:
        assert mod.BACKUP_ENCRYPTION_ENABLED is True, (
            f'{raw!r} 必须判为已启用；判 false 会让所有备份静默落明文'
        )
    finally:
        monkeypatch.delenv('BACKUP_ENCRYPTION_ENABLED', raising=False)
        _reload_constants()


def test_fallback_to_generated_also_strips(monkeypatch: pytest.MonkeyPatch) -> None:
    """`FALLBACK_TO_GENERATED` 同类问题，一并锁住。

    它默认 false 且「显式设 true 仅兼容旧部署」——若尾部空格让它意外变 true，
    会启用「随机密钥无人能找回」的旧行为（P0-1 事故）。
    """
    monkeypatch.setenv('BACKUP_ENCRYPTION_FALLBACK_TO_GENERATED', 'false ')
    mod = _reload_constants()
    try:
        assert mod.BACKUP_ENCRYPTION_FALLBACK_TO_GENERATED is False, (
            "'false ' 必须判 false；误判 true 会启用随机密钥（P0-1 事故）"
        )
    finally:
        monkeypatch.delenv('BACKUP_ENCRYPTION_FALLBACK_TO_GENERATED', raising=False)
        _reload_constants()


def test_policy_service_matches_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """策略页展示的 `encryption_enabled` 必须与运行时一致（否则页面说已加密、实际明文）。

    直接读源码文件（不 import 该模块）——`backup/__init__` 会拉起 `core.config`，
    而后者 `load_dotenv` 在非提权环境读不到 `.env`（ACL）。
    """
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    src = (repo / 'fastapi_app' / 'services' / 'backup' / 'orchestration'
           / 'policy_service.py').read_text(encoding='utf-8')
    line = next(
        ln for ln in src.splitlines()
        if "'encryption_enabled'" in ln and 'os.environ' in ln
    )
    assert '.strip().lower()' in line, (
        f'policy_service 的 encryption_enabled 必须 .strip().lower()：\n{line.strip()}'
    )


def test_default_is_false_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """未声明时默认 false（红线 #4：默认不加密）。"""
    monkeypatch.delenv('BACKUP_ENCRYPTION_ENABLED', raising=False)
    mod = _reload_constants()
    try:
        assert mod.BACKUP_ENCRYPTION_ENABLED is False
    finally:
        _reload_constants()


def test_no_residual_env_leak() -> None:
    """护栏：测试结束后不得把 monkeypatch 的值留在 os.environ（reload 已复原）。"""
    assert os.environ.get('BACKUP_ENCRYPTION_ENABLED') in (None, 'false', 'true'), (
        '测试残留了 BACKUP_ENCRYPTION_ENABLED，会污染后续用例'
    )
