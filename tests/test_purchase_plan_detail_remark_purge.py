"""H-01 验收（2026-12-15 审计）：编辑明细保留 remark 后，按 remark 的溯源清理仍命中。

前端弹窗修复后会预填并原样回传 remark（`planDetailDialogs.test.ts` 锁住
「只改数量保存 payload 仍带原备注」）；本文件锁住链路另一端：用弹窗实际
payload 的形态调用 `update_detail`（改日期/数量、remark 原样回传），随后
`shipment_plan_sync.purge_shipment_plan_details_for_order`（订单删除/改量时按
「来源订单:PO-xxx」匹配清理计划明细）必须仍能命中并删掉该明细。
"""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from fastapi_app.services import shipment_plan_sync
from fastapi_app.services.purchase_plan_crud_ops import update_detail
from fastapi_app.shared_models import (
    Customer,
    Product,
    PurchasePlan,
    PurchasePlanDetail,
)

pytestmark = pytest.mark.integration


async def test_edited_detail_with_preserved_remark_is_still_purged(async_db_session):
    db = async_db_session
    suffix = uuid4().hex[:8]
    order_no = f'PO-H01-{suffix}'
    cust = Customer(name=f'H01客户-{suffix}', customer_code=f'H01-CC-{suffix}')
    prod = Product(
        name=f'H01产品-{suffix}', barcode=f'H01B-{suffix}',
        current_stock=0, initial_stock=0,
    )
    db.add_all([cust, prod])
    await db.flush()
    plan = PurchasePlan(
        plan_no=f'PP-H01-{suffix}', plan_month='2026-04',
        customer_id=cust.id, customer_name=cust.name, status='confirmed',
    )
    db.add(plan)
    await db.flush()
    detail = PurchasePlanDetail(
        plan_id=plan.id, product_id=prod.id, product_name=prod.name,
        barcode=prod.barcode, plan_date=date(2026, 4, 15), quantity=10,
        shipped_qty=0, remark=f'来源订单:{order_no}；加急',
    )
    db.add(detail)
    await db.flush()
    detail_id = detail.id

    # 弹窗保存 payload：改日期 + 改数量，备注按预填原值原样回传
    await update_detail(
        db, detail_id,
        plan_date=date(2026, 4, 16), quantity=8,
        remark=f'来源订单:{order_no}；加急',
    )
    await db.flush()

    result = await shipment_plan_sync.purge_shipment_plan_details_for_order(db, order_no)
    await db.flush()

    assert result['detail_deleted'] == 1, (
        '编辑保留原备注后，按「来源订单:PO-xxx」前缀的清理必须仍能命中该明细')
    remaining = (await db.execute(
        select(PurchasePlanDetail).where(PurchasePlanDetail.id == detail_id)
    )).scalar_one_or_none()
    assert remaining is None, '命中后该计划明细应已删除'
