"""迁移 124：外发职责分离码拉平的可移植性与回滚（2026-12-02 审计 hubei H-1）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / 'migrations' / 'versions' / 'pg_standalone_124_flatten_outsource_permissions.py'
)

_CODES = ('outsource_ship', 'outsource_receive', 'outsource_view')


def _load_migration_module():
    spec = importlib.util.spec_from_file_location('migration_124', MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # sqlite 单元测试未建立 Alembic EnvironmentContext 代理；表由 _make_db 显式创建，
    # 这里绕过生产用的 context.is_offline_mode() 探测，迁移 SQL 本身仍完整执行。
    mod.table_exists = lambda _name: True
    return mod


def _make_db(with_parent: bool):
    engine = sa.create_engine('sqlite://')
    conn = engine.connect()
    conn.execute(sa.text(
        'CREATE TABLE permission ('
        ' id INTEGER PRIMARY KEY AUTOINCREMENT,'
        ' code VARCHAR(100) NOT NULL UNIQUE,'
        ' parent_id INTEGER,'
        ' updated_at DATETIME)'
    ))
    parent_id = None
    if with_parent:
        parent_id = conn.execute(sa.text(
            "INSERT INTO permission (code, parent_id) VALUES ('outsource_manage', NULL)"
        )).lastrowid
    for code in _CODES:
        conn.execute(sa.text(
            'INSERT INTO permission (code, parent_id) VALUES (:c, :p)'
        ), {'c': code, 'p': parent_id})
    conn.execute(sa.text(
        "INSERT INTO permission (code, parent_id) VALUES ('outsource_preset_manage', NULL)"
    ))
    return engine, conn, parent_id


def _ops(conn) -> Operations:
    return Operations(MigrationContext.configure(conn))


def _parents(conn) -> dict[str, int | None]:
    rows = conn.execute(sa.text('SELECT code, parent_id FROM permission'))
    return {r[0]: r[1] for r in rows}


def test_upgrade_flattens_only_the_three_codes():
    mod = _load_migration_module()
    engine, conn, _ = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()

        parents = _parents(conn)
        for code in _CODES:
            assert parents[code] is None
        assert parents['outsource_preset_manage'] is None, '无关顶层行不得被改动'
    finally:
        conn.close()
        engine.dispose()


def test_downgrade_restores_parent_when_present():
    mod = _load_migration_module()
    engine, conn, parent_id = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        mod.downgrade()

        parents = _parents(conn)
        for code in _CODES:
            assert parents[code] == parent_id
    finally:
        conn.close()
        engine.dispose()


def test_upgrade_and_downgrade_are_noop_without_parent():
    mod = _load_migration_module()
    engine, conn, _ = _make_db(with_parent=False)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        assert all(_parents(conn)[c] is None for c in _CODES)

        mod.downgrade()
        assert all(_parents(conn)[c] is None for c in _CODES)
    finally:
        conn.close()
        engine.dispose()


def test_upgrade_is_idempotent():
    mod = _load_migration_module()
    engine, conn, _ = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        mod.upgrade()
        assert all(_parents(conn)[c] is None for c in _CODES)
    finally:
        conn.close()
        engine.dispose()
