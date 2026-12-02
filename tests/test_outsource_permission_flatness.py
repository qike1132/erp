"""外发职责分离码的种子/继承口径守卫（2026-12-02 审计 hubei H-1）。

迁移 124 负责把存量子行拉平；本测试锁住另外两处口径，防止未来又被改回子行：
1. seed_nav 仍把三码登记为顶层导航种子（_seed_row 对不存在行写 parent_id=None）；
2. 读侧 NO_MANAGE_INHERIT 仍包含 ship/receive（manage 不得经 children 继承）。
"""
from pathlib import Path

from fastapi_app.shared_models.user import NO_MANAGE_INHERIT

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_NAV = PROJECT_ROOT / 'scripts' / 'seed_nav.py'


def test_outsource_duty_codes_are_top_level_seed_rows():
    source = SEED_NAV.read_text(encoding='utf-8')
    for code in ('outsource_view', 'outsource_ship', 'outsource_receive'):
        assert f"'code': '{code}'" in source, f'{code} 未登记在 seed_nav.NAV_SEED'


def test_duty_codes_remain_explicit_only():
    assert {'outsource_ship', 'outsource_receive'} <= NO_MANAGE_INHERIT
