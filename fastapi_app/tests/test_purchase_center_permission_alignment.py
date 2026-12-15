"""采购中心接口的权限对齐回归测试。

背景：导航/权限树里「采购中心」的权限码是 purchase_center_manage，而接口原先只认
product_manage，导致管理员按导航勾选权限后接口仍返回 403。

这里锁定修复后的口径：这些接口接受「任一相关权限」，且未授予相关权限的用户仍被拒绝。
（「物料计算器」「来料登记」权限码对应的页面与接口已下线删除。）
"""
from unittest.mock import AsyncMock, patch

import pytest

from fastapi_app.core.deps import _get_user_with_permissions
from fastapi_app.main import app
from fastapi_app.shared_models import Permission, User

_UNPROCESSED = {'orders': [], 'total': 0, 'pages': 1, 'current_page': 1, 'latest_sync_time': None}


def _use_user_with(codes: list[str]) -> None:
    """把当前请求的用户替换为「仅持有这些权限码」的普通用户。"""
    async def override():
        user = User(username='tmp', password='x', is_super=False, status=True)
        user.permissions = [Permission(name=c, code=c) for c in codes]
        return user
    app.dependency_overrides[_get_user_with_permissions] = override


@pytest.mark.asyncio
async def test_purchase_center_manage_can_read_unprocessed_orders(client):
    """勾选「采购中心」的用户应能读取待审核订单（原先 403）。"""
    _use_user_with(['purchase_center_manage'])
    with patch('fastapi_app.services.purchase_center_service.get_unprocessed_orders', AsyncMock(return_value=_UNPROCESSED)):
        resp = await client.get('/api/v1/purchase-center/unprocessed-orders')
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_product_manage_still_passes_guard(client):
    """原有的「产品清单」权限用户不受影响。"""
    _use_user_with(['product_manage'])
    with patch('fastapi_app.services.purchase_center_service.get_unprocessed_orders', AsyncMock(return_value=_UNPROCESSED)):
        resp = await client.get('/api/v1/purchase-center/unprocessed-orders')
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_unrelated_permission_still_denied(client):
    """不相关权限（如供应商管理）仍须被拒绝，避免放行口径过宽。"""
    _use_user_with(['supplier_manage'])
    resp = await client.get('/api/v1/purchase-center/unprocessed-orders')
    assert resp.status_code == 403
