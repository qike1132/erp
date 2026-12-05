"""报表统计接口

职责：
    - 提供订单、备货、出货、抵扣、退货五类流水的分页查询
    - 支持按客户、产品、状态、日期范围筛选
    - 支持将报表导出为 Excel 文件

依赖服务：report_service
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.database import get_async_read_db
from fastapi_app.core.deps import require_permission
from fastapi_app.core.limiter import limiter, rate_limit_key
from fastapi_app.schemas.report import ReportResponse
from fastapi_app.services import report_service
from fastapi_app.shared.factory_scope import factory_scope_of
from fastapi_app.shared.report_export import REPORT_TYPES
from fastapi_app.shared_models import User

# 允许导出的报表类型（单一事实来源：fastapi_app.shared.report_export）
ALLOWED_REPORT_TYPES = REPORT_TYPES


def _factory_scope(user: User) -> str:
    """工厂隔离口径：非超管且绑定工厂时只看本厂（product.factory）。

    与 get_unified_records（order.py）的强制过滤同口径——报表此前不做隔离，
    厂绑定用户能看到他厂聚合行，但点行内编辑/删除时还原接口按本厂过滤，
    必然还原失败（2026-10-07 贝乐案例）。隔离前移到报表查询本身。

    2026-12-04 审核 B9：转发 shared.factory_scope.factory_scope_of（单一真相源）。
    """
    return factory_scope_of(user)

router = APIRouter()


@router.get('/order-logs', response_model=ReportResponse)
async def order_logs(
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    status: str = Query('', description='状态筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> ReportResponse:
    """订单流水查询。

    Args:
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        status: 订单状态筛选，空串表示不筛选。
        start_date: 开始日期（字符串，如 '2024-01-01'），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        page: 页码，从 1 开始。
        per_page: 每页条数，1-100。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        ReportResponse: 订单流水分页结果。
    """
    return await report_service.get_order_logs(
        db, customer, product, status, start_date, end_date, page, per_page,
        factory=_factory_scope(user),
    )


@router.get('/stockin-logs', response_model=ReportResponse)
async def stockin_logs(
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> ReportResponse:
    """备货流水查询。

    Args:
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        start_date: 开始日期（字符串），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        page: 页码，从 1 开始。
        per_page: 每页条数，1-100。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        ReportResponse: 备货流水分页结果。
    """
    return await report_service.get_stockin_logs(
        db, customer, product, start_date, end_date, page, per_page,
        factory=_factory_scope(user),
    )


@router.get('/stockout-logs', response_model=ReportResponse)
async def stockout_logs(
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> ReportResponse:
    """出货流水查询。

    Args:
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        start_date: 开始日期（字符串），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        page: 页码，从 1 开始。
        per_page: 每页条数，1-100。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        ReportResponse: 出货流水分页结果。
    """
    return await report_service.get_stockout_logs(
        db, customer, product, start_date, end_date, page, per_page,
        factory=_factory_scope(user),
    )


@router.get('/deduction-logs', response_model=ReportResponse)
async def deduction_logs(
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> ReportResponse:
    """备货抵扣流水查询。

    Args:
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        start_date: 开始日期（字符串），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        page: 页码，从 1 开始。
        per_page: 每页条数，1-100。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        ReportResponse: 备货抵扣流水分页结果。
    """
    return await report_service.get_deduction_logs(
        db, customer, product, start_date, end_date, page, per_page,
        factory=_factory_scope(user),
    )


@router.get('/return-logs', response_model=ReportResponse)
async def return_logs(
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> ReportResponse:
    """退货流水查询（仅 active，已取消退货不计入）。

    Args:
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        start_date: 开始日期（字符串），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        page: 页码，从 1 开始。
        per_page: 每页条数，1-100。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        ReportResponse: 退货流水分页结果。
    """
    return await report_service.get_return_logs(
        db, customer, product, start_date, end_date, page, per_page,
        factory=_factory_scope(user),
    )


@router.get('/export')
@limiter.limit("100/minute", key_func=rate_limit_key)  # 内网宽松：导出接口取消严格限流；P0-6(d) 显式绑键
async def export_report(
    request: Request,
    report_type: str = Query(..., description='报表类型: order/stockin/stockout/deduction/return'),
    customer: str = Query('', description='客户筛选'),
    product: str = Query('', description='产品筛选'),
    status: str = Query('', description='状态筛选'),
    start_date: str = Query('', description='开始日期'),
    end_date: str = Query('', description='结束日期'),
    user: User = Depends(require_permission('report_view')),
    db: AsyncSession = Depends(get_async_read_db),
) -> StreamingResponse:
    """导出报表为 Excel 文件。

    Args:
        report_type: 报表类型，可选值：order/stockin/stockout/deduction/return。
        customer: 客户名称筛选，空串表示不筛选。
        product: 产品名称筛选，空串表示不筛选。
        status: 状态筛选，空串表示不筛选。
        start_date: 开始日期（字符串），空串表示不限制。
        end_date: 结束日期（字符串），空串表示不限制。
        user: 当前操作用户（用于权限校验）。
        db: 只读数据库会话。

    Returns:
        StreamingResponse: Excel 文件流（含 Content-Disposition 头）。

    Raises:
        HTTPException: 报表类型不支持时返回 400。
    """
    if report_type not in ALLOWED_REPORT_TYPES:
        raise HTTPException(status_code=400, detail=f'不支持的报表类型: {report_type}')

    try:
        buffer = await report_service.export_report_to_excel(
            db, report_type, customer, product, status, start_date, end_date,
            factory=_factory_scope(user),
        )
    except ValueError as e:
        # P1（2026-10-24）：导出超限/类型不支持属业务拒绝，必须映射 4xx。
        # 全库没有 ValueError→400 的全局 handler（INFRA_EXCEPTIONS 也明确移除了
        # ValueError），不在这里转换就会变成 500「服务器内部错误」，
        # 用户看不到「超过 10000 条，请缩小范围」这句可操作提示。
        raise HTTPException(status_code=400, detail=str(e)) from e

    filename = f'{report_type}_report.xlsx'
    # StreamingResponse 会迭代 content，bytes 会被按 int 迭代（AttributeError）；此处统一为 chunk 序列
    content = [buffer] if isinstance(buffer, bytes) else buffer
    return StreamingResponse(
        content,
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename={filename}'},
    )
