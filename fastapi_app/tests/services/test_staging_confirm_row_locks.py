"""暂存三确认的初始 SELECT 必须锁住 PENDING 行（2026-12-02 审计 H-1）。

拦哪种错：把 `.order_by(id).with_for_update()` 从任一 confirm 的初始 SELECT 上删掉，
两个并发/双击请求就会读到同一批 PENDING 行，各自建正式记录（订单重复、库存重复增减）。
本测试只锁 SQL 形状；真实并发行为见 `tests/test_staging_confirm_real_concurrency.py`
（两条独立连接、独立事务同时确认，断言只产生一条正式记录）。
"""
import pytest

from fastapi_app.services.staging import order as staging_order_mod
from fastapi_app.services.staging import stockin as staging_stockin_mod
from fastapi_app.services.staging import stockout as staging_stockout_mod
from fastapi_app.shared_models import StagingOrder, StagingStockIn, StagingStockOut


class _Scalars:
    def all(self) -> list:
        return []


class _Result:
    def scalars(self) -> _Scalars:
        return _Scalars()


class _RecordingDB:
    """只实现 execute：空结果让 confirm 在锁语句后立即返回。"""

    def __init__(self) -> None:
        self.statements: list = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result()


CASES = [
    (staging_order_mod.confirm_staging_orders, StagingOrder),
    (staging_stockin_mod.confirm_staging_stockins, StagingStockIn),
    (staging_stockout_mod.confirm_staging_stockouts, StagingStockOut),
]


@pytest.mark.parametrize(('confirm', 'model'), CASES)
async def test_confirm_initial_select_locks_rows(confirm, model):
    db = _RecordingDB()

    confirmed, errors = await confirm(db, 'u7:default')

    assert confirmed == 0 and errors, '空结果应落到「没有可确认」分支'
    statement = db.statements[0]
    assert getattr(statement, '_for_update_arg', None) is not None, (
        f'{model.__tablename__} 的确认 SELECT 缺少 FOR UPDATE：{statement}'
    )
    assert getattr(statement, '_order_by_clauses', None), (
        f'{model.__tablename__} 的确认 SELECT 缺少 ORDER BY id：{statement}'
    )
    assert 'for update' in str(statement).lower()
    assert 'order by' in str(statement).lower()
