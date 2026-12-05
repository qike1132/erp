"""D5 回归：生产记录的 product_id 必须有外键 + 写入前校验（2026-12-04 审核）。

分三层守住，每一层单独都能变红：

1. **模型层**：`daily_production_record.product_id` 必须带 ForeignKey（否则又是一张
   只存裸 id 的表，产品删除后留悬空行）；
2. **服务层**：`assert_product_exists` 对不存在的 id 抛 ValueError（→ db_transaction
   映射为 400），对 None 放行（未匹配产品档案是合法状态）；
3. **迁移层**：迁移 129 用 NOT VALID 加约束（不扫表锁表），并先清理存量孤儿。

服务层用最小 fake session（只实现本函数用到的 `execute`），不依赖真实库；
DB 级那条用真实库，库不可达时 skip 而不是假绿。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from fastapi_app.services.daily_production_service import assert_product_exists
from fastapi_app.shared_models import DailyProductionRecord

_APP_ROOT = Path(__file__).resolve().parents[1]
_MIGRATION = _APP_ROOT.parent / 'migrations' / 'versions' / 'pg_standalone_129_dpr_product_fk.py'


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _RecordingSession:
    """把 where 条件里的绑定值解析出来的极简替身：按调用顺序返回预置结果。"""

    def __init__(self, results: list):
        self._results = list(results)
        self.call_count = 0

    async def execute(self, _stmt):
        value = self._results[self.call_count] if self.call_count < len(self._results) else None
        self.call_count += 1
        return _FakeResult(value)


def test_model_has_foreign_key_on_product_id():
    col = DailyProductionRecord.__table__.c.product_id
    fks = list(col.foreign_keys)
    assert fks, 'product_id 没有外键——产品删除后会留悬空 id'
    fk = fks[0]
    assert fk.column.table.name == 'product', f'外键指向 {fk.column.table.name}，应为 product'
    assert fk.ondelete == 'SET NULL', (
        f'ondelete 应为 SET NULL（保留生产记录本身），实际 {fk.ondelete}'
    )
    assert col.nullable, 'product_id 必须可空：未匹配产品档案的生产记录是合法状态'


def test_customer_id_and_product_id_use_same_ondelete():
    """同表两个外键口径一致，避免将来只改一个。"""
    dpr = DailyProductionRecord.__table__
    ondeletes = {
        name: next(iter(dpr.c[name].foreign_keys)).ondelete
        for name in ('product_id', 'customer_id')
    }
    assert ondeletes['product_id'] == ondeletes['customer_id'] == 'SET NULL', ondeletes


@pytest.mark.asyncio
async def test_assert_product_exists_rejects_unknown_id():
    session = _RecordingSession(results=[None])  # 查不到该 id
    with pytest.raises(ValueError) as exc:
        await assert_product_exists(session, 987654321)
    assert '产品不存在' in str(exc.value)
    assert session.call_count == 1, '必须真的查一次库（不能只凭参数判断）'


@pytest.mark.asyncio
async def test_assert_product_exists_allows_none():
    session = _RecordingSession(results=[])
    await assert_product_exists(session, None)
    assert session.call_count == 0, 'product_id 为 None 时不应发起查询'


@pytest.mark.asyncio
async def test_assert_product_exists_accepts_existing_product():
    session = _RecordingSession(results=[42])  # 查到了 id
    await assert_product_exists(session, 42)
    assert session.call_count == 1


@pytest.mark.asyncio
async def test_db_rejects_orphan_product_id():
    """第二道闸：即使应用层漏网，DB 外键也必须拒绝孤儿 id（Red→Green 锚点）。

    同时证明迁移真的加上了约束——只加模型声明而没跑迁移时这条会失败。
    库不可达（非提权读不到 .env 口令）时 skip：这种情况下的失败是环境问题，
    不能算通过，也不能算代码错。
    """
    try:
        from fastapi_app.core.database import get_async_db_context, init_async_engine
        init_async_engine()
        ctx = get_async_db_context()
        db = await ctx.__aenter__()
    except Exception as exc:  # noqa: BLE001 - 环境不可用即 skip，理由见 docstring
        pytest.skip(f'测试库不可达，跳过 DB 级外键校验：{type(exc).__name__}: {exc}')

    try:
        db.add(DailyProductionRecord(
            department='packaging',
            product_id=987654322,  # 不存在的产品
            product_name='D5 孤儿行',
            barcode='',
            quantity=1,
            unit_price=0,
        ))
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()
    finally:
        await ctx.__aexit__(None, None, None)


def test_migration_uses_not_valid_and_cleans_orphans():
    text = _MIGRATION.read_text(encoding='utf-8')
    assert 'NOT VALID' in text, 'ADD CONSTRAINT 必须带 NOT VALID（否则大表要全表扫描/长锁）'
    assert 'NOT EXISTS' in text, '迁移必须先清理存量孤儿，否则约束加不上（存量行未校验但新行会失败）'
    assert 'SET NULL' in text, '孤儿应置 NULL（保留生产记录），不是删行'
    assert 'VALIDATE CONSTRAINT' in text, (
        'docstring 必须告知运维如何 VALIDATE（本迁移刻意不做全表校验）'
    )
