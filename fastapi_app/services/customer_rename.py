"""客户改名级联更新。

背景（2026-11-30 报障）：客户名称在十余张业务表里是**冗余字符串列**（只有部分表
另有 ``customer_id``）。``update_customer`` 原先只改 ``customer.name``，于是
``/stock`` 的客户列（CTE 直接读 ``stock_in/stock_out/order/daily_production_record``
的冗余名，见 ``stock_inventory_service._build_inventory_cte_sql``）继续显示旧名，
报表筛选、采购单、贝莱/外包订单同样分叉。

本模块是「改名需同步的列」的**唯一清单**：新增带客户名冗余列的表时请登记到
``CUSTOMER_NAME_REF_COLUMNS``，否则改名后该表与 ``customer`` 表再次分叉。

不登记的语义（审计/快照，与「活引用」不同）：
- ``customer_access_log.customer_name``：访问审计，按 ``customer_id`` 关联，名称留作历史；
- ``finished_stock_remark.customer_name``：模型注释已声明为「写备注时的展示值快照」。
"""
from sqlalchemy import ColumnElement, update
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.shared_models import (
    CaseMovement,
    DailyProductionRecord,
    InventoryLog,
    Order,
    OutsourceShipment,
    PackagingRecord,
    ProductionPlan,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchasePlan,
    ShipmentRecord,
    StagingOrder,
    StagingPurchasePlan,
    StagingStockIn,
    StagingStockOut,
    StockIn,
    StockOut,
    StockReturn,
)

# (模型, 冗余客户名列)。列名用字符串而非列对象，便于日志里拼出「表.列」。
CUSTOMER_NAME_REF_COLUMNS: tuple[tuple[type, str], ...] = (
    # —— 库存 / 订单（/stock 客户列的直接来源）——
    (Order, 'customer'),
    (StockIn, 'customer'),
    (StockOut, 'customer'),
    (StockReturn, 'customer'),
    (DailyProductionRecord, 'customer_name'),
    # —— 生产 / 仓储 / 报表流水 ——
    (PackagingRecord, 'customer'),
    (ProductionPlan, 'customer_name'),
    (CaseMovement, 'customer'),
    (InventoryLog, 'customer'),
    # —— 外发 / 采购 ——
    (OutsourceShipment, 'customer'),
    (PurchaseOrder, 'customer_name'),
    (PurchaseOrderItem, 'customer_name'),
    (PurchasePlan, 'customer_name'),
    (ShipmentRecord, 'customer_name'),
    # —— 导入暂存区：不改名会让暂存行在确认落库时匹配不到客户 ——
    (StagingOrder, 'customer'),
    (StagingStockIn, 'customer'),
    (StagingStockOut, 'customer'),
    # 暂存采购计划按客户名做白名单校验（purchase_plan_staging 里
    # `record.customer_name not in customer_map` 直接判「客户不存在」），
    # 漏改会让已上传未确认的批次整批校验失败。
    (StagingPurchasePlan, 'customer_name'),
)


async def rename_customer_references(db: AsyncSession, old_name: str, new_name: str) -> dict[str, int]:
    """把各业务表里等于 ``old_name`` 的冗余客户名改成 ``new_name``。

    只做列替换、不动业务字段（数量/状态/关联 ID 均不变），故历史单据仍归属同一
    客户；调用方需在**同一事务**内执行，改名与级联要么都成功要么都回滚。

    Returns:
        ``{'表.列': 受影响行数}``，只含真正更新过行的列（便于日志与验证）。
    """
    if not old_name or not new_name or old_name == new_name:
        return {}

    updated: dict[str, int] = {}
    for model, column_name in CUSTOMER_NAME_REF_COLUMNS:
        column: ColumnElement = getattr(model, column_name)
        result = await db.execute(
            update(model)
            .where(column == old_name)
            .values({column_name: new_name})
            # batch-loop: 迭代的是固定 18 列的清单，每张表一条 UPDATE（跨表无法合并成
            # 单条 SQL），语句数不随数据行数增长，不是 N+1。
            .execution_options(synchronize_session=False)
        )
        if result.rowcount:
            updated[f'{model.__tablename__}.{column_name}'] = result.rowcount
    return updated
