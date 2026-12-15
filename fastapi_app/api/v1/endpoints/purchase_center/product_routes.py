"""
采购中心 — 产品/BOM 相关路由

提供 BOM 查询/保存/复制等 HTTP 端点。
"""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import DisconnectionError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.api.v1.endpoints.purchase_center.schemas import (
    BomCopyRequest,
    BomSaveRequest,
)
from fastapi_app.core.cache import CacheDomain
from fastapi_app.core.cache_invalidation import InvalidationStrategy, cache_mgr
from fastapi_app.core.database import get_async_db as get_db
from fastapi_app.core.database import get_async_read_db as get_read_db
from fastapi_app.core.deps import require_permission
from fastapi_app.core.exceptions import db_transaction
from fastapi_app.core.logger import logger
from fastapi_app.core.response import success_response
from fastapi_app.schemas.purchase_center import (
    ActionResponse,
    ProductBomResponse,
    ProductListResponse,
)
from fastapi_app.services import purchase_center_service as svc
from fastapi_app.services.purchase._auto_generate import schedule_bom_saved_side_effects

router = APIRouter()


@router.get('/products/search', response_model=ProductListResponse)
async def api_search_products_for_bom_copy(
    keyword: str = Query(..., min_length=1, description='搜索关键词'),
    db: AsyncSession = Depends(get_read_db),
    _current_user=Depends(require_permission('product_manage')),
) -> dict[str, Any]:
    """搜索产品（用于 BOM 复制场景）。

    Args:
        keyword: 搜索关键词，至少 1 个字符。
        db: 异步数据库会话（只读副本）。
        _current_user: 当前登录用户（权限校验依赖）。

    Returns:
        dict[str, Any]: 包含 success 标志和产品列表的字典。

    Raises:
        HTTPException 400: 未输入搜索关键词。
        HTTPException 500: 数据库操作异常。
    """
    if not keyword:
        raise HTTPException(status_code=400, detail='请输入搜索关键词')
    try:
        products = await svc.search_products_for_bom_copy(db, keyword)
        return success_response(products=products)
    except (OperationalError, DisconnectionError, SQLAlchemyError) as e:
        logger.exception('搜索产品失败（BOM复制）: keyword=%s', keyword)
        raise HTTPException(status_code=500, detail='操作失败，请稍后重试') from e


@router.get('/product/{product_id}/bom', response_model=ProductBomResponse)
async def api_get_product_bom(
    product_id: int,
    db: AsyncSession = Depends(get_read_db),
    _current_user=Depends(require_permission('product_manage')),
) -> dict[str, Any]:
    """获取产品 BOM 详情。

    Args:
        product_id: 产品 ID。
        db: 异步数据库会话（只读副本）。
        _current_user: 当前登录用户（权限校验依赖）。

    Returns:
        dict[str, Any]: 包含 success 标志、product 信息和 materials 列表的字典。

    Raises:
        HTTPException 404: 产品不存在。
        HTTPException 500: 数据库操作异常。
    """
    try:
        result = await svc.get_product_bom(db, product_id)
    except (OperationalError, DisconnectionError, SQLAlchemyError) as e:
        logger.exception('获取产品BOM失败: product_id=%s', product_id)
        raise HTTPException(status_code=500, detail='操作失败，请稍后重试') from e
    if not result:
        raise HTTPException(status_code=404, detail='产品不存在')
    materials = result.pop('materials')
    return success_response(product=result, materials=materials)


@router.post('/product/{product_id}/bom', response_model=ActionResponse)
async def api_save_product_bom(
    product_id: int,
    data: BomSaveRequest,
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(require_permission('product_manage')),
) -> dict[str, Any]:
    """保存产品 BOM 数据。

    Args:
        product_id: 产品 ID。
        data: BOM 保存请求数据。
        db: 异步数据库会话。
        _current_user: 当前登录用户（权限校验依赖）。

    Returns:
        dict[str, Any]: 包含 success 标志和 message 的字典。

    Raises:
        HTTPException 500: 保存失败。
    """
    try:
        async with db_transaction(db):
            msg = await svc.save_product_bom(db, product_id, data.model_dump(), _current_user.username)
            # BOM 改动提交后：删空则撤销该产品尚未完成的采购单，随后自动生成（见 _auto_generate）
            schedule_bom_saved_side_effects(db, product_id)
    except (SQLAlchemyError, RuntimeError) as e:
        logger.exception('保存BOM数据失败: product_id=%s', product_id)
        raise HTTPException(status_code=500, detail='保存失败，请稍后重试') from e
    await cache_mgr.invalidate(InvalidationStrategy.DOMAIN, CacheDomain.PRODUCT)
    # BOM 保存改变了 unprocessed 行的逐 SKU has_bom；该列表有 30s Redis 缓存。
    # 自动生成副作用可能失败或尚未完成，这里显式失效采购列表的 L2 缓存
    # （PURCHASE 策略只清当前 worker 的 L1，不能跨进程清 Redis）。
    await cache_mgr.invalidate(InvalidationStrategy.PATTERN, 'orders:unprocessed:*')
    return success_response(message=msg)


@router.get('/products/{source_product_id}/bom-preview')
async def api_get_bom_preview(
    source_product_id: int,
    db: AsyncSession = Depends(get_read_db),
    _current_user=Depends(require_permission('product_manage')),
) -> dict[str, Any]:
    """预览源产品的 BOM（用于复制前确认）。

    Args:
        source_product_id: 源产品 ID。
        db: 异步数据库会话（只读副本）。
        _current_user: 当前登录用户（权限校验依赖）。

    Returns:
        dict[str, Any]: 包含 success 标志和 BOM 预览数据的字典。
    """
    async with db_transaction(db, commit=False):
        result = await svc.get_bom_preview(db, source_product_id)
    return success_response(**{**result})


@router.post('/products/{target_product_id}/copy-bom', response_model=ActionResponse)
async def api_copy_bom_to_product(
    target_product_id: int,
    data: BomCopyRequest,
    db: AsyncSession = Depends(get_db),
    _current_user=Depends(require_permission('product_manage')),
) -> dict[str, Any]:
    """将源产品 BOM 复制到目标产品。

    Args:
        target_product_id: 目标产品 ID。
        data: BOM 复制请求，包含源产品 ID 和是否覆盖标志。
        db: 异步数据库会话。
        _current_user: 当前登录用户（权限校验依赖）。

    Returns:
        dict[str, Any]: 包含 success 标志和复制结果的字典。

    Raises:
        HTTPException 409: 目标产品已有 BOM（冲突）。
    """
    try:
        async with db_transaction(db):
            result = await svc.copy_bom_to_product(db, target_product_id, data.model_dump())
            # 2026-11-16 上线前审计 A-8：复制 BOM 与「保存 BOM」写的是同一批表，
            # 但这里原先只写表、不注册副作用 —— 目标产品的待生成行与已有 pending 单
            # 都停在复制前的状态，而前端复制完只 reload，用户看不到任何提示。
            schedule_bom_saved_side_effects(db, target_product_id)
    except HTTPException as e:
        if e.status_code == 400 and '目标产品已有BOM' in e.detail:
            raise HTTPException(status_code=409, detail=e.detail, headers={'has_existing_bom': 'true'}) from e
        raise
    await cache_mgr.invalidate(InvalidationStrategy.DOMAIN, CacheDomain.PRODUCT)
    # 与保存路径同口径：复制同样改变了 unprocessed 行的逐 SKU has_bom（30s Redis 缓存）
    await cache_mgr.invalidate(InvalidationStrategy.PATTERN, 'orders:unprocessed:*')
    return success_response(**{**result})
