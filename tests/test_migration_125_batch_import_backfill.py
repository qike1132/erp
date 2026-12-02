"""迁移 125：batch_import 回填的可移植性与幂等性（2026-12-02 审计 S-01）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / 'migrations' / 'versions' / 'pg_standalone_125_backfill_batch_import.py'
)


def _load_migration_module():
    spec = importlib.util.spec_from_file_location('migration_125', MIGRATION_PATH)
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
        ' name VARCHAR(100) NOT NULL,'
        ' code VARCHAR(100) NOT NULL UNIQUE,'
        ' parent_id INTEGER,'
        ' section VARCHAR(50),'
        ' section_name VARCHAR(100),'
        ' sort_order INTEGER DEFAULT 0,'
        ' is_nav BOOLEAN DEFAULT 0,'
        ' updated_at DATETIME)'
    ))
    conn.execute(sa.text(
        'CREATE TABLE user_permission ('
        ' user_id INTEGER NOT NULL,'
        ' permission_id INTEGER NOT NULL,'
        ' PRIMARY KEY (user_id, permission_id))'
    ))
    if with_parent:
        conn.execute(sa.text(
            "INSERT INTO permission (name, code, parent_id, section, section_name, sort_order, is_nav)"
            " VALUES ('批次号查询', 'batch_manage', NULL, 'core', '核心业务', 34, 1)"
        ))
    return engine, conn


def _ops(conn) -> Operations:
    return Operations(MigrationContext.configure(conn))


def _rows(conn):
    return list(conn.execute(sa.text(
        'SELECT code, parent_id, section, section_name, sort_order FROM permission'
        ' WHERE code = :c'
    ), {'c': 'batch_import'}))


def test_upgrade_backfills_child_when_parent_exists():
    mod = _load_migration_module()
    engine, conn = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()

        rows = _rows(conn)
        assert len(rows) == 1
        parent_id = conn.execute(sa.text(
            "SELECT id FROM permission WHERE code = 'batch_manage'"
        )).scalar_one()
        assert rows[0][1] == parent_id
        assert rows[0][2] == 'core'
        assert rows[0][3] == '核心业务'
        assert rows[0][4] == 35
    finally:
        conn.close()
        engine.dispose()


def test_upgrade_is_noop_when_parent_missing():
    mod = _load_migration_module()
    engine, conn = _make_db(with_parent=False)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        assert _rows(conn) == []
    finally:
        conn.close()
        engine.dispose()


def test_upgrade_is_idempotent():
    mod = _load_migration_module()
    engine, conn = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        mod.upgrade()
        assert len(_rows(conn)) == 1
    finally:
        conn.close()
        engine.dispose()


def test_downgrade_keeps_row_with_user_grant():
    mod = _load_migration_module()
    engine, conn = _make_db(with_parent=True)
    try:
        mod.op = _ops(conn)
        mod.upgrade()
        child_id = conn.execute(sa.text(
            "SELECT id FROM permission WHERE code = 'batch_import'"
        )).scalar_one()
        conn.execute(sa.text(
            'INSERT INTO user_permission (user_id, permission_id) VALUES (1, :p)'
        ), {'p': child_id})

        mod.downgrade()
        assert len(_rows(conn)) == 1, '仍有授权绑定时 downgrade 不得删行'

        conn.execute(sa.text('DELETE FROM user_permission'))
        mod.downgrade()
        assert _rows(conn) == []
    finally:
        conn.close()
        engine.dispose()
