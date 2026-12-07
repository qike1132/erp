"""明细编辑/删除端点的 HTTP 状态码契约（2026-12-07）。

服务层抛 ConflictError（已出清）/ ValueError（数量低于已出货、跨月、订单余量不足），
端点经 `db_transaction` 转换成 HTTP 状态码。本文件钉住转换结果，避免守卫被静默
降级成 400 或 500 —— 前端按 409 决定「刷新列表并关闭弹窗」，按 400 决定
「保留草稿让用户改」，两者恢复动作完全不同。
"""
from unittest.mock import AsyncMock, patch

import pytest

from fastapi_app.core.exceptions import ConflictError, ServiceUnavailableError


class TestDetailGuardStatusCodes:
    @pytest.mark.asyncio
    async def test_update_detail_fully_shipped_returns_409(self, client):
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.update_detail = AsyncMock(
                side_effect=ConflictError('该行已出货 100 件，已出清，不能修改或删除。')
            )
            resp = await client.put('/api/v1/plans/details/1', json={'quantity': 50})

        assert resp.status_code == 409, '已出清必须 409（前端据此刷新并关弹窗）'
        assert '已出清' in resp.json()['detail']

    @pytest.mark.asyncio
    async def test_delete_detail_fully_shipped_returns_409(self, client):
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.delete_detail = AsyncMock(
                side_effect=ConflictError('该行已出货 100 件，已出清，不能修改或删除。')
            )
            resp = await client.delete('/api/v1/plans/details/1')

        assert resp.status_code == 409
        assert '已出清' in resp.json()['detail']

    @pytest.mark.asyncio
    async def test_update_detail_below_shipped_returns_400(self, client):
        """数量低于已出货量是参数问题 → 400（前端保留草稿让用户改）。"""
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.update_detail = AsyncMock(
                side_effect=ValueError('数量不能低于已出货的 60 件（当前计划 100 件）')
            )
            resp = await client.put('/api/v1/plans/details/1', json={'quantity': 50})

        assert resp.status_code == 400
        assert '已出货' in resp.json()['detail']

    @pytest.mark.asyncio
    async def test_update_detail_cross_month_returns_400(self, client):
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.update_detail = AsyncMock(
                side_effect=ValueError('计划日期 2026-11-30 与计划月份 2026-12 不一致，不允许跨月')
            )
            resp = await client.put('/api/v1/plans/details/1', json={'plan_date': '2026-11-30'})

        assert resp.status_code == 400
        assert '跨月' in resp.json()['detail']

    @pytest.mark.asyncio
    async def test_partial_shipped_delete_still_200(self, client):
        """部分出货允许删（owner 裁定）→ 200，不被守卫误拦。"""
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.delete_detail = AsyncMock(return_value=None)
            resp = await client.delete('/api/v1/plans/details/1')

        assert resp.status_code == 200
        assert resp.json()['success'] is True

    @pytest.mark.asyncio
    async def test_fifo_degraded_returns_503(self, client):
        """出货 FIFO 降级 → 503（判据不可信，拒绝而非放行）。

        前端按 503 提示「稍后重试」并保留草稿，与 409（刷新列表）区分。
        """
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.update_detail = AsyncMock(
                side_effect=ServiceUnavailableError('出货数据暂时获取失败，无法确认该行是否已出清，请稍后重试。')
            )
            resp = await client.put('/api/v1/plans/details/1', json={'quantity': 50})

        assert resp.status_code == 503
        assert '出货数据' in resp.json()['detail']

    @pytest.mark.asyncio
    async def test_fifo_degraded_delete_returns_503(self, client):
        with patch('fastapi_app.api.v1.endpoints.purchase_plan.purchase_plan_service') as svc:
            svc.delete_detail = AsyncMock(
                side_effect=ServiceUnavailableError('出货数据暂时获取失败，无法确认该行是否已出清，请稍后重试。')
            )
            resp = await client.delete('/api/v1/plans/details/1')

        assert resp.status_code == 503
