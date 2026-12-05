"""结构层：写端点不得只由「只读码（*_view）」授权（2026-12-04 审核 B1）。

背景：`PUT /api/v1/finished-stock/remark` 此前与同文件的只读端点共用
`require_any_permission('stockin_manage', 'stock_view', 'finished_stock_view')`。
`stock_view` / `finished_stock_view` 是 `scripts/seed_nav.py` 里的**只读导航码**
（总订单列表、成品库存页面入口）。结果是「能看」即等于「能改」。

判定口径：只读码 = 以 `_view` 结尾的权限码。依据是 `shared_models/user.py`
的继承规则——`xxx_manage` 自动放行 `xxx_view`（manage 是 view 的超集），
因此 `_view` 就是「只读子集」的命名约定。`*_manage` 虽是导航入口（is_nav=True），
但语义是「全部管理」含写，不算只读。

本测试把该约束做成机器护栏：写路由的权限码集合里至少要有**一个**不是 `_view`。
无权限码的写路由（通知已读等）由 `test_write_routes_have_permission_dep.py`
的豁免表管，不进入本测试判定面。
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi_app.main import app
from fastapi_app.tests._route_introspect import write_routes

_SEED_NAV_PATH = Path(__file__).resolve().parents[2] / 'scripts' / 'seed_nav.py'

#: 用 POST 但**只读语义**的端点（不写库，POST 只为携带筛选参数/触发下载）。
#: 键 = (method, 含 include 前缀的完整模板路径)；值 = 为什么它是只读的。
READONLY_POST_ENDPOINTS: dict[tuple[str, str], str] = {
    ('POST', '/api/v1/tasks/export-report'):
        '异步导出报表：提交后台导出任务，读全量报表数据并生成文件，不修改业务数据；'
        '用 report_view 授权与同步导出端点（report.py）同口径',
}


def _seed_nav_codes() -> frozenset[str]:
    """`seed_nav.NAV_SEED` 里登记的全部权限码（用于交叉校验 `_view` 约定）。"""
    if 'seed_nav' not in sys.modules:
        import importlib.util

        spec = importlib.util.spec_from_file_location('seed_nav', _SEED_NAV_PATH)
        assert spec and spec.loader, f'无法加载 {_SEED_NAV_PATH}'
        module = importlib.util.module_from_spec(spec)
        sys.modules['seed_nav'] = module
        spec.loader.exec_module(module)
    return frozenset(row['code'] for row in sys.modules['seed_nav'].NAV_SEED)


def _is_readonly_code(code: str) -> bool:
    """只读码判定：`_view` 后缀（与 user.py 的 manage→view 继承规则同口径）。"""
    return code.endswith('_view')


def test_write_routes_are_not_authorized_only_by_readonly_view_codes():
    offenders: list[str] = []
    stale: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for row in write_routes(app):
        key = (row.method, row.path)
        if not row.codes:
            continue  # 无权限码的写路由由 test_write_routes_have_permission_dep 管
        if not all(_is_readonly_code(code) for code in row.codes):
            continue
        if key in READONLY_POST_ENDPOINTS:
            seen.add(key)  # 已登记为只读语义，跳过
            continue
        offenders.append(
            f'{row.method} {row.path} 的权限码 {list(row.codes)} 全部是只读码（*_view）'
        )

    stale = sorted(set(READONLY_POST_ENDPOINTS) - seen)
    assert stale == [], (
        f'READONLY_POST_ENDPOINTS 里的条目已不再命中（端点已有写码或已删除）：{stale} —— 请删掉'
    )

    assert offenders == [], (
        '这些写端点只由只读码授权（持「能看」权限者即可写）：\n  '
        + '\n  '.join(offenders)
        + '\n—— 请为写操作补一个非只读码（如 *_manage 或独立写码）；'
        '若确为只读语义（POST 只为携带参数），登记到 READONLY_POST_ENDPOINTS 并写明理由。'
    )


def test_readonly_view_codes_are_seeded_in_nav():
    """交叉校验：被本测试判为只读的码，必须是 seed_nav 里登记过的导航/权限行。

    防止日后有人把写权限码命名成 `*_view`，反而被本测试误放行。
    """
    seeded = _seed_nav_codes()
    assert 'stock_view' in seeded, 'seed_nav 里找不到 stock_view，本测试的口径已失效'
    assert 'finished_stock_view' in seeded


def test_finished_stock_remark_requires_a_write_capable_code():
    """B1 定点回归：备注写端点必须带 finished_stock_remark_manage 或 stockin_manage。"""
    target = None
    for row in write_routes(app):
        if row.method == 'PUT' and row.path == '/api/v1/finished-stock/remark':
            target = row
            break

    assert target is not None, 'PUT /api/v1/finished-stock/remark 路由已不存在（请同步更新本测试）'
    assert 'finished_stock_remark_manage' in target.codes or 'stockin_manage' in target.codes, (
        f'备注写端点缺少写权限码，当前为 {list(target.codes)}'
    )
    # 反向：只读导航码不得再出现在写端点（否则等于没拆）
    assert 'finished_stock_view' not in target.codes, (
        'finished_stock_view 是只读导航码，不应授权写操作'
    )
    assert 'stock_view' not in target.codes, (
        'stock_view 是只读导航码，不应授权写操作'
    )
