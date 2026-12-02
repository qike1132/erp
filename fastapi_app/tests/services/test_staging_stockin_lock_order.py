"""暂存备货确认的锁序：必须先锁 Product，再 add StockIn（2026-12-02 复审 Low）。

旧实现 `db.add(StockIn)` 在 `get_product_for_update` 之前；当前只靠
`autoflush=False` 才没有先发 INSERT。若换 autoflush=True 的会话，FK KEY SHARE
会先落库，随后升级 FOR UPDATE，复现 H-2 的 40P01 死锁环。
"""
from types import SimpleNamespace

from fastapi_app.core.state_machine import StagingStatus
from fastapi_app.services.staging import stockin as stockin_mod
from fastapi_app.shared_models import StagingStockIn


class _Scalars:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return list(self._rows)


class _Result:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def scalars(self) -> _Scalars:
        return _Scalars(self._rows)


class _Cursor:
    rowcount = 0

    def scalars(self):
        return self

    def all(self):
        return []


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _FakeDB:
    def __init__(self, rows: list) -> None:
        self._rows = rows
        self._select_done = False
        self.events: list[tuple] = []

    async def execute(self, _stmt):
        if not self._select_done:
            self._select_done = True
            return _Result(self._rows)
        return _Cursor()

    def begin_nested(self) -> _Savepoint:
        return _Savepoint()

    def add(self, obj) -> None:
        self.events.append(('add', type(obj).__name__))

    async def flush(self) -> None:
        self.events.append(('flush',))


def _product():
    return SimpleNamespace(id=1, name='P-1', factory=None, current_stock=0, version=1)


def _stockin_row() -> StagingStockIn:
    row = StagingStockIn(
        session_id='u7:default', customer='C1', product_name='P-1',
        product_id=1, quantity=5, note='',
    )
    row.is_validated = True
    row.status = StagingStatus.PENDING
    return row


def _value(value):
    async def _inner(*_a, **_kw):
        return value
    return _inner()


async def _noop_async(*_a, **_kw):
    return None


async def test_stockin_locks_product_before_add(monkeypatch):
    db = _FakeDB([_stockin_row()])
    events = db.events
    product = _product()

    async def _lock(_db, pid):
        events.append(('lock_product', pid))
        return product

    async def _apply(_db, _product, quantity):
        events.append(('apply_stock', quantity))
        return _product

    monkeypatch.setattr(
        'fastapi_app.shared.stock_concurrency.get_product_for_update', _lock)
    monkeypatch.setattr(
        'fastapi_app.shared.stock_concurrency.apply_stock_delta_locked', _apply)
    monkeypatch.setattr(
        stockin_mod, 'generate_stockin_number', lambda *_a, **_kw: _value('SI-LOCK-1'))
    monkeypatch.setattr(stockin_mod.cache_mgr, 'invalidate_stock_and_order', _noop_async)
    monkeypatch.setattr(
        stockin_mod, 'schedule_post_commit_invalidation', lambda *_a, **_kw: None)
    monkeypatch.setattr(
        'fastapi_app.services.purchase._auto_generate.schedule_auto_generate_purchase_orders',
        lambda *_a, **_kw: None,
    )

    confirmed, errors = await stockin_mod.confirm_staging_stockins(db, 'u7:default')

    assert confirmed == 1, errors
    lock_index = events.index(('lock_product', 1))
    stockin_add_index = next(
        i for i, event in enumerate(events) if event == ('add', 'StockIn'))
    assert lock_index < stockin_add_index, f'必须先锁 Product 再 add StockIn：{events}'
