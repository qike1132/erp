"""非 PG 后端的「PG-only 索引摘除」守卫（2026-12-05 CI 回归）。

背景：`shared_models/__init__.py` 在 SQLite 等非 PG 连接上，create_all 前会把
PG 专用表达式索引摘掉（SQLite 没有 `split_part`，也不认 `::` 转换）。原先只按
名字后缀 `_no_date_seq` 判定；D3 把 `idx_purchase_order_source_ids_gin`
（`((source_order_ids::jsonb))`）声明进 ORM 后，SQLite 整批建表报
`unrecognized token: ":"` —— 这正是 CI 的红灯。

本测试守住两件事：
1. 判据必须覆盖「名字后缀」与「表达式含 `::`」两种；
2. GIN 索引（含 `::`）在非 PG 上会被摘除、在 PG 上不会（不能误摘真实 PG 建表）。
"""
from __future__ import annotations

from sqlalchemy import Column, Index, Integer, MetaData, Table, text

from fastapi_app import shared_models as sm


def _fake_index(name: str, expr: str) -> Index:
    md = MetaData()
    table = Table('t_demo', md, Column('id', Integer, primary_key=True))
    index = Index(name, text(expr))
    index.table = table  # 仅用于取 expressions，不参与建表
    return index


class _Dialect:
    def __init__(self, name: str):
        self.name = name


class _Conn:
    def __init__(self, name: str):
        self.dialect = _Dialect(name)


def test_suffix_and_expression_are_both_detected():
    assert sm._is_pg_only_index(_fake_index('idx_x_no_date_seq', 'order_no')) is True
    assert sm._is_pg_only_index(_fake_index('idx_po_source_ids_gin', 'a')) is True
    assert sm._is_pg_only_index(
        _fake_index('idx_po_source_ids_expr', '(source_order_ids::jsonb)')
    ) is True, '表达式里含 :: 转换的索引也必须摘除'


def test_normal_indexes_are_kept():
    assert sm._is_pg_only_index(_fake_index('idx_plain', 'a')) is False


def test_stash_only_on_non_pg():
    md = MetaData()
    table = Table('t_stash', md, Column('id', Integer, primary_key=True))
    idx = Index('idx_demo_gin', text('(id::jsonb)'))
    idx.table = table
    table.indexes.add(idx)

    sm._stash_pg_only_indexes_for(_Conn('postgresql'), [table])
    assert idx in table.indexes, 'PG 连接不得摘除索引'

    sm._stash_pg_only_indexes_for(_Conn('sqlite'), [table])
    assert idx not in table.indexes, 'SQLite 连接必须摘除 PG-only 索引'

    sm._restore_pg_only_indexes_for(_Conn('sqlite'))
    assert idx in table.indexes, '建表后必须恢复，避免污染后续 PG 建表'
