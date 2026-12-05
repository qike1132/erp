"""pg_standalone_127（2026-12-04 审核 D1/D2/D3）的静态守卫。

不连库（本机 .env 受 ACL 保护，非提权跑不了 DB 用例，见 AGENTS §4），
只锁三件在评审里真正会被破坏的事：

1. 迁移接线正确（revision / down_revision 指向 126，单 head 由
   scripts/check_alembic_heads.py 把关）；
2. 三条索引**都是** `CREATE INDEX CONCURRENTLY IF NOT EXISTS`
   —— 少了 CONCURRENTLY 会在 26 万行表上锁表；少了 IF NOT EXISTS 重放会炸；
3. ORM 侧声明与迁移同名同列（否则下一次「索引对齐」迁移会把它们再删一遍，
   这正是 D3 的成因）。
"""
from __future__ import annotations

import re

import migrations.versions.pg_standalone_127_review_20261204_missing_indexes as mig
from fastapi_app.shared_models import PurchaseOrder, StockReturn


def test_migration_wiring():
    assert mig.revision == 'pg_standalone_127_review_20261204_missing_indexes'
    assert mig.down_revision == 'pg_standalone_126_finished_stock_remark_manage'


def test_all_creates_are_concurrent_and_idempotent():
    assert len(mig.CREATE_STATEMENTS) == 3
    for ddl in mig.CREATE_STATEMENTS:
        assert 'CREATE INDEX CONCURRENTLY IF NOT EXISTS' in ddl, ddl
    # 每条都必须带表名，避免漏写 ON 变成语法错误
    for ddl in mig.CREATE_STATEMENTS:
        assert re.search(r'\bON\s+\w+', ddl), ddl


def test_downgrade_drops_the_same_three_indexes():
    created = {re.search(r'IF NOT EXISTS (\w+)', d).group(1) for d in mig.CREATE_STATEMENTS}
    dropped = {re.search(r'IF EXISTS (\w+)', d).group(1) for d in mig.DROP_STATEMENTS}
    assert created == dropped, f'upgrade 建的与 downgrade 删的不一致：{created} vs {dropped}'


def test_orm_declares_the_two_model_owned_indexes():
    """D2/D3 的索引必须在 ORM 里声明，否则会被下次索引对齐迁移删掉。"""
    stock_return_idx = {i.name for i in StockReturn.__table__.indexes}
    assert 'idx_stockreturn_status_date' in stock_return_idx

    po_idx = {i.name: i for i in PurchaseOrder.__table__.indexes}
    assert 'idx_purchase_order_source_ids_gin' in po_idx
    gin = po_idx['idx_purchase_order_source_ids_gin']
    assert gin.dialect_options['postgresql'].get('using') == 'gin'


def test_status_date_index_column_order_matches_query():
    """D2：列序必须是 (status, return_date DESC, id) —— 与默认查询的
    WHERE status='active' + ORDER BY return_date DESC, id DESC 对齐。"""
    idx = next(
        i for i in StockReturn.__table__.indexes
        if i.name == 'idx_stockreturn_status_date'
    )
    rendered = str(idx.expressions[0])
    # SQLAlchemy 会把 desc(column) 渲染成 column DESC
    cols = [str(e) for e in idx.expressions]
    assert cols[0] == 'stock_return.status', cols
    assert 'DESC' in cols[1].upper(), cols
    assert cols[2] == 'stock_return.id', cols
    assert rendered  # 防未使用告警
