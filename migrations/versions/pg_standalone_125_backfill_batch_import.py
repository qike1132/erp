"""回填空库/存量缺失的 batch_import 权限行（2026-12-02 审计 S-01）。

背景：迁移 043 把 batch_import 建成 batch_manage 的子行，但空库部署链是
alembic → init_permissions → seed_nav；043 执行时父行尚不存在，INSERT..SELECT
静默插 0 行，随后 seed_nav 只建父行，子码永久缺失。init_permissions 已补
batch 模块修复新机；本迁移负责治愈「已经按旧链路装坏」的存量机。

幂等：父行存在且子码缺失才插入；生产已有 043 的插入 → no-op。
downgrade：仅当该码没有任何 user_permission 绑定时删除。

Revision ID: pg_standalone_125_backfill_batch_import
Revises: pg_standalone_124_flatten_outsource_permissions
Create Date: 2026-12-02
"""
from alembic import op

from migrations._legacy_base_guard import table_exists

revision = 'pg_standalone_125_backfill_batch_import'
down_revision = 'pg_standalone_124_flatten_outsource_permissions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not table_exists('permission'):
        return
    op.execute(
        """
        INSERT INTO permission
            (name, code, parent_id, section, section_name, sort_order, is_nav, updated_at)
        SELECT '批量导入', 'batch_import', p.id, p.section, p.section_name,
               COALESCE(p.sort_order, 0) + 1, false, CURRENT_TIMESTAMP
        FROM permission p
        WHERE p.code = 'batch_manage'
          AND NOT EXISTS (
              SELECT 1 FROM permission p2 WHERE p2.code = 'batch_import'
          )
        """
    )


def downgrade() -> None:
    if not table_exists('permission'):
        return
    op.execute(
        """
        DELETE FROM permission
        WHERE code = 'batch_import'
          AND NOT EXISTS (
              SELECT 1 FROM user_permission up WHERE up.permission_id = permission.id
          )
        """
    )
