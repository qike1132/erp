"""D8 回归：结构漂移脚本的解析与判定（2026-12-04 审核）。

脚本的价值在于「能发现真实缺口而不误报」。误报比漏报更致命——一旦天天红，
就没人再看它。所以这里锁住两件容易被写坏的事：

1. 迁移里的三种建表写法都必须被识别（alembic ``create_table`` /
   包装器 ``create_table_if_absent`` / 原生 SQL ``CREATE TABLE IF NOT EXISTS``）；
2. ``Drift.any()`` 的语义：只有「缺表/缺列/缺索引」才算失败，
   「多余索引」只是提示，不应让检查变红。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'check_schema_drift.py'


def _load_module():
    import sys

    name = 'check_schema_drift_under_test'
    spec = importlib.util.spec_from_file_location(name, _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclass 装饰器在 exec 期需要模块已注册到 sys.modules（否则取不到 __dict__）
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_script_exists():
    assert _SCRIPT.is_file(), f'缺少 {_SCRIPT}'


def test_migration_scan_detects_all_three_create_styles(tmp_path, monkeypatch):
    mod = _load_module()

    # 脚本按 <PROJECT_ROOT>/migrations/versions 找迁移
    versions = tmp_path / 'migrations' / 'versions'
    versions.mkdir(parents=True)
    (versions / 'a.py').write_text(
        "op.create_table('t_alembic', sa.Column('id', sa.Integer))\n",
        encoding='utf-8',
    )
    (versions / 'b.py').write_text(
        "create_table_if_absent('t_wrapper', [sa.Column('id', sa.Integer)])\n",
        encoding='utf-8',
    )
    (versions / 'c.py').write_text(
        "op.execute('CREATE TABLE IF NOT EXISTS t_raw (id integer);')\n",
        encoding='utf-8',
    )
    monkeypatch.setattr(mod, 'PROJECT_ROOT', str(tmp_path))

    tables, _columns = mod._migration_expectations()
    assert {'t_alembic', 't_wrapper', 't_raw'} <= tables, tables


def test_drift_any_ignores_extra_indexes():
    mod = _load_module()
    drift = mod.Drift(extra_indexes=['order.idx_something'])
    assert drift.any() is False, '多余索引只是提示，不应让门禁变红'

    drift2 = mod.Drift(missing_columns=['order.foo'])
    assert drift2.any() is True


def test_drift_dump_mentions_missing_items():
    mod = _load_module()
    text = mod.Drift(missing_tables=['x'], missing_columns=['y.z']).dump()
    assert '缺失表' in text and '缺失列' in text
    assert '（无差异）' in mod.Drift().dump()
