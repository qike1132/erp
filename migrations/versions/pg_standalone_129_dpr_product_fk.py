"""daily_production_record.product_id 补外键（D5，2026-12-04 审核）

背景
----
该表的 `customer_id` 一直有 `ForeignKey('customer.id', ondelete='SET NULL')`，
而 `product_id` 只存裸 Integer。后果（已逐条核实）：

- 端点把请求体里的 `product_id` 原样落库，**不做存在性校验**
  （`services/daily_production_service.py::create_record`），任意 id 都能写入；
- 报表/汇总用 `LEFT JOIN product`（同文件 :349/:877、`:524` 的 store 路径），
  悬空 id 在 join 后变 NULL → 行被静默丢弃或产品列空白；
- 库存联动 `_apply_production_stock` 取不到产品时**只打一条 warning 就跳过**
  （:102-104），库存与记录永久不一致，且无人发现。

本迁移做两件事
--------------
1. **清理存量孤儿**：把指向不存在产品的 `product_id` 置为 NULL。
   置 NULL 而不是删行：生产记录本身是业务事实（产量、日期、单价都在），
   丢行等于丢产量数据；置 NULL 后与「未匹配到产品档案」这一既有合法状态一致
   （见 `_apply_production_stock` 注释）。
2. **加外键但 NOT VALID**：`ADD CONSTRAINT ... NOT VALID` 只取短暂的
   ACCESS EXCLUSIVE 锁、**不扫描存量行**，因此在大表上也是秒级；
   之后新写入/更新会被完整校验。

为什么不在本迁移里 `VALIDATE CONSTRAINT`
---------------------------------------
VALIDATE 会做一次全表扫描（SHARE UPDATE EXCLUSIVE，不阻塞读写但占 I/O）。
按 `migrations/versions/README.md`「大表回填模板」的要求，这类扫描应放到
独立维护窗口执行，并前后各跑一次计数复核。运维侧可在低峰执行：

    ALTER TABLE daily_production_record VALIDATE CONSTRAINT fk_dpr_product_id;

安全说明
--------
- 清理语句按主键范围有无条件 UPDATE，但**只影响孤儿行**（`NOT EXISTS` 谓词）；
- 加约束用 IF NOT EXISTS 语义（先查 pg_constraint），重复执行幂等；
- 空库重放由 `base_schema_absent()` 短路。

Revision ID: pg_standalone_129_dpr_product_fk
Revises: pg_standalone_128_inventory_log_index_review
Create Date: 2026-12-04
"""
import logging

import sqlalchemy as sa
from alembic import op

from migrations._legacy_base_guard import base_schema_absent

logger = logging.getLogger('alembic.runtime.migration')

revision = 'pg_standalone_129_dpr_product_fk'
down_revision = 'pg_standalone_128_inventory_log_index_review'
branch_labels = None
depends_on = None

CONSTRAINT_NAME = 'fk_dpr_product_id'

#: 孤儿计数（迁移日志用；也作为「清理了多少行」的审计依据）
_COUNT_ORPHANS = sa.text(
    'SELECT count(*) FROM daily_production_record d '
    'WHERE d.product_id IS NOT NULL '
    'AND NOT EXISTS (SELECT 1 FROM product p WHERE p.id = d.product_id)'
)

_CLEAR_ORPHANS = sa.text(
    'UPDATE daily_production_record d SET product_id = NULL '
    'WHERE d.product_id IS NOT NULL '
    'AND NOT EXISTS (SELECT 1 FROM product p WHERE p.id = d.product_id)'
)

_CONSTRAINT_EXISTS = sa.text(
    "SELECT 1 FROM pg_constraint WHERE conname = :name"
)


def upgrade() -> None:
    if base_schema_absent():
        return

    bind = op.get_bind()
    orphans = int(bind.execute(_COUNT_ORPHANS).scalar() or 0)
    if orphans:
        bind.execute(_CLEAR_ORPHANS)
        logger.warning(
            '[D5] 清理 daily_production_record 孤儿 product_id：%d 行置 NULL'
            '（置 NULL 而非删行：产量是业务事实，丢行等于丢数据）',
            orphans,
        )

    if bind.execute(_CONSTRAINT_EXISTS, {'name': CONSTRAINT_NAME}).first():
        return  # 已存在（重复执行/手工加过），幂等返回

    # NOT VALID：只对新行生效，不扫描存量（存量孤儿已在上一步置 NULL）
    op.execute(
        f'ALTER TABLE daily_production_record '
        f'ADD CONSTRAINT {CONSTRAINT_NAME} '
        f'FOREIGN KEY (product_id) REFERENCES product (id) ON DELETE SET NULL '
        f'NOT VALID'
    )


def downgrade() -> None:
    if base_schema_absent():
        return
    op.execute(
        f'ALTER TABLE daily_production_record DROP CONSTRAINT IF EXISTS {CONSTRAINT_NAME}'
    )
    # 注意：置 NULL 的存量数据**不恢复**（原值已不可知），这与「删列不恢复数据」同性质。
