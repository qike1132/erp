"""成品库存备注写权限独立成码：finished_stock_remark_manage

背景（2026-12-04 代码审核 B1）：
`PUT /api/v1/finished-stock/remark` 此前与同文件的只读端点共用一套权限码
（`stockin_manage` / `stock_view` / `finished_stock_view`）。后两者是
`scripts/seed_nav.py` 里的**只读导航码**（stock_view = 总订单，finished_stock_view
= 成品库存页面入口），于是持只读权限的用户可以直接改成品库存备注 —— 读写共用
一套码即无法区分「能看」与「能改」。

本次为写操作补一个独立码，端点改判：
    require_any_permission('stockin_manage', 'finished_stock_remark_manage')

`stockin_manage`（「备货管理(全部)」）语义上本就包含成品库存维护，保留；
`stock_view` / `finished_stock_view` 从写端点移除，仅保留读端点的使用权。

存量授权刻意**不回填**（与 pg_standalone_091 同策略，2026-10-12 用户拍板的
「干净起步」）：持 `stockin_manage` 的用户不受影响；仅靠 `finished_stock_view`
改备注的用户会失去该能力，需管理员在 /user 显式勾选新码。

运维核对影响面（只读，执行前建议先跑）：
    SELECT u.id, u.username, p.code
      FROM "user" u
      JOIN user_permission up ON up.user_id = u.id
      JOIN permission p ON p.id = up.permission_id
     WHERE p.code IN ('finished_stock_view', 'stock_view')
       AND NOT EXISTS (
             SELECT 1 FROM user_permission up2
               JOIN permission p2 ON p2.id = up2.permission_id
              WHERE up2.user_id = u.id AND p2.code = 'stockin_manage'
           );
（列出的用户升级后将无法编辑备注，需按需补授新码。）

幂等：INSERT 用 NOT EXISTS 守卫，重复执行安全。
downgrade：删码（user_permission 关联行由外键级联清理）。

Revision ID: pg_standalone_126_finished_stock_remark_manage
Revises: pg_standalone_125_backfill_batch_import
Create Date: 2026-12-04
"""
import sqlalchemy as sa
from alembic import op

revision = 'pg_standalone_126_finished_stock_remark_manage'
down_revision = 'pg_standalone_125_backfill_batch_import'
branch_labels = None
depends_on = None

_CODE = 'finished_stock_remark_manage'
_NAME = '维护成品库存备注'

# 顶层码（parent_id IS NULL），与 seed_nav.py 的 outsource_* 细粒度码同策略：
# 顶层行 + 必须显式勾选，避免被某个 *_manage 的 children 继承规则自动放行。
# section/section_name 对齐成品库存所属的「核心业务」分组，sort_order 排在
# finished_stock_view（8）之后，避免与既有导航项抢位。
# 用绑定参数而不是字符串拼接：既避免 bandit B608，也就不必新增压制注释
# （仓库对压制注释有预算门禁，见 scripts/check_*_budget.py 的 DEFAULT_BUDGET）。
# 注意：同一个绑定参数不能既作 INSERT 的取值、又作 WHERE 的比较值。
# PostgreSQL 会先按 SELECT 列推断 `$1` 的类型，再按 `code = $1` 推断一次，
# 两次推断不一致时报 `AmbiguousParameter: inconsistent types deduced for parameter`
# （CI 的 alembic 校验就是这么红的）。故两个位置用**两个**参数名。
_INSERT_SQL = sa.text(
    "INSERT INTO permission (code, name, parent_id, section, section_name, sort_order, is_nav) "
    "SELECT :code_ins, :name, NULL, 'core', '核心业务', 9, False "
    "WHERE NOT EXISTS (SELECT 1 FROM permission WHERE code = :code_where)"
)
_DELETE_GRANTS_SQL = sa.text(
    "DELETE FROM user_permission WHERE permission_id IN "
    "(SELECT id FROM permission WHERE code = :code)"
)
_DELETE_PERMISSION_SQL = sa.text("DELETE FROM permission WHERE code = :code")


def upgrade() -> None:
    op.get_bind().execute(
        _INSERT_SQL, {'code_ins': _CODE, 'code_where': _CODE, 'name': _NAME},
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(_DELETE_GRANTS_SQL, {'code': _CODE})
    bind.execute(_DELETE_PERMISSION_SQL, {'code': _CODE})
