"""把外发职责分离码拉平为顶层权限行（2026-12-02 审计 hubei H-1）。

背景：
- 迁移 043 与历史脚本 `add_outsource_ship_receive_perms.py` / `add_outsource_nav.py`
  把 outsource_ship / outsource_receive / outsource_view 建成 outsource_manage 的子行；
- 读侧 `NO_MANAGE_INHERIT` 只阻断「经父 children 继承」，但 /user 授权弹窗勾父模块
  会把 children 显式写入 user_permission —— 职责分离在默认授权路径上失效；
- `seed_nav.py` 的权威定义是顶层行（`_seed_row` 对已存在子行只 SKIP，不纠正存量）。

本迁移把三码 parent_id 置 NULL，与 seed_nav / outsource_preset_manage（迁移 121）
的顶层口径一致；不撤销已有 user_permission 显式授权（需 owner 在 /user 复核）。

幂等：仅更新 parent_id 非空的存量子行；重复执行无副作用。
downgrade：尽力把三码回挂 outsource_manage（若父行存在），恢复迁移前形态。

Revision ID: pg_standalone_124_flatten_outsource_permissions
Revises: pg_standalone_123_remove_approval_system
Create Date: 2026-12-02
"""
from alembic import op

from migrations._legacy_base_guard import table_exists

revision = 'pg_standalone_124_flatten_outsource_permissions'
down_revision = 'pg_standalone_123_remove_approval_system'
branch_labels = None
depends_on = None

_CODES = ('outsource_ship', 'outsource_receive', 'outsource_view')


def upgrade() -> None:
    if not table_exists('permission'):
        return
    op.execute(
        """
        UPDATE permission
        SET parent_id = NULL, updated_at = CURRENT_TIMESTAMP
        WHERE code IN ('outsource_ship', 'outsource_receive', 'outsource_view')
          AND parent_id IS NOT NULL
        """
    )


def downgrade() -> None:
    if not table_exists('permission'):
        return
    op.execute(
        """
        UPDATE permission
        SET parent_id = (SELECT id FROM permission WHERE code = 'outsource_manage'),
            updated_at = CURRENT_TIMESTAMP
        WHERE code IN ('outsource_ship', 'outsource_receive', 'outsource_view')
          AND parent_id IS NULL
          AND EXISTS (SELECT 1 FROM permission WHERE code = 'outsource_manage')
        """
    )
