"""补齐 2026-12-04 代码审核发现的三个缺失索引（D1/D2/D3）

背景
----
1) **D1 audit_log**：模型注释（shared_models/audit_log.py:21-25）以「纯追加表、
   无任何 SELECT 查询路径」为由，在 pg_standalone_106/108 删光了该表全部索引。
   但保留任务 `tasks/audit_retention_task.py` 自己就有三条读路径：
     - 导出归档：`WHERE created_at >= :ms AND created_at < :me AND id > :cursor
        ORDER BY id LIMIT :batch`（L102-107）
     - 按月计数：`SELECT count(*) ... WHERE created_at >= :ms AND < :me`（L131-133）
     - 按月 GROUP BY（L151）
   26 万行规模下每天 03:00 全表扫。补 `(created_at, id)` 覆盖这三条，
   并只补这一个——不做「把所有读场景都建索引」式的过度补偿。

2) **D2 stock_return**：列表主路径
   `WHERE status = 'active' ORDER BY return_date DESC, id DESC`
   （services/stock_inventory_service.py:295/326）。原有的两个复合索引
   `(product_id, return_date)` / `(customer, return_date)` 前导列不是
   return_date，服务不了该排序；status 也无索引。补
   `(status, return_date DESC, id)` 与查询谓词/排序完全对齐。

3) **D3 purchase_order.source_order_ids**：`idx_purchase_order_source_ids_gin`
   由 pg_standalone_017 建立，又被 pg_standalone_054（L479）在「与 ORM 对齐」
   时删除；而代码持续对它做 JSONB 包含查询：
     - services/purchase_order_generate.py:787
     - services/purchase_order_idempotency.py:126
     - services/purchase_order_crud.py:1186
     - services/purchase/_unprocessed.py:71
   列是 Text，查询用 `cast(col, JSONB).op('@>')`，故恢复的是**表达式索引**
   `((source_order_ids::jsonb))`（与 017 的原定义一致，不是普通列索引）。

安全说明
----
三条全部 `CREATE INDEX CONCURRENTLY IF NOT EXISTS`（事务外执行，不锁表；
已存在则 no-op）。空库重放时由 base_schema_absent() 短路。

Review 注意
----
ORM 侧同步在 `__table_args__` 声明了 `idx_stockreturn_status_date` 与
`idx_purchase_order_source_ids_gin`，避免下次索引对齐迁移又把它们删掉。
audit_log 的 `idx_audit_created_id` 刻意**不**写进模型：该表模型注释明确
「不为读路径建索引」，写成纯 DDL 更诚实（模型加索引会被 autogenerate 当作
结构声明，反而与注释冲突）。

Revision ID: pg_standalone_127_review_20261204_missing_indexes
Revises: pg_standalone_126_finished_stock_remark_manage
Create Date: 2026-12-04
"""
from alembic import context, op
from sqlalchemy import text

from migrations._legacy_base_guard import base_schema_absent

revision = 'pg_standalone_127_review_20261204_missing_indexes'
down_revision = 'pg_standalone_126_finished_stock_remark_manage'
branch_labels = None
depends_on = None

#: 建立顺序无关；逐条 CONCURRENTLY 以减少对在用业务的影响。
CREATE_STATEMENTS = [
    # D1：覆盖归档导出（created_at 区间 + id 游标）与按月 count(*)
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_audit_created_id '
    'ON audit_log (created_at, id)',
    # D2：与列表默认查询的 WHERE/ORDER BY 完全对齐
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_stockreturn_status_date '
    'ON stock_return (status, return_date DESC, id)',
    # D3：表达式索引（列是 Text，查询走 cast(... AS JSONB) @>）
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_purchase_order_source_ids_gin '
    'ON purchase_order USING GIN ((source_order_ids::jsonb))',
]

DROP_STATEMENTS = [
    'DROP INDEX CONCURRENTLY IF EXISTS idx_audit_created_id',
    'DROP INDEX CONCURRENTLY IF EXISTS idx_stockreturn_status_date',
    'DROP INDEX CONCURRENTLY IF EXISTS idx_purchase_order_source_ids_gin',
]


def _run_concurrently(statements) -> None:
    """CONCURRENTLY 语句必须在事务外执行（offline 模式直接输出 SQL）。"""
    if context.is_offline_mode():
        for ddl in statements:
            op.execute(text(ddl))
        return
    with op.get_context().autocommit_block():
        for ddl in statements:
            op.execute(text(ddl))


def upgrade() -> None:
    # 空库守卫：基础 schema 尚未建出（pg_standalone_001 之前）时整条增量迁移空转
    if base_schema_absent():
        return
    _run_concurrently(CREATE_STATEMENTS)


def downgrade() -> None:
    if base_schema_absent():
        return
    _run_concurrently(DROP_STATEMENTS)
