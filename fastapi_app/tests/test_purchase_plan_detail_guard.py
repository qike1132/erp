"""出货计划明细行的状态守卫（2026-12-07，owner 裁定按**出货量**判定）。

背景：`update_detail` / `delete_detail` 原先**完全不读状态**，已出清的行也能改能删。
删除已出货明细会让那笔出货被 FIFO 静默改分配到同客户同产品的其它计划行
（`fifo_allocation.allocate_fifo` 按 plan_date ASC 重排），其它行「已出 / 待出」数字
无声变化，用户看不出来。

判定口径（owner 2026-12-07 选定「出货量」）：
    守卫判据 = 该明细行的**实时 FIFO 出货量** >= 计划数量 → 已出清 → 409 拒绝
    部分出货（shipped < quantity）→ **允许**改/删（owner 明确「部分出货允许删」）

为什么不用主单 status：该字段是整单汇总（`purchase_plan_shipment._recalc_plan_status`），
粒度太粗 —— 同一主单里未出货的行会被误拦。

为什么不用生产量：生产量口径（DailyProductionRecord，产品级、不分客户、回看 1 个月）
与改/删时的 FIFO 重分配（StockOut，按客户+产品、回看 12 个月）不是同一套，
按它守卫会放过真正的重分配风险、也会误拦（别的客户生产过同产品）。
"""
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from fastapi_app.core.exceptions import ConflictError, ServiceUnavailableError
from fastapi_app.services import purchase_plan_crud_ops as ops
from fastapi_app.shared_models import PurchasePlanDetail


def _detail(detail_id=1, quantity=100, plan_date=date(2026, 4, 15)):
    """真实的 ORM 实例（不落库）：to_dict / 字段赋值行为与生产一致。"""
    return PurchasePlanDetail(
        id=detail_id, plan_id=7, product_id=3, product_name='产品A',
        barcode='6901', plan_date=plan_date, quantity=quantity,
        shipped_qty=0, remark='',
    )


def _plan_row(plan_month='2026-04', customer_name='客户甲'):
    return (plan_month, customer_name)


async def _run_update(detail, shipped_qty, **kwargs):
    """跑 update_detail，桩掉 DB 取数与 FIFO，返回 (result | exception)。"""
    db = AsyncMock()
    with (
        patch.object(ops, '_get_shipped_fifo_map_safe',
                     AsyncMock(return_value=({detail.id: shipped_qty}, False))),
        patch.object(ops, '_validate_order_remaining', AsyncMock()),
        patch.object(ops, '_log_action', AsyncMock()),
        patch.object(ops, '_invalidate_plan_caches', AsyncMock()),
        patch.object(ops, 'publish_stock_event', AsyncMock()),
        patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
    ):
        # 第一次 execute 取明细，第二次取主单 (plan_month, customer_name)
        db.execute = AsyncMock(side_effect=[
            _Scalars(detail), _First(_plan_row()),
        ])
        return await ops.update_detail(db, detail.id, **kwargs)


async def _run_delete(detail, shipped_qty):
    db = AsyncMock()
    with (
        patch.object(ops, '_get_shipped_fifo_map_safe',
                     AsyncMock(return_value=({detail.id: shipped_qty}, False))),
        patch.object(ops, '_invalidate_plan_caches', AsyncMock()),
        patch.object(ops, 'publish_stock_event', AsyncMock()),
        patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
    ):
        db.execute = AsyncMock(side_effect=[
            _Scalars(detail), _First((detail.plan_id, '2026-04')),
        ])
        return await ops.delete_detail(db, detail.id)


class _Scalars:
    def __init__(self, obj):
        self._obj = obj

    def scalar_one_or_none(self):
        return self._obj


class _First:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _RecordingDelete:
    """db.delete 的替身：记录被删对象，且返回 awaitable（生产里它是协程）。"""

    def __init__(self):
        self.deleted = []

    async def __call__(self, obj):
        self.deleted.append(obj)


class TestUpdateDetailGuard:
    async def test_rejects_when_fully_shipped(self):
        """已出清（出货量 >= 数量）→ 409，且不得落库。"""
        d = _detail(quantity=100)
        with pytest.raises(ConflictError) as exc:
            await _run_update(d, shipped_qty=100, quantity=50)

        assert '已出清' in str(exc.value)

    async def test_rejects_when_over_shipped(self):
        """出货量 > 数量（历史脏数据/超发）同样算已出清 → 409。"""
        d = _detail(quantity=100)
        with pytest.raises(ConflictError):
            await _run_update(d, shipped_qty=120, quantity=200)

    async def test_allows_partial_shipped_quantity_change(self):
        """部分出货 → 允许改数量（owner 明确允许）。"""
        d = _detail(quantity=100)
        result = await _run_update(d, shipped_qty=40, quantity=80)

        assert d.quantity == 80
        assert result['quantity'] == 80

    async def test_allows_partial_shipped_date_change(self):
        """部分出货 → 允许改日期（跨月校验另算，本例同月）。"""
        d = _detail(quantity=100)
        await _run_update(d, shipped_qty=40, plan_date='2026-04-20')

        assert d.plan_date == date(2026, 4, 20)

    async def test_rejects_quantity_below_shipped(self):
        """部分出货但把数量改到低于已出货量 → 400。

        放行会让 FIFO 把多出的出货挤到别的行，造成负「待出」。
        """
        d = _detail(quantity=100)
        with pytest.raises(ValueError) as exc:
            await _run_update(d, shipped_qty=60, quantity=50)

        assert '已出货' in str(exc.value)

    async def test_allows_when_not_shipped_at_all(self):
        """完全没出货 → 自由改。"""
        d = _detail(quantity=100)
        result = await _run_update(d, shipped_qty=0, quantity=1)

        assert result['quantity'] == 1

    async def test_remark_only_edit_still_blocked_when_shipped(self):
        """已出清时连备注也不许改 —— 守卫按行状态，不按字段。"""
        d = _detail(quantity=100)
        with pytest.raises(ConflictError):
            await _run_update(d, shipped_qty=100, remark='改个备注')


