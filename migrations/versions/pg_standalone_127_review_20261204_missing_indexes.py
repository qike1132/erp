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

D3 的脏数据前置（2026-12-05 对抗性评审 [High]）
------------------------------------------------
`source_order_ids` 是 Text，历史值可能是空串 / 逗号串 / `'abc'`
（`tests/services/test_qa_beile_adversarial.py` 正是拿这些当真实数据形态来防的）。
表达式索引要对**每一行**求 `::jsonb`，一行非法就让整条 `CREATE INDEX
CONCURRENTLY` 失败；更糟的是失败会留下 `indisvalid=false` 的**无效索引**，
而语句带 `IF NOT EXISTS` —— 修好数据后重跑会命中同名无效索引并静默跳过，
D3 永久不生效，同时写路径还要维护这份无效索引。

因此升级分三步：
1. `DROP INDEX CONCURRENTLY IF EXISTS`：清掉上次失败留下的无效索引（幂等）；
2. 把**非法取值**归一成 NULL（只影响脏行，幂等）；`NULL::jsonb` 是合法值，
   索引不会因它失败，查询侧 `@>` 也不会命中 NULL 行（与「没有来源订单」语义一致）；
3. 再建索引。

步骤 2 是本次唯一的数据写入，范围严格限定在 `!~ '^\\s*\\['` 的脏行，且打印行数，
便于发布时核对影响面。

Review 注意
----
三条索引都同步在 ORM `__table_args__` 里声明（`audit_log` 的
`idx_audit_created_id`、`stock_return` 的 `idx_stockreturn_status_date`、
`purchase_order` 的 GIN）。两条原因：

1. 避免下次「索引对齐」迁移又把它们删掉（0054/0106/0108 就是这么删的）；
2. `alembic check`（CI 必跑）比对「模型 vs 库」：只在迁移里建、模型不声明，
   会被判成 remove_index 直接打红 CI。

`audit_log` 模型注释里「无任何 SELECT 查询路径」那句已同步改写 —— 保留任务
就是那条查询路径（这正是 D1 的依据）。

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

#: D3 前置：上次失败遗留的无效索引必须先清掉，否则 IF NOT EXISTS 会静默跳过重建。
DROP_INVALID_GIN_FIRST = [
    'DROP INDEX CONCURRENTLY IF EXISTS idx_purchase_order_source_ids_gin',
]

#: D3 前置：非法 JSON 一律归一成 NULL（只碰脏行；NULL::jsonb 合法，索引不会失败）。
_NORMALIZE_INVALID_SOURCE_IDS = text(
    "UPDATE purchase_order SET source_order_ids = NULL "
    "WHERE source_order_ids IS NOT NULL AND source_order_ids !~ '^\\s*\\['"
)
_COUNT_INVALID_SOURCE_IDS = text(
    "SELECT count(*) FROM purchase_order "
    "WHERE source_order_ids IS NOT NULL AND source_order_ids !~ '^\\s*\\['"
)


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

    # D3 前置（评审 [High]）：清掉可能的无效索引 → 归一脏行 → 再建，
    # 否则 IF NOT EXISTS 会让「上次失败留下的 indisvalid=false」永久生效。
    _run_concurrently(DROP_INVALID_GIN_FIRST)

    if not context.is_offline_mode():
        bind = op.get_bind()
        dirty = int(bind.execute(_COUNT_INVALID_SOURCE_IDS).scalar() or 0)
        if dirty:
            bind.execute(_NORMALIZE_INVALID_SOURCE_IDS)
            print(f'[D3] 归一 purchase_order.source_order_ids 非法 JSON：{dirty} 行置 NULL')

    _run_concurrently(CREATE_STATEMENTS)


def downgrade() -> None:
    if base_schema_absent():
        return
    _run_concurrently(DROP_STATEMENTS)
