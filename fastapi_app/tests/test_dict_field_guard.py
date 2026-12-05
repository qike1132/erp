"""B7 回归：服务层「裸 dict 入参」必须过字段守卫（2026-12-04 审核）。

背景：端点 `data.model_dump()` 后交给服务层，服务层逐字段 `if 'x' in data`
直赋。Pydantic 只校验模型声明过的字段；服务层被别的入口复用时，脏值原样落库：
超长 → 落库时 500（而非 400）；`int('12.9')` 抛错、`int(12.9)` 静默截断。

本文件测守卫本身 + 暂存更新链路的接线（后者用最小 fake session，不依赖真库）。
变异锚点：把 `_generic.update_staged_entity` 里的 `optional_int(...)` 改回
`int(data['quantity'])`，`test_staging_update_rejects_float_quantity` 变红。
"""
from __future__ import annotations

import pytest

from fastapi_app.shared.dict_field_guard import optional_int, optional_text, required_text


class TestOptionalText:
    def test_missing_key_returns_none(self):
        assert optional_text({}, 'customer') is None

    def test_explicit_none_returns_none(self):
        assert optional_text({'customer': None}, 'customer') is None

    def test_blank_strips_to_none(self):
        assert optional_text({'customer': '   '}, 'customer') is None

    def test_trims(self):
        assert optional_text({'customer': '  客户A '}, 'customer') == '客户A'

    def test_rejects_non_str(self):
        with pytest.raises(ValueError, match='必须是文本'):
            optional_text({'customer': 123}, 'customer')

    def test_rejects_overlong(self):
        with pytest.raises(ValueError, match='超长'):
            optional_text({'customer': 'x' * 101}, 'customer', max_length=100)


class TestOptionalInt:
    def test_missing_returns_none(self):
        assert optional_int({}, 'quantity') is None

    def test_rejects_float(self):
        """关键：`int(12.9)` 会静默截断成 12，数量字段截断是数据事故。"""
        with pytest.raises(ValueError, match='必须是整数'):
            optional_int({'quantity': 12.9}, 'quantity')

    def test_rejects_numeric_string(self):
        with pytest.raises(ValueError, match='必须是整数'):
            optional_int({'quantity': '12'}, 'quantity')

    def test_rejects_bool(self):
        with pytest.raises(ValueError, match='必须是整数'):
            optional_int({'quantity': True}, 'quantity')

    def test_rejects_below_minimum(self):
        with pytest.raises(ValueError, match='不得小于'):
            optional_int({'quantity': 0}, 'quantity')

    def test_rejects_above_maximum(self):
        with pytest.raises(ValueError, match='不得大于'):
            optional_int({'quantity': 10_000_000}, 'quantity', maximum=9_999_999)

    def test_accepts_valid(self):
        assert optional_int({'quantity': 5}, 'quantity') == 5


class TestRequiredText:
    def test_empty_raises(self):
        with pytest.raises(ValueError, match='不能为空'):
            required_text({'product_name': ''}, 'product_name', field_label='产品名称')

    def test_ok(self):
        assert required_text({'product_name': '鲨鱼'}, 'product_name') == '鲨鱼'


# ---------------------------------------------------------------------------
# 接线：暂存更新链路必须真的走守卫（而不是守卫写好了没人用）
# ---------------------------------------------------------------------------

class _FakeResult:
    def __init__(self, entity):
        self._entity = entity

    def scalar_one_or_none(self):
        return self._entity


class _FakeSession:
    """够 update_staged_entity 用：返回预置实体，记录 flush/refresh。"""

    def __init__(self, entity):
        self.entity = entity
        self.flushed = False

    async def execute(self, _stmt):
        return _FakeResult(self.entity)

    async def flush(self):
        self.flushed = True

    async def refresh(self, _entity):
        return None


class _EntityModel:
    """model_class + 实体双重替身。

    `_generic` 只用 `.id` 构造 where 条件，其余都是属性读写；为了让真实的
    ``select(model_class).where(...)`` 不碰 SQLAlchemy 编译，测试里把模块的
    ``select`` 也换成桩（见 ``_patch_generic``）。
    """

    id = 'id-column-stub'

    def __init__(self):
        self.id = 1
        self.session_id = 'u1:s1'
        self.customer = '旧客户'
        self.product_name = ''
        self.product_id = None
        self.is_validated = False
        self.validation_error = ''
        self.quantity = 10

    def to_dict(self):
        return {'id': self.id, 'quantity': self.quantity, 'customer': self.customer}


class _StubSelect:
    def where(self, *_args):
        return self


def _patch_generic(monkeypatch, entity):
    """把 select / 产品查询换成桩，避免触碰真实 SQLAlchemy 表达式系统。"""
    from fastapi_app.services.staging import _generic

    async def _no_lookup(_db, _name):
        return None

    monkeypatch.setattr(_generic, 'select', lambda *_a, **_k: _StubSelect())
    monkeypatch.setattr(_generic, '_find_product_by_name_or_barcode', _no_lookup)
    return _generic, _FakeSession(entity)


@pytest.mark.asyncio
async def test_staging_update_rejects_float_quantity(monkeypatch):
    """变异锚点：这里的拒绝来自 optional_int，改回 int(...) 就静默截断成 12。"""
    entity = _EntityModel()
    _generic, db = _patch_generic(monkeypatch, entity)

    with pytest.raises(ValueError, match='必须是整数'):
        await _generic._generic_update_staging_entity(
            db, 1, {'quantity': 12.9}, _EntityModel, entity_label='暂存行',
        )
    assert entity.quantity == 10, '非法输入不得改动实体'


@pytest.mark.asyncio
async def test_staging_update_rejects_overlong_customer(monkeypatch):
    entity = _EntityModel()
    _generic, db = _patch_generic(monkeypatch, entity)

    with pytest.raises(ValueError, match='超长'):
        await _generic._generic_update_staging_entity(
            db, 1, {'customer': 'x' * 200}, _EntityModel, entity_label='暂存行',
        )
    assert entity.customer == '旧客户', '非法输入不得改动实体'


@pytest.mark.asyncio
async def test_staging_update_accepts_valid_fields(monkeypatch):
    entity = _EntityModel()
    _generic, db = _patch_generic(monkeypatch, entity)

    result = await _generic._generic_update_staging_entity(
        db, 1,
        {'customer': ' 新客户 ', 'quantity': 3, 'product_name': '不存在的产品'},
        _EntityModel, entity_label='暂存行',
    )
    assert entity.customer == '新客户'
    assert entity.quantity == 3
    assert entity.is_validated is False
    assert '不存在' in entity.validation_error
    assert result['quantity'] == 3
    assert db.flushed, '更新后仍必须 flush'
