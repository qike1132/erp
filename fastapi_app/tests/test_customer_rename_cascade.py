"""客户改名级联回归测试（2026-11-30 报障：改名后 /stock 仍显示旧客户名）。"""
from unittest.mock import AsyncMock, MagicMock

import pytest

from fastapi_app.services.customer_rename import (
    CUSTOMER_NAME_REF_COLUMNS,
    rename_customer_references,
)

OLD = '深圳市束光文化科技有限公司'
NEW = '哈小浪'

# 独立硬编码的期望清单：**不能**由 CUSTOMER_NAME_REF_COLUMNS 自身派生，否则漏登记
# 一项时期望值跟着少一项，测试恒绿（2026-11-30 评审实害：staging_purchase_plan 漏登记
# 时全绿）。新增带客户名冗余列的表时，这里和 customer_rename.py 必须同步出现。
EXPECTED_LABELS = frozenset({
    'order.customer',
    'stock_in.customer',
    'stock_out.customer',
    'stock_return.customer',
    'daily_production_record.customer_name',
    'packaging_record.customer',
    'production_plan.customer_name',
    'case_movement.customer',
    'inventory_log.customer',
    'outsource_shipment.customer',
    'purchase_order.customer_name',
    'purchase_order_item.customer_name',
    'purchase_plans.customer_name',
    'shipment_records.customer_name',
    'staging_order.customer',
    'staging_stock_in.customer',
    'staging_stock_out.customer',
    'staging_purchase_plan.customer_name',
})

# 审计/快照语义的列：**故意不改**，误加进清单会破坏历史记录。
EXCLUDED_LABELS = frozenset({
    'customer_access_log.customer_name',
    'finished_stock_remark.customer_name',
})


class TestCustomerRenameReferences:
    def test_stock_row_sources_are_registered(self):
        """/stock 客户列直接取自这四张表的冗余列；漏登记 = 改完名库存页还是旧名。"""
        labels = {f'{model.__tablename__}.{column}' for model, column in CUSTOMER_NAME_REF_COLUMNS}
        assert {
            'stock_in.customer',
            'stock_out.customer',
            'order.customer',
            'daily_production_record.customer_name',
        } <= labels

    def test_registered_columns_match_independent_expected_set(self):
        """清单必须与硬编码期望集**完全一致**（漏表和多表都要变红）。"""
        labels = {f'{model.__tablename__}.{column}' for model, column in CUSTOMER_NAME_REF_COLUMNS}
        assert labels == EXPECTED_LABELS
        assert not (labels & EXCLUDED_LABELS), f'审计/快照列不应被级联：{labels & EXCLUDED_LABELS}'

    @pytest.mark.asyncio
    async def test_updates_every_registered_column(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=MagicMock(rowcount=0))

        await rename_customer_references(db, OLD, NEW)

        assert db.execute.await_count == len(CUSTOMER_NAME_REF_COLUMNS)
        for (model, column), call in zip(CUSTOMER_NAME_REF_COLUMNS, db.execute.await_args_list, strict=True):
            sql = str(call.args[0].compile(compile_kwargs={'literal_binds': True}))
            # 表名可能被引号包裹（"order" 是保留字）
            assert sql.startswith(f'UPDATE "{model.__tablename__}" ') or sql.startswith(
                f'UPDATE {model.__tablename__} '
            )
            # 方向必须是「旧名 → 新名」（SET 新名、WHERE 旧名），反了会改掉别的客户
            assert f"{column}='{NEW}'" in sql
            assert f"{column} = '{OLD}'" in sql

    @pytest.mark.asyncio
    async def test_skips_when_name_unchanged(self):
        db = AsyncMock()
        await rename_customer_references(db, OLD, OLD)
        assert db.execute.await_count == 0

    @pytest.mark.asyncio
    async def test_returns_only_updated_columns(self):
        db = AsyncMock()
        db.execute = AsyncMock(return_value=MagicMock(rowcount=3))

        updated = await rename_customer_references(db, OLD, NEW)

        assert updated['stock_in.customer'] == 3
        assert set(updated) == EXPECTED_LABELS


class TestUpdateCustomerCascade:
    @pytest.fixture
    def customer(self):
        c = MagicMock()
        c.id = 1
        c.name = OLD
        return c

    @pytest.fixture
    def db(self, customer):
        session = AsyncMock()
        session.get = AsyncMock(return_value=customer)
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        session.execute = AsyncMock(return_value=result)
        return session

    @pytest.fixture
    def spies(self, monkeypatch):
        from fastapi_app.services import customer_service

        record = {'cascade': [], 'stock_invalidated': 0, 'stock_scheduled': 0, 'customer_scheduled': 0}

        async def fake_rename(db_arg, old, new):
            record['cascade'].append((old, new))
            return {'stock_in.customer': 2}

        async def fake_stock_invalidate():
            record['stock_invalidated'] += 1

        async def fake_customer_invalidate():
            return None

        def fake_schedule_stock(db_arg):
            record['stock_scheduled'] += 1

        def fake_schedule_customer(db_arg):
            record['customer_scheduled'] += 1

        monkeypatch.setattr('fastapi_app.services.customer_rename.rename_customer_references', fake_rename)
        monkeypatch.setattr(customer_service, '_invalidate_stock_caches', fake_stock_invalidate)
        monkeypatch.setattr(customer_service, '_schedule_stock_cache_invalidation', fake_schedule_stock)
        monkeypatch.setattr(customer_service, '_invalidate_customer_cache', fake_customer_invalidate)
        monkeypatch.setattr(customer_service, '_schedule_customer_cache_invalidation', fake_schedule_customer)
        return record

    @pytest.mark.asyncio
    async def test_rename_cascades_and_invalidates_stock_cache(self, db, customer, spies):
        from fastapi_app.services.customer_service import update_customer

        await update_customer(db, 1, NEW, None, None, None, None, None)

        assert customer.name == NEW
        assert spies['cascade'] == [(OLD, NEW)]
        # 库存缓存必须在改名后失效，否则 /stock 最多再显示 120 秒旧名
        assert spies['stock_invalidated'] == 1
        assert spies['stock_scheduled'] == 1

    @pytest.mark.asyncio
    async def test_status_only_update_does_not_cascade(self, db, customer, spies):
        from fastapi_app.services.customer_service import update_customer

        await update_customer(db, 1, None, None, None, None, None, False)

        assert spies['cascade'] == []
        assert spies['stock_invalidated'] == 0
        assert spies['customer_scheduled'] == 1
