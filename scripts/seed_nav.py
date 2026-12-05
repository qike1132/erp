"""
导航权限种子脚本 —— 新库/新机器部署后补齐左侧导航的**权威单一来源**。

背景：init_permissions.py 只写 code/name/icon，不写 url/section/section_name，
导致全新库 GET /api/v1/dashboard/nav-sections 返回空（左栏空白）。
历史上导航映射散落在十几个 fix_*_nav.py / add_*_nav.py 一次性脚本里，
本脚本把生产库 2026-10-08 导出的父权限（parent_id IS NULL）全部内嵌收口。

行为：
- 按code 查行，缺则 INSERT、已有则 UPDATE 全部种子字段（幂等，可重复执行）；
- 不删除种子之外的行（手工加的行不会被误删）；
- 只处理父权限行；子权限（按钮级）仍由 init_permissions.py 负责；
- 结束后正确清理 Redis 导航缓存（asyncio.run + safe_delete）。

运行方式（在项目根目录）:
    .venv\\Scripts\\python.exe scripts\\seed_nav.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from fastapi_app.core.database import SyncSessionLocal
from fastapi_app.shared_models import Permission

# 生产库 permission 表 parent_id IS NULL 的全部父权限行（2026-10-08 只读导出）。
# 字段: code, name, icon, url, section, section_name, sort_order, is_nav
NAV_SEED: list[dict] = [
    {'code': 'product_manage', 'name': '产品清单', 'icon': 'fa-box', 'url': 'product.products', 'section': 'core', 'section_name': '核心业务', 'sort_order': 1, 'is_nav': True},
    {'code': 'order_manage', 'name': '客户订单', 'icon': 'fa-file-invoice', 'url': 'customer_order.index', 'section': 'core', 'section_name': '核心业务', 'sort_order': 2, 'is_nav': True},
    {'code': 'stockin_manage', 'name': '备货管理(全部)', 'icon': 'fa-truck-loading', 'url': 'stock.stockins', 'section': 'core', 'section_name': '核心业务', 'sort_order': 3, 'is_nav': False},
    {'code': 'case_manage', 'name': '皮套管理', 'icon': 'fa-box-open', 'url': 'case.case_management_page', 'section': 'core', 'section_name': '核心业务', 'sort_order': 3, 'is_nav': True},
    {'code': 'stockout_manage', 'name': '出库管理', 'icon': 'fa-shipping-fast', 'url': 'stock.stockouts', 'section': 'core', 'section_name': '核心业务', 'sort_order': 4, 'is_nav': True},
    {'code': 'order_batch_manage', 'name': '订单批次号', 'icon': 'fa-layer-group', 'url': 'order_batch.index', 'section': 'core', 'section_name': '核心业务', 'sort_order': 5, 'is_nav': True},
    {'code': 'stock_return_view', 'name': '退货管理', 'icon': 'fa-rotate-left', 'url': '/stock-return', 'section': 'core', 'section_name': '核心业务', 'sort_order': 6, 'is_nav': True},
    {'code': 'stock_return_manage', 'name': '退货管理(全部)', 'icon': None, 'url': None, 'section': 'core', 'section_name': '核心业务', 'sort_order': 7, 'is_nav': False},
    {'code': 'finished_stock_view', 'name': '成品库存', 'icon': 'fa-boxes-stacked', 'url': '/finished-stock', 'section': 'core', 'section_name': '核心业务', 'sort_order': 8, 'is_nav': True},
    {'code': 'production_plan_view', 'name': '出货计划', 'icon': 'fa-truck', 'url': 'purchase_plan.plan_list', 'section': 'core', 'section_name': '核心业务', 'sort_order': 14, 'is_nav': True},
    {'code': 'production_summary_view', 'name': '生产报表', 'icon': 'fa-industry', 'url': 'production_summary.index', 'section': 'core', 'section_name': '核心业务', 'sort_order': 24, 'is_nav': True},
    {'code': 'batch_manage', 'name': '批次号查询', 'icon': 'fa-table-cells', 'url': 'sku_batch.sku_batch_page', 'section': 'core', 'section_name': '核心业务', 'sort_order': 34, 'is_nav': True},
    {'code': 'stock_view', 'name': '总订单', 'icon': 'fa-warehouse', 'url': 'stock.inventory', 'section': 'data', 'section_name': '订单查询', 'sort_order': 0, 'is_nav': True},
    {'code': 'report_manage', 'name': '流水查询', 'icon': 'fa-chart-bar', 'url': 'report.reports', 'section': 'data', 'section_name': '订单查询', 'sort_order': 2, 'is_nav': True},
    {'code': 'customer_sampling_manage', 'name': '板房管理', 'icon': 'fa-scissors', 'url': '/pattern-room', 'section': 'dev', 'section_name': '板房管理', 'sort_order': 44, 'is_nav': True},
    {'code': 'beile_order_view', 'name': '湖北订单', 'icon': 'fa-industry', 'url': 'beile_order.index', 'section': 'hubei', 'section_name': '湖北订单', 'sort_order': 54, 'is_nav': True},
    {'code': 'outsource_manage', 'name': '湖北外发', 'icon': 'fa-shuttle-van', 'url': '/outsource', 'section': 'hubei', 'section_name': '湖北订单', 'sort_order': 64, 'is_nav': True},
    {'code': 'purchase_center_manage', 'name': '采购中心', 'icon': 'fa-store', 'url': 'purchase_center.index', 'section': 'purchase', 'section_name': '采购中心', 'sort_order': 1, 'is_nav': True},
    {'code': 'supplier_manage', 'name': '供应商管理', 'icon': 'fa-truck', 'url': 'supplier.suppliers', 'section': 'purchase', 'section_name': '采购管理', 'sort_order': 11, 'is_nav': True},
    {'code': 'material_calculator', 'name': '物料计算器', 'icon': 'fa-calculator', 'url': 'material.calculator', 'section': 'purchase', 'section_name': '采购中心', 'sort_order': 12, 'is_nav': True},
    {'code': 'material_registration', 'name': '来料登记', 'icon': 'fa-truck-loading', 'url': 'material_registration.index', 'section': 'purchase', 'section_name': '采购中心', 'sort_order': 13, 'is_nav': True},
    {'code': 'user_manage', 'name': '用户管理', 'icon': 'fa-users-cog', 'url': 'user.users', 'section': 'system', 'section_name': '系统管理', 'sort_order': 1, 'is_nav': True},
    {'code': 'customer_manage', 'name': '客户管理', 'icon': 'fa-building', 'url': 'customer.customers', 'section': 'system', 'section_name': '系统管理', 'sort_order': 3, 'is_nav': True},
    {'code': 'backup_manage', 'name': '数据备份', 'icon': 'fa-database', 'url': '/backup', 'section': 'system', 'section_name': '系统管理', 'sort_order': 14, 'is_nav': True},
    {'code': 'production_plan_manage', 'name': '管理出货计划', 'icon': None, 'url': None, 'section': None, 'section_name': None, 'sort_order': 0, 'is_nav': False},
    {'code': 'production_summary_manage', 'name': '管理生产报表', 'icon': None, 'url': None, 'section': None, 'section_name': None, 'sort_order': 0, 'is_nav': False},
    # 缺陷 #5（2026-11-16 上线前审计）：工序预设增删改的细粒度码。
    #
    # 登记在此（= parent_id IS NULL 的顶层行）而不是 init_permissions.py 的子权限，
    # 是**有意为之**：User.has_permission 对「父权限的 children」默认放行
    # （fastapi_app/shared_models/user.py 的继承规则），若把它挂到 outsource_manage
    # 之下，则历史上被过宽授予 outsource_manage 的贝乐会原样继承回来，拆码等于没拆。
    # 顶层行 + 必须显式勾选，才真正收窄。无迁移（本批不写迁移），只登记。
    {'code': 'outsource_preset_manage', 'name': '维护外发工序预设', 'icon': None, 'url': None, 'section': None, 'section_name': None, 'sort_order': 0, 'is_nav': False},
    # 外发细粒度码（审计 L-02）：原先只由 add_outsource_*.py 一次性脚本种入，
    # 新机按本权威种子重建权限时会漏，导致 /outsource 整页 403。与 preset 同策略：
    # 顶层行 + 必须显式勾选，不挂到 outsource_manage 之下（避免旧过宽授权自动继承）。
    {'code': 'outsource_view', 'name': '湖北外发（查看）', 'icon': None, 'url': None, 'section': 'core', 'section_name': '核心业务', 'sort_order': 0, 'is_nav': False},
    {'code': 'outsource_ship', 'name': '湖北外发（发货）', 'icon': None, 'url': None, 'section': 'core', 'section_name': '核心业务', 'sort_order': 0, 'is_nav': False},
    {'code': 'outsource_receive', 'name': '湖北外发（收货）', 'icon': None, 'url': None, 'section': 'core', 'section_name': '核心业务', 'sort_order': 0, 'is_nav': False},
    # 成品库存备注写权限（2026-12-04 代码审核 B1）：原先写端点复用读端点权限码，
    # 导致持只读导航码（stock_view / finished_stock_view）者也能改备注。拆成独立
    # 顶层码后必须显式勾选。与 outsource_* 同策略：顶层行 + 不挂 manage 之下，
    # 避免旧过宽授权自动继承回来。
    {'code': 'finished_stock_remark_manage', 'name': '维护成品库存备注', 'icon': None, 'url': None, 'section': 'core', 'section_name': '核心业务', 'sort_order': 9, 'is_nav': False},
]

_SEED_FIELDS = ('name', 'icon', 'url', 'section', 'section_name', 'sort_order', 'is_nav')


def _seed_row(session, data: dict) -> None:
    code = data['code']
    perm = session.query(Permission).filter_by(code=code).first()
    if perm is None:
        perm = Permission(code=code, parent_id=None)
        session.add(perm)
        print(f"[INSERT] {code} {data['name']}")
    else:
        if perm.parent_id is not None:
            print(f"[SKIP] {code} 存在同名但为子权限行 (id={perm.id})，跳过（请人工核查）")
            return
        print(f"[UPDATE] {code} (id={perm.id})")
    for field in _SEED_FIELDS:
        setattr(perm, field, data[field])


def main():
    session = SyncSessionLocal()
    try:
        for data in NAV_SEED:
            _seed_row(session, data)
        session.commit()
        print(f"[OK] 共处理 {len(NAV_SEED)} 个父权限行")

        # 正确清理两级导航缓存（进程内缓存在 API 进程里，TTL 60s 自然过期；
        # Redis 缓存 TTL 300s，必须显式删，且 delete 是协程必须真正执行）
        try:
            from fastapi_app.core.redis_wrapper import safe_delete

            asyncio.run(safe_delete('nav_sections', context="导航种子"))
            print("[OK] 已清除 Redis 导航缓存")
        except Exception as exc:
            print(f"[WARN] 清除 Redis 导航缓存失败（等待 5 分钟 TTL 过期即可）: {exc}")
    finally:
        session.close()


if __name__ == '__main__':
    # AUD-18（2026-10-24 审计）：与 add_*_nav 族同款写守卫（打目标库+显式授权）
    from _prod_write_guard import require_prod_write_consent
    require_prod_write_consent('写入导航/权限种子数据（生产库）')
    main()
