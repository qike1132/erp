"""外键删除策略显式化与家族内对齐（D7，2026-12-04 审核）

问题
----
全库 32 处 ForeignKey 里只有 16 处声明了 `ondelete`，其余走 PostgreSQL 默认
`NO ACTION`。同族表之间语义还分叉：

| 表 | 指向 order 的外键 | ondelete |
|---|---|---|
| order_item | order_id | CASCADE |
| stock_out | order_id | CASCADE |
| stock_return | order_id | **SET NULL** |
| outsource_shipment | order_id | **SET NULL** |
| outsource_order_line（订单外协行） | order_id | CASCADE |

于是「删一张订单」时，出货行被连带删除、退货/发货单被置空、外协行被删除——
四种后果混在一起，没有任何一处文档说明这是有意的。谁也不敢动删单逻辑，
因为没人能确定 DB 会怎么处理。

本迁移做什么（**不改变任何现网行为**）
------------------------------------
1. `purchase_order.supplier_id / customer_id / created_by`：默认 `NO ACTION`
   → 显式 `ON DELETE RESTRICT`。二者在**非 DEFERRABLE** 约束下行为等价
   （都立即拒绝删除），因此纯属把隐含行为写实。
2. `order_item.product_id`：默认 → `ON DELETE RESTRICT`，与
   `stock_out.product_id` / `stock_return.product_id` 已有口径对齐
   （产品被引用于任何业务单据时不允许删除）。
3. 其余保持原样（CASCADE / SET NULL 各按业务语义），但**全部在 ORM 侧显式声明**，
   并在模型注释里写清「这一族为什么是 CASCADE 而不是 SET NULL」。

为什么用 NOT VALID
------------------
`purchase_order` 是中等规模表，`ADD CONSTRAINT ... NOT VALID` 只取短暂
ACCESS EXCLUSIVE 锁、不扫描存量（存量行本来就满足约束，因为此前是 NO ACTION）。
需要时可低峰执行 `ALTER TABLE ... VALIDATE CONSTRAINT ...`（见 migrations/README）。

Revision ID: pg_standalone_130_fk_ondelete_explicit
Revises: pg_standalone_129_dpr_product_fk
Create Date: 2026-12-04
"""
import logging

import sqlalchemy as sa
from alembic import op

from migrations._legacy_base_guard import base_schema_absent

logger = logging.getLogger('alembic.runtime.migration')

revision = 'pg_standalone_130_fk_ondelete_explicit'
down_revision = 'pg_standalone_129_dpr_product_fk'
branch_labels = None
depends_on = None

#: (表, 列, 目标表, 目标列, ondelete 取值, 约束名)
TARGETS = [
    ('purchase_order', 'supplier_id', 'supplier', 'id', 'RESTRICT', 'fk_purchase_order_supplier'),
    ('purchase_order', 'customer_id', 'customer', 'id', 'RESTRICT', 'fk_purchase_order_customer'),
    ('purchase_order', 'created_by', 'user', 'id', 'RESTRICT', 'fk_purchase_order_created_by'),
    ('order_item', 'product_id', 'product', 'id', 'RESTRICT', 'fk_order_item_product'),
]

_FIND_CONSTRAINT = sa.text(
    """
    SELECT c.conname
      FROM pg_constraint c
      JOIN pg_class t ON t.oid = c.conrelid
      JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY (c.conkey)
     WHERE c.contype = 'f'
       AND t.relname = :table
       AND a.attname = :column
    """
)


def _q(identifier: str) -> str:
    """按 PostgreSQL 规则加双引号。

    `user` 是保留字，裸写 `REFERENCES user (id)` 直接语法错误
    （CI 的 alembic 校验就是这么红的）。这里所有标识符统一加引号 ——
    本迁移涉及的名字都是小写、无特殊字符，加引号不改变语义。
    """
    return f'"{identifier}"'


def _existing_fk_name(bind, table: str, column: str) -> str | None:
    rows = bind.execute(_FIND_CONSTRAINT, {'table': table, 'column': column}).all()
    return rows[0][0] if rows else None


def upgrade() -> None:
    if base_schema_absent():
        return

    bind = op.get_bind()
    for table, column, ref_table, ref_column, ondelete, new_name in TARGETS:
        old_name = _existing_fk_name(bind, table, column)
        if old_name:
            op.execute(f'ALTER TABLE {_q(table)} DROP CONSTRAINT {_q(old_name)}')
        op.execute(
            f'ALTER TABLE {_q(table)} '
            f'ADD CONSTRAINT {_q(new_name)} FOREIGN KEY ({_q(column)}) '
            f'REFERENCES {_q(ref_table)} ({_q(ref_column)}) ON DELETE {ondelete} NOT VALID'
        )
        logger.info('[D7] %s.%s → ON DELETE %s（NOT VALID，未扫描存量）', table, column, ondelete)


def downgrade() -> None:
    """回滚到「无显式 ondelete」的形态（即 PostgreSQL 默认 NO ACTION）。"""
    if base_schema_absent():
        return

    bind = op.get_bind()
    for table, column, ref_table, ref_column, _ondelete, new_name in TARGETS:
        current = _existing_fk_name(bind, table, column)
        if current:
            op.execute(f'ALTER TABLE {_q(table)} DROP CONSTRAINT {_q(current)}')
        # 恢复为不声明 ondelete 的等价形态（NO ACTION）
        op.execute(
            f'ALTER TABLE {_q(table)} '
            f'ADD CONSTRAINT {_q(new_name)} FOREIGN KEY ({_q(column)}) '
            f'REFERENCES {_q(ref_table)} ({_q(ref_column)}) NOT VALID'
        )
