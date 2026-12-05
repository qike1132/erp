"""inventory_log 索引治理：补产品×类型复合索引，删两个低效单列索引（D11）

背景（2026-12-04 代码审核）
--------------------------
`inventory_log` 的读路径全是「按产品 + 按变化类型聚合」：

- `services/stock_inventory_service.py:609-614`：
  `WHERE change_type IN (...) AND product_id = :pid` → `SUM(change_quantity)`
- 同文件 `:639-647`（批量版）：`WHERE change_type IN (...) AND product_id IN (...)`
  → `GROUP BY product_id`
- `services/inventory_reconcile.py:118-130`：`Product LEFT JOIN inventory_log
  ON product_id = product.id AND <change_type 谓词>`，对账时对全表聚合

现有索引是三个**单列**索引（`change_type` / `product_id` / `change_date`，
见 shared_models/inventory_log.py:28/33/35）。单列 `change_type` 只有十来个
取值（低基数），选择性极差；`product_id` 单列虽然有用，但上述聚合还带
`change_type` 谓词，单列索引仍要回表逐行过滤。

本次改为：
1. 建复合 `(product_id, change_type)` —— 等值前缀 + 类型过滤，三条聚合路径都能用；
2. 删 `ix_inventory_log_change_type` —— 低基数单列，且已被复合索引覆盖
   （没有「只按 change_type 过滤」的查询，已用 grep 全仓确认）；
3. 删 `ix_inventory_log_product_id` —— 复合索引以 product_id 为前缀，单列冗余。

保留 `change_date` 索引（流水列表按时间倒序分页仍需要）与 `customer` 索引。

`related_id`（逗号拼接的多 id 串）**刻意不建索引**：btree 无法服务
`LIKE '%id%'` 形态，真正按它等值匹配的只有 `tests/` 与一次性回填脚本
（`scripts/backfill_production_stock_20261006.py:45`）。模型注释已写明这一点。

安全说明
--------
全部 `CONCURRENTLY`（事务外执行，不锁表）；`IF EXISTS/IF NOT EXISTS` 幂等。
空库重放由 `base_schema_absent()` 短路。

Revision ID: pg_standalone_128_inventory_log_index_review
Revises: pg_standalone_127_review_20261204_missing_indexes
Create Date: 2026-12-04
"""
from alembic import context, op
from sqlalchemy import text

from migrations._legacy_base_guard import base_schema_absent

revision = 'pg_standalone_128_inventory_log_index_review'
down_revision = 'pg_standalone_127_review_20261204_missing_indexes'
branch_labels = None
depends_on = None

#: M-07（2026-12-05 审计）：建之前先清掉**自己**的同名残留。
#: `CREATE INDEX CONCURRENTLY` 中途失败会留 `indisvalid=false` 的同名索引，而语句带
#: `IF NOT EXISTS` → 重跑 `upgrade head` 会按名静默跳过，复合索引**永久无效**
#: （`get_inventory_balance` 每次出货必调，退回旧执行计划）。迁移 127 已有同款
#: `DROP_INVALID_GIN_FIRST` 前置（:96-98），128 漏了。
#: 首次执行时该索引不存在，这一条是 no-op —— 不改变「先建后删、无索引真空」的语义
#: （删的是自己的同名残留，不是下面 DROP_STATEMENTS 里那两个待删单列索引）。
DROP_INVALID_SELF_FIRST = [
    'DROP INDEX CONCURRENTLY IF EXISTS idx_inventory_log_product_type',
]

#: 先建后删：新索引就绪后再移除被覆盖的单列索引，避免中间态无索引可用。
CREATE_STATEMENTS = [
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_inventory_log_product_type '
    'ON inventory_log (product_id, change_type)',
]

DROP_STATEMENTS = [
    'DROP INDEX CONCURRENTLY IF EXISTS ix_inventory_log_change_type',
    'DROP INDEX CONCURRENTLY IF EXISTS ix_inventory_log_product_id',
]

#: downgrade 恢复原状：先恢复单列索引，再删复合索引。
DOWNGRADE_CREATE = [
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_inventory_log_change_type '
    'ON inventory_log (change_type)',
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_inventory_log_product_id '
    'ON inventory_log (product_id)',
]

DOWNGRADE_DROP = [
    'DROP INDEX CONCURRENTLY IF EXISTS idx_inventory_log_product_type',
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
    if base_schema_absent():
        return
    # M-07：先清自己的同名无效残留，再建 —— 否则重跑会按名静默跳过、索引永久无效。
    _run_concurrently(DROP_INVALID_SELF_FIRST)
    _run_concurrently(CREATE_STATEMENTS)
    _run_concurrently(DROP_STATEMENTS)


def downgrade() -> None:
    if base_schema_absent():
        return
    _run_concurrently(DOWNGRADE_CREATE)
    _run_concurrently(DOWNGRADE_DROP)