class TestGuardOnFifoDegraded:
    """FIFO 降级时判据不可信 —— 必须**拒绝**而非放行（OCR 评审 High）。

    放行等于把「查询挂了」当成「这行没出货」，已出清的行就能被改/删，
    而重分配风险正是本次要防的。前端 shipped_degraded 只覆盖「列表查询时已降级」，
    用户打开弹窗后才降级的情况只能靠后端兜住。
    """

    async def test_update_rejects_when_fifo_degraded(self):
        d = _detail(quantity=100)
        db = AsyncMock()
        with (
            patch.object(ops, '_get_shipped_fifo_map_safe',
                         AsyncMock(return_value=({}, True))),
            patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
        ):
            db.execute = AsyncMock(side_effect=[_Scalars(d), _First(_plan_row())])
            with pytest.raises(ServiceUnavailableError) as exc:
                await ops.update_detail(db, d.id, quantity=50)

        assert '出货数据' in str(exc.value)

    async def test_delete_rejects_when_fifo_degraded(self):
        d = _detail(quantity=100)
        recorder = _RecordingDelete()
        db = AsyncMock()
        db.delete = recorder
        with (
            patch.object(ops, '_get_shipped_fifo_map_safe',
                         AsyncMock(return_value=({}, True))),
            patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
        ):
            db.execute = AsyncMock(side_effect=[
                _Scalars(d), _First(('2026-04', '客户甲')),
            ])
            with pytest.raises(ServiceUnavailableError):
                await ops.delete_detail(db, d.id)

        assert recorder.deleted == [], 'FIFO 降级时不得删除（判据不可信）'


class TestDeleteDetailGuard:
    async def test_rejects_when_fully_shipped(self):
        """已出清 → 409，且不得删除。"""
        d = _detail(quantity=100)
        recorder = _RecordingDelete()

        db = AsyncMock()
        db.delete = recorder
        with (
            patch.object(ops, '_get_shipped_fifo_map_safe',
                         AsyncMock(return_value=({d.id: 100}, False))),
            patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
        ):
            db.execute = AsyncMock(side_effect=[
                _Scalars(d), _First(('2026-04', '客户甲')),
            ])
            with pytest.raises(ConflictError):
                await ops.delete_detail(db, d.id)

        assert recorder.deleted == [], '已出清的行被删除了'

    async def test_allows_partial_shipped_delete(self):
        """部分出货 → 允许删（owner 2026-12-07 明确「部分出货允许删」）。"""
        d = _detail(quantity=100)
        recorder = _RecordingDelete()

        db = AsyncMock()
        db.delete = recorder
        with (
            patch.object(ops, '_get_shipped_fifo_map_safe',
                         AsyncMock(return_value=({d.id: 40}, False))),
            patch.object(ops, '_invalidate_plan_caches', AsyncMock()),
            patch.object(ops, 'publish_stock_event', AsyncMock()),
            patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
        ):
            db.execute = AsyncMock(side_effect=[
                _Scalars(d), _First(('2026-04', '客户甲')),
            ])
            await ops.delete_detail(db, d.id)

        assert recorder.deleted == [d], '部分出货的行应允许删除'

    async def test_allows_unshipped_delete(self):
        """完全没出货 → 允许删。"""
        d = _detail(quantity=100)
        recorder = _RecordingDelete()

        db = AsyncMock()
        db.delete = recorder
        with (
            patch.object(ops, '_get_shipped_fifo_map_safe',
                         AsyncMock(return_value=({d.id: 0}, False))),
            patch.object(ops, '_invalidate_plan_caches', AsyncMock()),
            patch.object(ops, 'publish_stock_event', AsyncMock()),
            patch.object(ops, '_schedule_post_commit', lambda _db, _cb: None),
        ):
            db.execute = AsyncMock(side_effect=[
                _Scalars(d), _First(('2026-04', '客户甲')),
            ])
            await ops.delete_detail(db, d.id)

        assert recorder.deleted == [d]
